//! Shared JSON-RPC peer and fixtures for the front-end's transport-level tests.
//!
//! Each integration test is its own binary, so the peer lives here rather than being
//! pasted per file. `allow(dead_code)`: one module serves several targets and each uses
//! only part of it — that is not dead code, it is a shared harness.

#![allow(dead_code)]

use std::time::Duration;

use rmcp::service::serve_server;
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

use ads_mcp_classic::{AdsMcpServer, Env, ServerState};
use ads_protocol::session::SessionRecord;
use ads_protocol::wire::WorkerResponse;
use tool_surface::SurfaceMode;
use worker_bridge::handle::{ScriptedWorker, WorkerHandle};

pub const TOOL_LIST_CHANGED: &str = "notifications/tools/list_changed";

pub struct Client {
    w: tokio::io::WriteHalf<tokio::io::DuplexStream>,
    lines: BufReader<tokio::io::ReadHalf<tokio::io::DuplexStream>>,
    next_id: u64,
    /// Unsolicited notifications seen so far, in arrival order.
    notifications: Vec<String>,
}

impl Client {
    pub async fn send(&mut self, method: &str, params: Value) -> Value {
        self.next_id += 1;
        let id = self.next_id;
        self.write(json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))
            .await;
        loop {
            let msg = self.read_message().await;
            if msg.get("id").and_then(Value::as_u64) == Some(id) {
                return msg;
            }
            self.record(&msg);
        }
    }

    pub async fn notify(&mut self, method: &str) {
        self.write(json!({"jsonrpc": "2.0", "method": method, "params": {}}))
            .await;
    }

    pub async fn write(&mut self, msg: Value) {
        let mut line = serde_json::to_string(&msg).expect("serialize");
        line.push('\n');
        self.w
            .write_all(line.as_bytes())
            .await
            .expect("write to pipe");
        self.w.flush().await.expect("flush pipe");
    }

    pub async fn read_message(&mut self) -> Value {
        let mut line = String::new();
        let n = tokio::time::timeout(Duration::from_secs(15), self.lines.read_line(&mut line))
            .await
            .expect("server stopped responding")
            .expect("read from pipe");
        assert!(n > 0, "server closed the pipe");
        serde_json::from_str(line.trim()).expect("server emitted a non-JSON line on stdout")
    }

    fn record(&mut self, msg: &Value) {
        if msg.get("id").is_none() {
            if let Some(m) = msg.get("method").and_then(Value::as_str) {
                self.notifications.push(m.to_string());
            }
        }
    }

    /// Let the pipe drain: keep reading until nothing arrives for `ms`, recording
    /// unsolicited notifications. A notification is pushed by the server whenever it
    /// likes, so "we asked for nothing and got X" is only meaningful after a drain.
    /// Write a request and return immediately with its id — for the cases where the
    /// interesting part is what happens *while* the request is in flight (cancellation).
    pub async fn send_no_wait(&mut self, method: &str, params: Value) -> u64 {
        self.next_id += 1;
        let id = self.next_id;
        self.write(json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))
            .await;
        id
    }

    /// Read until the response for `id` arrives, recording anything else that shows up.
    pub async fn await_id(&mut self, id: u64) -> Value {
        loop {
            let msg = self.read_message().await;
            if msg.get("id").and_then(Value::as_u64) == Some(id) {
                return msg;
            }
            self.record(&msg);
        }
    }

    /// Send a notification that carries parameters (`notifications/cancelled` needs them).
    pub async fn notify_with(&mut self, method: &str, params: Value) {
        self.write(json!({"jsonrpc": "2.0", "method": method, "params": params}))
            .await;
    }

    pub async fn settle(&mut self, ms: u64) {
        loop {
            let mut line = String::new();
            match tokio::time::timeout(Duration::from_millis(ms), self.lines.read_line(&mut line))
                .await
            {
                Ok(Err(_)) => break, // transport error: stop waiting
                Ok(Ok(0)) => break,  // pipe closed
                Ok(Ok(_)) => {
                    if let Ok(msg) = serde_json::from_str::<Value>(line.trim()) {
                        self.record(&msg);
                    }
                }
                Err(_) => break, // quiet for ms: done
            }
        }
    }

    pub fn count(&self, method: &str) -> usize {
        self.notifications
            .iter()
            .filter(|m| m.as_str() == method)
            .count()
    }

    pub async fn tool_names(&mut self) -> Vec<String> {
        let msg = self.send("tools/list", json!({})).await;
        msg["result"]["tools"]
            .as_array()
            .unwrap_or_else(|| panic!("tools/list had no tools: {msg}"))
            .iter()
            .filter_map(|t| t["name"].as_str().map(str::to_string))
            .collect()
    }

    pub async fn call(&mut self, name: &str, args: Value) -> (bool, String) {
        let msg = self
            .send("tools/call", json!({"name": name, "arguments": args}))
            .await;
        let result = msg
            .get("result")
            .unwrap_or_else(|| panic!("{name} returned no result: {msg}"));
        let text = result["content"]
            .as_array()
            .map(|c| {
                c.iter()
                    .filter_map(|p| p["text"].as_str().map(str::to_string))
                    .collect::<Vec<_>>()
                    .join("\n")
            })
            .unwrap_or_default();
        (result["isError"].as_bool().unwrap_or(false), text)
    }
}

pub fn seed_session(home: &std::path::Path, pid: u32, port: u16) {
    let dir = home.join("hpeesof/de/sessions");
    std::fs::create_dir_all(dir.join("keys")).unwrap();
    let record = SessionRecord {
        schema_version: 1,
        id: pid as u64,
        host: "fedora".into(),
        exposed: false,
        workspace_path: "/tmp/demo_wrk".into(),
        workspace_name: "demo_wrk".into(),
        rpyc_port: port,
        version: "2026".into(),
        pid,
        transport: None,
        provider_impl: None,
    };
    std::fs::write(
        dir.join(format!("fedora-{pid}.json")),
        serde_json::to_vec(&record).unwrap(),
    )
    .unwrap();
    std::fs::write(
        dir.join("keys").join(format!("fedora-{port}.key")),
        vec![7u8; 32],
    )
    .unwrap();
}

pub fn ok_response() -> WorkerResponse {
    WorkerResponse {
        ok: Some(true),
        success: true,
        ..Default::default()
    }
}

pub async fn harness(surface: SurfaceMode) -> (Client, tokio::task::JoinHandle<()>) {
    let worker = default_worker();
    harness_with(surface, Box::new(worker), "m3").await
}

/// A worker double that answers the lifecycle requests a session test needs.
pub fn default_worker() -> ScriptedWorker {
    ScriptedWorker::new()
        .with_reply("connect", ok_response())
        .with_reply("disconnect", ok_response())
}

/// [`harness`] with a caller-supplied worker double, for tests that need a slow or
/// failing worker.
pub async fn harness_with(
    surface: SurfaceMode,
    worker: Box<dyn WorkerHandle>,
    tag: &str,
) -> (Client, tokio::task::JoinHandle<()>) {
    let home = std::env::temp_dir().join(format!(
        "ads-mcp-{}-{}-{surface:?}",
        tag,
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(&home).unwrap();
    seed_session(&home, std::process::id(), 33655);
    let state = ServerState::with_worker(
        Env::with_home(&home),
        surface,
        Duration::from_secs(5),
        worker,
    );
    harness_state(state, tag).await
}

/// [`harness_with`] for a test that built its own [`ServerState`] and therefore still
/// holds handles into it (the cancellation counter, the worker double, …).
pub async fn harness_state(
    state: ServerState,
    _tag: &str,
) -> (Client, tokio::task::JoinHandle<()>) {
    #[allow(unused_mut)]
    let mut task;
    let _surface = state.surface;

    let (server_io, client_io) = tokio::io::duplex(64 * 1024);
    let server = AdsMcpServer::new(state);
    task = tokio::spawn(async move {
        // serve_server returns as soon as the session is set up: the returned
        // RunningService *is* the session, so it must stay alive for the whole test
        // (dropping it closes the transport and the client sees BrokenPipe).
        let running = match serve_server(server, server_io).await {
            Ok(running) => running,
            Err(err) => panic!("serve_server failed: {err:?}"),
        };
        std::future::pending::<()>().await;
        drop(running);
    });
    let (r, w) = tokio::io::split(client_io);
    let mut client = Client {
        w,
        lines: BufReader::new(r),
        next_id: 0,
        notifications: Vec::new(),
    };

    // Give the spawned server a real poll before talking to it, and report an early exit
    // instead of a confusing BrokenPipe on the client's first write.
    tokio::select! {
        res = &mut task => panic!("server task ended before the handshake: {res:?}"),
        _ = tokio::time::sleep(Duration::from_millis(50)) => {}
    }
    // Handshake, exactly as a real MCP client does it.
    client
        .send(
            "initialize",
            json!({"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "m3-test", "version": "0"}}),
        )
        .await;
    client.notify("notifications/initialized").await;
    // Give on_initialized a turn to run: the peer is captured there, and every
    // notification depends on it.
    tokio::time::sleep(Duration::from_millis(50)).await;
    (client, task)
}

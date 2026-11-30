//! a session transition pushes `notifications/tools/list_changed` — and only
//! when the visible tool list genuinely changed.
//!
//! Why the conditional matters: the stock `ads-mcp` 0.7.0 advertises no `listChanged`
//! capability at all, and its `tools/list` is identical before and after
//! `connect_session`. Our
//! `SurfaceMode::Native` deliberately reproduces that static 8-tool surface, so it must
//! stay silent too; notifying there would be noise we invented. We *do* advertise the
//! capability, so we have to honour it where the surface really is dynamic
//! (`SurfaceMode::Split`).
//!
//! The client here is a hand-written JSON-RPC peer over an in-memory duplex pipe, and the
//! server runs through rmcp's real `serve_server`. Two reasons not to use rmcp's client:
//! its client side sits behind the `client` cargo feature (we ship a server-only binary
//! and will not widen that for a test), and a hand-written peer is what actually lets us
//! assert on an *unsolicited* line arriving on the wire — the failure mode under test.

use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use ads_mcp_classic::{Env, ServerState};
use tool_surface::SurfaceMode;
use worker_bridge::handle::ScriptedWorker;

mod common;

use common::{harness, TOOL_LIST_CHANGED};

#[tokio::test]
async fn split_mode_notifies_when_the_surface_changes() {
    let (mut c, _t) = harness(SurfaceMode::Split).await;
    let idle = c.tool_names().await;
    assert!(
        !idle.contains(&"execute_python".to_string()),
        "idle split must hide execute_python: {idle:?}"
    );
    c.settle(100).await;
    assert_eq!(
        c.count(TOOL_LIST_CHANGED),
        0,
        "nothing changed yet, so nothing to announce"
    );

    let (is_err, text) = c
        .call("connect_session", json!({"session_id": std::process::id()}))
        .await;
    assert!(!is_err, "connect_session failed: {text}");
    c.settle(1000).await;
    assert_eq!(
        c.count(TOOL_LIST_CHANGED),
        1,
        "connecting grew the visible surface; one notification is due"
    );

    let attached = c.tool_names().await;
    assert!(
        attached.contains(&"execute_python".to_string()),
        "attached split must expose execute_python: {attached:?}"
    );
    // Not a superset by design: attaching publishes the execution tools and drops
    // discovery ones (tool_surface::tools_for), which is exactly why "did the visible
    // list change" is the right trigger rather than "did it grow".
    assert!(
        !attached.contains(&"list_sessions".to_string()),
        "attached split hides discovery tools: {attached:?}"
    );
    assert_ne!(
        idle, attached,
        "the surface really changed — that is what the notification means"
    );

    let (is_err, text) = c.call("disconnect_session", Value::Null).await;
    assert!(!is_err, "disconnect_session failed: {text}");
    c.settle(1000).await;
    assert_eq!(
        c.count(TOOL_LIST_CHANGED),
        2,
        "disconnect shrank it back; a second notification is due"
    );
}

#[tokio::test]
async fn native_mode_stays_silent_because_its_surface_is_static() {
    // Stock behaviour: identical tools/list in every state, and stock does not
    // even advertise listChanged. Our Native mode matches the surface, so it must emit
    // nothing — a naive "notify on every connect" implementation fails right here.
    let (mut c, _t) = harness(SurfaceMode::Native).await;
    let before = c.tool_names().await;
    assert_eq!(
        before.len(),
        8,
        "the native surface is the 8 stock tools: {before:?}"
    );

    let (is_err, text) = c
        .call("connect_session", json!({"session_id": std::process::id()}))
        .await;
    assert!(!is_err, "connect_session failed: {text}");
    c.settle(300).await;
    assert_eq!(
        c.count(TOOL_LIST_CHANGED),
        0,
        "native surface did not change; nothing to announce"
    );

    let (is_err, text) = c.call("disconnect_session", Value::Null).await;
    assert!(!is_err, "disconnect_session failed: {text}");
    c.settle(300).await;
    assert_eq!(c.count(TOOL_LIST_CHANGED), 0, "still static, still silent");
    assert_eq!(
        c.tool_names().await,
        before,
        "native tools/list must be identical across states"
    );
}

#[tokio::test]
async fn a_notification_failure_never_fails_the_tool() {
    // Delivery problems are logged, not escalated: the client can always call tools/list.
    // We exercise the path by notifying before any client exists.
    let state = ServerState::with_worker(
        Env::with_home(
            std::env::temp_dir().join(format!("ads-mcp-m3-nopeer-{}", std::process::id())),
        ),
        SurfaceMode::Split,
        Duration::from_secs(5),
        Box::new(ScriptedWorker::new()),
    );
    let _ = Arc::clone(&state.peer);
    state.notify_tools_changed().await; // must be a silent no-op, not a panic
}

#[tokio::test]
async fn summary_connection_loss_notifies_the_split_surface() {
    let worker = ScriptedWorker::new()
        .with_reply("connect", common::ok_response())
        .with_reply(
            "workspace_summary",
            ads_protocol::wire::WorkerResponse {
                ok: Some(true),
                transport_error: Some("EOFError: provider closed".into()),
                ..Default::default()
            },
        );
    let (mut client, _task) =
        common::harness_with(SurfaceMode::Split, Box::new(worker), "summary-loss").await;
    let (failed, text) = client
        .call("connect_session", json!({"session_id": std::process::id()}))
        .await;
    assert!(!failed, "{text}");
    let (failed, text) = client.call("workspace_summary", Value::Null).await;
    assert!(!failed, "native errors use isError=false");
    assert!(serde_json::from_str::<Value>(&text).unwrap()["error"].is_string());
    client.settle(100).await;
    assert_eq!(client.count(TOOL_LIST_CHANGED), 2);
    assert!(!client
        .tool_names()
        .await
        .contains(&"execute_python".to_string()));
}

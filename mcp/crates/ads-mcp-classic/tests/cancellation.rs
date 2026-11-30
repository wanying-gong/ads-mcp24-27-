//! what a client's `notifications/cancelled` does to an in-flight `execute_python`.
//!
//! The measured contract (`tools/verify_cancellation.py`, against a real GUI session):
//! the stock `ads-mcp` ignores the notification — a 6 s call still takes 6.03 s and still
//! returns its real stdout — and we match it, because the code is running inside the
//! **user's** ADS interpreter:
//!
//! * there is no interrupt to send, and dropping our rpyc connection does not stop a loop
//!   that is already executing in the GUI;
//! * replying "cancelled" while the user's code keeps mutating their workspace would be a
//!   lie with real consequences (half-applied schematic edits, reported as a clean stop);
//! * killing the worker would not stop the GUI-side code either, and would throw away the
//!   REPL state this product exists to keep — a false affordance, so no flag for it.
//!
//! What we do add over stock is observability: every cancellation is logged and counted.
//! This test pins all of it on a slow worker, over the real transport, without needing a
//! GUI — the same assertions hold on the live session (the Python probe covers that leg).

use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::json;

use ads_mcp_classic::{Env, ServerState};
use ads_protocol::errors::Error;
use ads_protocol::wire::{WorkerRequest, WorkerResponse};
use tool_surface::{SessionState, SurfaceMode};
use worker_bridge::handle::{BoxFuture, WorkerHandle};

mod common;

use common::harness_state;

/// A worker that answers every request after `delay`, so a request is genuinely in flight.
struct SlowWorker {
    delay: Duration,
    requests: Arc<Mutex<usize>>,
}

impl WorkerHandle for SlowWorker {
    fn request<'a>(
        &'a mut self,
        _req: &'a WorkerRequest,
    ) -> BoxFuture<'a, Result<WorkerResponse, Error>> {
        let delay = self.delay;
        let requests = Arc::clone(&self.requests);
        Box::pin(async move {
            tokio::time::sleep(delay).await;
            *requests.lock().expect("request counter lock poisoned") += 1;
            Ok(WorkerResponse {
                ok: Some(true),
                success: true,
                stdout: "awake\n".to_string(),
                mode: Some("remote".to_string()),
                ..Default::default()
            })
        })
    }

    fn is_running(&self) -> bool {
        true
    }

    fn pid(&self) -> Option<u32> {
        Some(4242)
    }

    fn abandon(&mut self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

fn text_of(msg: &serde_json::Value) -> String {
    msg["result"]["content"]
        .as_array()
        .map(|c| {
            c.iter()
                .filter_map(|p| p["text"].as_str().map(str::to_string))
                .collect::<Vec<_>>()
                .join("\n")
        })
        .unwrap_or_default()
}

#[tokio::test]
async fn a_cancelled_call_still_completes_and_we_do_not_pretend_otherwise() {
    let delay = Duration::from_millis(700);
    let requests = Arc::new(Mutex::new(0usize));
    let home = std::env::temp_dir().join(format!("ads-mcp-cancel-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(&home).unwrap();
    common::seed_session(&home, std::process::id(), 33655);

    let state = ServerState::with_worker(
        Env::with_home(&home),
        SurfaceMode::Native,
        Duration::from_secs(5),
        Box::new(SlowWorker {
            delay,
            requests: Arc::clone(&requests),
        }),
    );
    let notes = Arc::clone(&state.cancelled);
    let (mut c, _t) = harness_state(state, "cancel").await;

    // Connect first (the slow worker answers this one too).
    let (is_err, text) = c
        .call("connect_session", json!({"session_id": std::process::id()}))
        .await;
    assert!(!is_err, "connect_session failed: {text}");

    // Fire a long call and cancel it while it is in flight.
    let id = c
        .send_no_wait(
            "tools/call",
            json!({"name": "execute_python", "arguments": {"code": "import time; time.sleep(999)"}}),
        )
        .await;
    let started = tokio::time::Instant::now();
    tokio::time::sleep(Duration::from_millis(80)).await;
    c.notify_with(
        "notifications/cancelled",
        json!({"requestId": id, "reason": "user pressed stop"}),
    )
    .await;

    let msg = c.await_id(id).await;
    let elapsed = started.elapsed();

    // 1. We never answer early with a fake "cancelled": that is the lie we refuse to tell.
    assert!(
        elapsed >= delay,
        "the reply came back in {elapsed:?}, before the worker finished in {delay:?} — \
         something pretended to cancel work that was still running"
    );
    assert_eq!(
        msg["result"]["isError"].as_bool(),
        Some(false),
        "the call really did succeed; reporting it as an error would rewrite history: {msg}"
    );
    assert!(
        text_of(&msg).contains("awake"),
        "the client gets the worker's actual output, not a cancellation stub: {msg}"
    );

    // 2. The cancellation was not swallowed silently — an operator can tell an abandoned
    //    call apart from a merely slow one.
    let recorded = notes.lock().expect("cancelled list lock poisoned").clone();
    assert_eq!(
        recorded.len(),
        1,
        "the cancellation must be recorded exactly once: {recorded:?}"
    );
    assert!(
        recorded[0].contains("user pressed stop"),
        "the client's reason is kept: {recorded:?}"
    );

    // 3. And the session survives it: the very next call works normally.
    let (is_err, text) = c.call("execute_python", json!({"code": "print(1)"})).await;
    assert!(!is_err, "the channel desynced after a cancellation: {text}");
    assert!(
        text.contains("awake"),
        "follow-up got the worker's answer: {text}"
    );
    // connect + the cancelled call + the follow-up. A cancelled request that was *replayed*
    // on the worker (a plausible way to "implement" cancellation) would make this 4.
    assert_eq!(
        *requests.lock().expect("request counter lock poisoned"),
        3,
        "connect, the cancelled call, and the follow-up — no replay, no double execution"
    );
}

#[tokio::test]
async fn a_cancellation_for_an_unknown_id_is_harmless() {
    // Hosts do cancel requests that already finished (or never existed). Nothing may break:
    // no panic, no phantom notification, and tools/list still answers.
    let home = std::env::temp_dir().join(format!("ads-mcp-cancel-unknown-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(&home).unwrap();
    common::seed_session(&home, std::process::id(), 33655);
    let state = ServerState::with_worker(
        Env::with_home(&home),
        SurfaceMode::Split,
        Duration::from_secs(5),
        Box::new(common::default_worker()),
    );
    let notes = Arc::clone(&state.cancelled);
    let (mut c, _t) = harness_state(state, "cancel-unknown").await;

    c.notify_with(
        "notifications/cancelled",
        json!({"requestId": 9999, "reason": "stale cancel"}),
    )
    .await;
    c.settle(200).await;

    assert_eq!(
        notes.lock().expect("cancelled list lock poisoned").len(),
        1,
        "recorded for the operator, and nothing more"
    );
    let expected = tool_surface::tools_for(SurfaceMode::Split, SessionState::Idle).len();
    assert_eq!(
        c.tool_names().await.len(),
        expected,
        "the split surface still answers after a stray cancellation"
    );
    assert_eq!(
        c.count(common::TOOL_LIST_CHANGED),
        0,
        "a cancellation is not a surface change"
    );
}

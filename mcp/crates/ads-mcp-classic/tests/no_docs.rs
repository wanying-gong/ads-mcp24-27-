//! `--no-docs` must make the documentation tools **absent**, not offer them and fail.
//!
//! The distinction is the whole point. A tool that stays in `tools/list` and answers
//! "no corpus built" gets read by a model as evidence that the API it asked about does not
//! exist — the exact failure mode we already decided against for a missing corpus.
//! If the operator opted out of docs, the honest surface simply has no docs tools on it.
//!
//! The refusal message still has to say how to get them back, because the person reading it
//! is usually a model relaying a user's question.

use std::time::Duration;

use serde_json::json;

use ads_mcp_classic::{Env, ServerState};
use tool_surface::{SessionState, SurfaceMode};

mod common;

use common::{default_worker, harness_state};

fn state(docs_enabled: bool, tag: &str) -> ServerState {
    let home = std::env::temp_dir().join(format!("ads-mcp-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(&home).unwrap();
    common::seed_session(&home, std::process::id(), 33655);
    let mut env = Env::with_home(&home);
    // Pin the corpus away: the control case must not depend on whether this machine has
    // built corpora, and the missing-corpus path is the one we want to observe.
    env.corpus_dir = Some(home.join("definitely-not-a-corpus"));
    ServerState::with_worker(
        env,
        SurfaceMode::Native,
        Duration::from_secs(5),
        Box::new(default_worker()),
    )
    .with_docs_enabled(docs_enabled)
}

#[tokio::test]
async fn no_docs_hides_the_tools_rather_than_offering_them_to_fail() {
    let (mut c, _t) = harness_state(state(false, "nodocs"), "nodocs").await;
    let names = c.tool_names().await;

    for hidden in ["search_docs", "get_docs"] {
        assert!(
            !names.iter().any(|n| n == hidden),
            "{hidden} must not be offered at all with --no-docs, got {names:?}"
        );
    }
    let expected = tool_surface::without_docs(tool_surface::tools_for(
        SurfaceMode::Native,
        SessionState::Idle,
    ))
    .len();
    assert_eq!(names.len(), expected, "everything else stays: {names:?}");
    for kept in [
        "list_sessions",
        "connect_session",
        "disconnect_session",
        "start_local_session",
        "execute_python",
        "workspace_summary",
    ] {
        assert!(
            names.iter().any(|n| n == kept),
            "{kept} is not a docs tool: {names:?}"
        );
    }

    // Calling a hidden tool is a request-level refusal — and it names the way back.
    let msg = c
        .send(
            "tools/call",
            json!({"name": "search_docs", "arguments": {"query": "box"}}),
        )
        .await;
    let err = msg
        .get("error")
        .unwrap_or_else(|| panic!("expected a protocol error, got {msg}"));
    assert_eq!(
        err["code"].as_i64(),
        Some(-32602),
        "unknown tool is Invalid params: {msg}"
    );
    let text = err["message"].as_str().unwrap_or_default().to_string();
    assert!(text.contains("--no-docs"), "must name the switch: {text}");
    assert!(
        text.contains("build_docs_corpus.py"),
        "and the command that makes the tools useful again: {text}"
    );

    // The server is not disturbed by the attempt.
    assert_eq!(c.tool_names().await, names, "tools/list must be stable");
}

#[tokio::test]
async fn with_docs_enabled_the_same_call_reaches_the_corpus_layer_instead() {
    // Control case: without the flag the tool exists, so the *only* failure left is the
    // real one (no corpus), reported as a JSON error tool result — not a protocol error.
    let (mut c, _t) = harness_state(state(true, "docs"), "docs").await;
    let names = c.tool_names().await;
    assert!(
        names.iter().any(|n| n == "search_docs"),
        "docs tools published: {names:?}"
    );

    let (is_err, text) = c.call("search_docs", json!({"query": "box"})).await;
    assert!(
        !is_err,
        "default errors use the native result marker: {text}"
    );
    assert!(serde_json::from_str::<serde_json::Value>(&text).unwrap()["error"].is_string());
    assert!(
        text.contains("build_docs_corpus.py"),
        "and name the fix rather than returning an empty list: {text}"
    );
    assert!(
        !text.contains("--no-docs"),
        "the opt-out must not leak into the message when docs are enabled: {text}"
    );
}

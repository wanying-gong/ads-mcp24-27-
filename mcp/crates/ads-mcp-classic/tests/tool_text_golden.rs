//! Structural result contracts measured against an installed reference service.
//!
//! The fixture contains invented exemplar values, never captured reply prose.
//! Tests check field sets, value types, error flags and JSON formatting.
//! Raw reference observations remain outside the source distribution.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Value};

use ads_mcp_classic::{AdsMcpServer, Env, ServerState};
use ads_protocol::wire::WorkerResponse;
use tool_surface::SurfaceMode;
use worker_bridge::handle::ScriptedWorker;

fn golden_case(name: &str) -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../tests/golden/tool_texts.json"
    );
    let raw = std::fs::read_to_string(path)
        .expect("golden tool_texts.json is missing; see docs/DEVELOPMENT.md");
    let v: Value = serde_json::from_str(&raw).expect("golden tool_texts.json must be valid JSON");
    v["cases"][name].clone()
}

fn type_of(v: &Value) -> &'static str {
    match v {
        Value::Null => "null",
        Value::Bool(_) => "bool",
        Value::Number(_) => "number",
        Value::String(_) => "string",
        Value::Array(_) => "array",
        Value::Object(_) => "object",
    }
}

fn keys_of(v: &Value) -> BTreeSet<String> {
    v.as_object()
        .map(|o| o.keys().cloned().collect())
        .unwrap_or_default()
}

/// Compare our reply against the structural reference contract.
fn compare(case: &str, is_error: bool, text: &str) {
    let g = golden_case(case);
    let stock = g["shape"].clone();
    assert!(stock.is_object(), "golden case needs an object shape");
    let ours: Value = serde_json::from_str(text)
        .unwrap_or_else(|e| panic!("{case}: our reply is not JSON ({e}):\n{text}"));

    let mode = g["compare"].as_str().unwrap_or("exact");
    // Keys we add on purpose must be declared in the golden file, so an accidental
    // extra field still fails and a deliberate one is written down with a reason.
    let extras: BTreeSet<String> = g["our_extra_keys"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default();
    let mut stack = vec![(String::new(), stock.clone(), ours.clone())];
    while let Some((path, sv, ov)) = stack.pop() {
        let trim = |mut k: BTreeSet<String>, path: &str| -> BTreeSet<String> {
            for e in &extras {
                if let Some((pfx, leaf)) = e.rsplit_once('.') {
                    if pfx == path.trim_start_matches('.') {
                        k.remove(leaf);
                    }
                } else if path.is_empty() {
                    k.remove(e.as_str());
                }
            }
            k
        };
        let (sk, ok) = (keys_of(&sv), trim(keys_of(&ov), &path));
        if mode == "exact" {
            assert_eq!(
                sk, ok,
                "{case}{path}: key set differs from the stock binary"
            );
        } else {
            for k in &sk {
                assert!(
                    ok.contains(k),
                    "{case}{path}: stock key {k} is missing from ours"
                );
            }
        }
        for k in sk.intersection(&ok) {
            let (si, oi) = (&sv[k], &ov[k]);
            assert_eq!(
                type_of(si),
                type_of(oi),
                "{case}.{k}: type differs from stock"
            );
            if si.is_object() && oi.is_object() && !si.as_object().unwrap().is_empty() {
                stack.push((format!(".{k}"), si.clone(), oi.clone()));
            }
        }
    }

    // Formatting is part of the contract we chose to match, and it is also what a
    // naive substring-based client depends on.
    if g["pretty"] == json!(true) {
        assert!(
            text.starts_with("{\n  \""),
            "{case}: stock emits pretty, key-sorted JSON; ours was: {text}"
        );
    } else {
        assert!(
            !text.contains('\n'),
            "{case}: stock emits compact JSON; ours was: {text}"
        );
    }

    assert_eq!(
        g["our_is_error"].as_bool(),
        Some(is_error),
        "{case}: isError differs from what we document"
    );
}

fn scratch_home(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("ads-mcp-text-{}-{}", tag, std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn seed_session(home: &Path, pid: u32, port: u16) {
    let dir = home.join("hpeesof/de/sessions");
    std::fs::create_dir_all(dir.join("keys")).unwrap();
    let record = ads_protocol::session::SessionRecord {
        schema_version: 1,
        id: pid as u64,
        host: "fedora".into(),
        exposed: false,
        workspace_path: "/tmp/demo_wrk".into(),
        workspace_name: "demo_wrk".into(),
        rpyc_port: port,
        version: "650".into(),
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

struct Harness {
    home: PathBuf,
    server: AdsMcpServer,
}

impl Harness {
    fn new(tag: &str, worker: ScriptedWorker) -> Self {
        Self::with_state(tag, worker, tool_surface::SessionState::Idle)
    }

    /// Configure the session state *before* wrapping, so the test never reaches
    /// into the server's internals.
    fn with_state(tag: &str, worker: ScriptedWorker, initial: tool_surface::SessionState) -> Self {
        let home = scratch_home(tag);
        let state = ServerState::with_worker(
            Env::with_home(&home),
            SurfaceMode::Native,
            Duration::from_secs(5),
            Box::new(worker),
        );
        state.set_state(initial);
        Self {
            home,
            server: AdsMcpServer::new(state),
        }
    }

    async fn call(&self, tool: &str, args: Value) -> (bool, String) {
        let args = args.as_object().cloned();
        let r = self.server.dispatch(tool, args).await;
        (
            r.is_error == Some(true),
            r.content[0].as_text().unwrap().text.clone(),
        )
    }
}

fn ok() -> WorkerResponse {
    WorkerResponse {
        ok: Some(true),
        success: true,
        ..Default::default()
    }
}

#[tokio::test]
async fn list_sessions_matches_the_stock_shape() {
    let h = Harness::new("list", ScriptedWorker::new());
    let pid = std::process::id();
    seed_session(&h.home, pid, 33655);
    let (is_err, text) = h.call("list_sessions", Value::Null).await;
    compare("list_sessions_idle", is_err, &text);
    // The record itself must carry every upstream field, by name.
    let v: Value = serde_json::from_str(&text).unwrap();
    for key in [
        "schema_version",
        "id",
        "host",
        "exposed",
        "workspace_path",
        "workspace_name",
        "rpyc_port",
        "version",
        "pid",
    ] {
        assert!(
            v["sessions"][0].get(key).is_some(),
            "record lost upstream field {key}"
        );
    }
    assert_eq!(
        v["mode"], "idle",
        "a fresh server must report mode=idle like stock"
    );
    assert_eq!(v["active"], Value::Null);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn connect_session_matches_the_stock_shape() {
    let pid = std::process::id();
    let h = Harness::new("connect", ScriptedWorker::new().with_reply("connect", ok()));
    seed_session(&h.home, pid, 33655);
    let (is_err, text) = h.call("connect_session", json!({"session_id": pid})).await;
    compare("connect_session_ok", is_err, &text);
    let v: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(v["session"]["pid"], pid);
    assert_eq!(v["session"]["rpyc_port"], 33655);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn execute_python_echoes_the_worker_envelope_like_stock() {
    let h = Harness::with_state(
        "exec",
        ScriptedWorker::new().with_reply(
            "execute",
            WorkerResponse {
                id: Some(2),
                ok: Some(true),
                success: true,
                stdout: "2\n".into(),
                stderr: String::new(),
                error: None,
                transport_error: None,
                result: None,
                mode: Some("remote".into()),
            },
        ),
        tool_surface::SessionState::AttachedToGui,
    );
    let (is_err, text) = h
        .call("execute_python", json!({"code": "print(1+1)"}))
        .await;
    compare("execute_python_ok", is_err, &text);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn execute_python_user_error_keeps_stock_keys_and_is_not_a_tool_error() {
    let h = Harness::with_state(
        "execerr",
        ScriptedWorker::new().with_reply(
            "execute",
            WorkerResponse {
                id: Some(3),
                ok: Some(true),
                success: false,
                stdout: String::new(),
                stderr: String::new(),
                error: Some("ValueError: boom".into()),
                transport_error: None,
                result: None,
                mode: Some("remote".into()),
            },
        ),
        tool_surface::SessionState::AttachedToGui,
    );
    let (is_err, text) = h
        .call(
            "execute_python",
            json!({"code": "raise ValueError('boom')"}),
        )
        .await;
    compare("execute_python_user_error", is_err, &text);
    // Our documented divergence: the type name is in the message, stock drops it.
    assert!(
        text.contains("ValueError: boom"),
        "type name must survive: {text}"
    );
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn execute_python_without_a_session_matches_stock_keys() {
    let h = Harness::new("nosess", ScriptedWorker::new());
    let (is_err, text) = h.call("execute_python", json!({"code": "print(1)"})).await;
    compare("execute_python_no_session", is_err, &text);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn disconnect_matches_the_stock_shape() {
    let h = Harness::with_state(
        "disc",
        ScriptedWorker::new().with_reply("disconnect", ok()),
        tool_surface::SessionState::AttachedToGui,
    );
    let (is_err, text) = h.call("disconnect_session", Value::Null).await;
    compare("disconnect_ok", is_err, &text);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn workspace_summary_passes_the_remote_string_through_untouched() {
    let stock = serde_json::to_string(&golden_case("workspace_summary_ok")["shape"])
        .expect("synthetic summary shape must be serializable");
    let h = Harness::with_state(
        "ws",
        ScriptedWorker::new().with_reply(
            "workspace_summary",
            WorkerResponse {
                id: Some(4),
                ok: Some(true),
                success: true,
                stdout: String::new(),
                stderr: String::new(),
                error: None,
                transport_error: None,
                result: Some(Value::String(stock.clone())),
                mode: Some("remote".into()),
            },
        ),
        tool_surface::SessionState::AttachedToGui,
    );
    let (is_err, text) = h.call("workspace_summary", Value::Null).await;
    assert_eq!(
        text, stock,
        "the remote's own JSON must not be re-serialised"
    );
    compare("workspace_summary_ok", is_err, &text);
    let _ = std::fs::remove_dir_all(&h.home);
}

#[tokio::test]
async fn workspace_summary_without_a_session_matches_stock_keys() {
    let h = Harness::new("wsnone", ScriptedWorker::new());
    let (is_err, text) = h.call("workspace_summary", Value::Null).await;
    compare("workspace_summary_no_session", is_err, &text);
    let _ = std::fs::remove_dir_all(&h.home);
}

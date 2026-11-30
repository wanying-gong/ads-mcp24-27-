use super::*;
use crate::env::Env;
use ads_protocol::wire::WorkerResponse;
use std::path::Path;
use tool_surface::SessionState;
use worker_bridge::handle::BoxFuture;
use worker_bridge::handle::ScriptedWorker;

fn ok_response() -> WorkerResponse {
    WorkerResponse {
        ok: Some(true),
        success: true,
        ..Default::default()
    }
}

struct Harness {
    server: AdsMcpServer,
    home: PathBuf,
    /// Shared handle so tests can inspect what the worker saw after the
    /// server is dropped; taken out of the Arc on demand.
    worker: Arc<tokio::sync::Mutex<Box<dyn WorkerHandle>>>,
}

impl Harness {
    fn new(worker: Box<dyn WorkerHandle>) -> Self {
        let home = std::env::temp_dir().join(format!(
            "ads-mcp-server-test-{}-{}",
            std::process::id(),
            tag()
        ));
        let s = ServerState::with_worker(
            Env::with_home(&home),
            SurfaceMode::Native,
            Duration::from_secs(2),
            worker,
        );
        let w = Arc::clone(&s.worker);
        Self {
            server: AdsMcpServer::new(s),
            home,
            worker: w,
        }
    }
    async fn call(&self, tool: &str, args: Value) -> CallToolResult {
        let args = match args {
            Value::Null => None,
            v => v.as_object().cloned(),
        };
        self.server.dispatch(tool, args).await
    }
    fn text(result: &CallToolResult) -> String {
        result.content[0].as_text().unwrap().text.clone()
    }
    async fn finish(self) {
        let _ = std::fs::remove_dir_all(&self.home);
    }
}

fn tag() -> u32 {
    use std::sync::atomic::{AtomicU32, Ordering};
    static N: AtomicU32 = AtomicU32::new(1);
    N.fetch_add(1, Ordering::Relaxed)
}

/// Write a registry record (with key file) for `pid` under `home`.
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

// -- state machine -----------------------------------------------------

#[tokio::test]
async fn connect_session_happy_path_moves_to_attached() {
    let w = ScriptedWorker::new().with_reply("connect", ok_response());
    let h = Harness::new(Box::new(w));
    seed_session(&h.home, std::process::id(), 33655);
    let r = h
        .call("connect_session", json!({"session_id": std::process::id()}))
        .await;
    assert_eq!(r.is_error, Some(false), "{}", Harness::text(&r));
    let body: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    // Shape is the stock binary's: connected / mode / note / session{record}.
    assert_eq!(body["connected"], true);
    assert_eq!(body["mode"], "remote");
    assert_eq!(body["session"]["pid"], std::process::id());
    assert_eq!(body["session"]["workspace_path"], "/tmp/demo_wrk");
    assert_eq!(h.server.state.state(), SessionState::AttachedToGui);
    // The attached record must be remembered so list_sessions can report `active`.
    assert_eq!(
        h.server.state.active().map(|r| r.pid),
        Some(std::process::id() as u32)
    );
    h.finish().await;
}

#[tokio::test]
async fn failed_reconnect_clears_the_active_record_and_discards_the_worker() {
    let worker = ScriptedWorker::new()
        .with_reply("connect", ok_response())
        .with_reply("connect", WorkerResponse::fail("connection refused"));
    let h = Harness::new(Box::new(worker));
    let pid = std::process::id();
    seed_session(&h.home, pid, 33001);
    h.call("connect_session", json!({"session_id": pid})).await;
    seed_session(&h.home, pid, 33002);
    let reply = h.call("connect_session", json!({"session_id": pid})).await;
    assert_eq!(reply.is_error, Some(false));
    assert_eq!(h.server.state.state(), SessionState::Idle);
    assert!(h.server.state.active().is_none());
    assert!(!h.worker.lock().await.is_running());
    h.finish().await;
}

#[tokio::test]
async fn active_workspace_metadata_refreshes_from_the_same_provider_endpoint() {
    let worker = ScriptedWorker::new().with_reply("connect", ok_response());
    let h = Harness::new(Box::new(worker));
    let pid = std::process::id();
    seed_session(&h.home, pid, 33001);
    h.call("connect_session", json!({"session_id": pid})).await;
    let path = h
        .home
        .join(format!("hpeesof/de/sessions/fedora-{pid}.json"));
    let mut record: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    record["workspace_path"] = json!("/tmp/changed_wrk");
    record["workspace_name"] = json!("changed_wrk");
    std::fs::write(&path, serde_json::to_vec(&record).unwrap()).unwrap();
    let reply = h.call("list_sessions", Value::Null).await;
    let body: Value = serde_json::from_str(&Harness::text(&reply)).unwrap();
    assert_eq!(body["active"]["workspace_name"], "changed_wrk");
    assert_eq!(body["active"]["workspace_path"], "/tmp/changed_wrk");
    h.finish().await;
}

#[tokio::test]
async fn connect_sends_the_discovered_port_to_the_worker() {
    let w = ScriptedWorker::new().with_reply("connect", ok_response());
    let h = Harness::new(Box::new(w));
    let pid = std::process::id();
    seed_session(&h.home, pid, 41999);
    h.call("connect_session", json!({"session_id": pid})).await;
    let worker = h.worker.lock().await;
    let seen = worker
        .as_any()
        .downcast_ref::<ScriptedWorker>()
        .expect("test double")
        .requests();
    assert!(
        matches!(seen.first(), Some(WorkerRequest::Connect { port, .. }) if *port == 41999),
        "{seen:?}"
    );
    drop(worker);
    h.finish().await;
}

#[tokio::test]
async fn connect_unknown_id_matches_the_native_error() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    let r = h
        .call("connect_session", json!({"session_id": 999999}))
        .await;
    assert_eq!(r.is_error, Some(false));
    assert_eq!(
        serde_json::from_str::<Value>(&Harness::text(&r)).unwrap(),
        json!({"error": "Session '999999' not found"})
    );
    h.finish().await;
}

#[tokio::test]
async fn connect_to_a_dead_pid_says_stale_not_missing() {
    let mut h = Harness::new(Box::new(ScriptedWorker::new()));
    h.server.state.diagnostics = true;
    // Dead pid: the record exists but discovery skips it.
    let dir = h.home.join("hpeesof/de/sessions");
    std::fs::create_dir_all(dir.join("keys")).unwrap();
    let dead = 2_000_000u32;
    let record = serde_json::json!({
            "schema_version": 1, "id": dead, "host": "fedora", "exposed": false,
            "workspace_path": "/tmp/demo_wrk", "workspace_name": "demo_wrk",
            "rpyc_port": 33655, "version": "u", "pid": dead});
    std::fs::write(dir.join(format!("fedora-{dead}.json")), record.to_string()).unwrap();
    std::fs::write(dir.join("keys/fedora-33655.key"), vec![7u8; 32]).unwrap();

    let r = h.call("connect_session", json!({"session_id": dead})).await;
    let t = Harness::text(&r);
    assert!(
        t.contains("registered but its process is not running"),
        "{t}"
    );
    h.finish().await;
}

#[tokio::test]
async fn a_pid_that_merely_contains_the_id_is_not_reported_as_stale() {
    // The regression this guards: "was it registered?" used to be answered by looking for the id
    // as a *substring* of a skipped record's file name. One unrelated dead session named
    // `fedora-312345.json` was enough to make session 123 look like it had died, sending the model
    // off to restart a session that never existed instead of telling it the id is unknown.
    let mut h = Harness::new(Box::new(ScriptedWorker::new()));
    h.server.state.diagnostics = true;
    let dir = h.home.join("hpeesof/de/sessions");
    std::fs::create_dir_all(dir.join("keys")).unwrap();
    let dead = 312_345u32;
    let record = serde_json::json!({
            "schema_version": 1, "id": dead, "host": "fedora", "exposed": false,
            "workspace_path": "/tmp/demo_wrk", "workspace_name": "demo_wrk",
            "rpyc_port": 33655, "version": "u", "pid": dead});
    std::fs::write(dir.join(format!("fedora-{dead}.json")), record.to_string()).unwrap();
    std::fs::write(dir.join("keys/fedora-33655.key"), vec![7u8; 32]).unwrap();

    let t = Harness::text(&h.call("connect_session", json!({"session_id": 123})).await);
    assert!(
        t.contains("no such session id"),
        "123 is not registered merely because 312345 is: {t}"
    );
    // …while the genuinely dead session still reads as stale, not missing.
    let t = Harness::text(&h.call("connect_session", json!({"session_id": dead})).await);
    assert!(
        t.contains("registered but its process is not running"),
        "{t}"
    );
    h.finish().await;
}

#[tokio::test]
async fn connect_failure_keeps_us_idle() {
    let w = ScriptedWorker::new().with_reply(
        "connect",
        WorkerResponse {
            ok: Some(false),
            error: Some("PingError: handshake".into()),
            ..Default::default()
        },
    );
    let h = Harness::new(Box::new(w));
    let pid = std::process::id();
    seed_session(&h.home, pid, 33655);
    let r = h.call("connect_session", json!({"session_id": pid})).await;
    assert_eq!(r.is_error, Some(false));
    assert!(Harness::text(&r).contains("PingError"));
    assert_eq!(
        h.server.state.state(),
        SessionState::Idle,
        "a failed connect must not claim a session"
    );
    h.finish().await;
}

#[tokio::test]
async fn execute_requires_a_session_and_says_which_tool_to_call() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    let r = h.call("execute_python", json!({"code": "print(1)"})).await;
    let t = Harness::text(&r);
    assert_eq!(r.is_error, Some(false));
    assert!(t.contains("No active session"), "{t}");
    assert!(
        t.contains("connect_session") && t.contains("start_local_session"),
        "must name the way out: {t}"
    );
    h.finish().await;
}

#[tokio::test]
async fn execute_returns_worker_streams() {
    let reply = WorkerResponse {
        ok: Some(true),
        success: true,
        stdout: "6\n".into(),
        stderr: "".into(),
        mode: Some("remote".into()),
        ..Default::default()
    };
    let w = ScriptedWorker::new().with_reply("execute", reply);
    let h = Harness::new(Box::new(w));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h
        .call("execute_python", json!({"code": "print(6*7)"}))
        .await;
    let body: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(body["success"], true);
    assert_eq!(body["stdout"], "6\n");
    assert_eq!(body["mode"], "remote");
    h.finish().await;
}

/// The worker reports the failure on its own transport → idle + discard + recovery hint.
#[tokio::test]
async fn connection_lost_reverts_to_idle_and_discards_worker() {
    let reply = WorkerResponse {
        ok: Some(true),
        success: false,
        error: Some("PingError: session gone".into()),
        transport_error: Some("PingError: session gone".into()),
        ..Default::default()
    };
    let w = ScriptedWorker::new().with_reply("execute", reply);
    let h = Harness::new(Box::new(w));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h
        .call("execute_python", json!({"code": "de.active_workspace()"}))
        .await;
    assert_eq!(r.is_error, Some(false));
    let payload: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(payload["error"], "PingError: session gone");
    assert_eq!(payload["success"], false);
    assert_eq!(payload["mode"], "remote");
    assert_eq!(h.server.state.state(), SessionState::Idle);
    assert!(
        !h.worker.lock().await.is_running(),
        "worker holding a dead rpyc link must be discarded"
    );
    h.finish().await;
}

/// The mirror case, and the reason the classification moved out of the text: user code that
/// raises `TimeoutError` (or a library that logs `ConnectionRefusedError`) is a code error, not
/// a lost ADS session. It must leave the attachment and the REPL namespace alone.
#[tokio::test]
async fn a_user_exception_does_not_discard_a_live_session() {
    let reply = WorkerResponse {
        ok: Some(true),
        success: false,
        error: Some("TimeoutError: sim did not finish".into()),
        stderr: "libfoo: ConnectionRefusedError while retrying the cache\n".into(),
        transport_error: Some(String::new()),
        ..Default::default()
    };
    let w = ScriptedWorker::new().with_reply("execute", reply);
    let h = Harness::new(Box::new(w));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h
        .call("execute_python", json!({"code": "run_sim(timeout=1)"}))
        .await;
    // A code-level failure is returned as the normal worker envelope (`success: false`), not as
    // an MCP tool error — that is the stock shape and the golden tests pin it. What must not
    // happen is the session bookkeeping reacting to it.
    assert_ne!(
        r.is_error,
        Some(true),
        "a code error is data, not a tool error"
    );
    let body: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(body["success"], false, "the failure is still reported");
    assert_eq!(
        h.server.state.state(),
        SessionState::AttachedToGui,
        "the session was never lost"
    );
    assert!(
        h.worker.lock().await.is_running(),
        "discarding the worker here destroys the user's REPL state for no reason"
    );
    h.finish().await;
}

#[tokio::test]
async fn worker_error_also_discards_state_but_user_code_errors_do_not() {
    // (a) a *user* exception is a normal result: state survives
    let user_err = WorkerResponse {
        ok: Some(true),
        success: false,
        error: Some("NameError: name 'x'".into()),
        ..Default::default()
    };
    let h = Harness::new(Box::new(
        ScriptedWorker::new().with_reply("execute", user_err),
    ));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("execute_python", json!({"code": "x"})).await;
    let body: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(body["success"], false);
    assert_eq!(
        h.server.state.state(),
        SessionState::AttachedToGui,
        "user code failing is not a session failure"
    );
    h.finish().await;

    // (b) the worker itself dying drops the session
    struct Dead;
    impl WorkerHandle for Dead {
        fn request<'a>(
            &'a mut self,
            _r: &'a WorkerRequest,
        ) -> BoxFuture<'a, Result<WorkerResponse, Error>> {
            Box::pin(async { Err(Error::WorkerExited(Some(1))) })
        }
        fn is_running(&self) -> bool {
            true
        }
        fn pid(&self) -> Option<u32> {
            Some(1)
        }
        fn abandon(&mut self) -> BoxFuture<'_, ()> {
            Box::pin(async {})
        }
        fn as_any(&self) -> &dyn std::any::Any {
            self
        }
    }
    let h = Harness::new(Box::new(Dead));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("execute_python", json!({"code": "x"})).await;
    assert_eq!(r.is_error, Some(false));
    assert!(Harness::text(&r).contains("worker was discarded"));
    assert_eq!(h.server.state.state(), SessionState::Idle);
    h.finish().await;
}

#[tokio::test]
async fn disconnect_resets_state_and_tells_worker() {
    let w = ScriptedWorker::new().with_reply("disconnect", ok_response());
    let h = Harness::new(Box::new(w));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("disconnect_session", Value::Null).await;
    let body: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(body["disconnected"], true, "{}", Harness::text(&r));
    assert_eq!(body["mode"], "idle");
    assert_eq!(h.server.state.state(), SessionState::Idle);
    assert!(
        h.server.state.active().is_none(),
        "disconnect must forget the record"
    );
    let worker = h.worker.lock().await;
    assert!(matches!(
        worker
            .as_any()
            .downcast_ref::<ScriptedWorker>()
            .expect("test double")
            .requests()
            .first(),
        Some(WorkerRequest::Disconnect)
    ));
    drop(worker);
    h.finish().await;
}

#[tokio::test]
async fn start_local_moves_to_local_mode() {
    let w = ScriptedWorker::new().with_reply("start_local", ok_response());
    let h = Harness::new(Box::new(w));
    let r = h.call("start_local_session", Value::Null).await;
    let reply = serde_json::from_str::<Value>(&Harness::text(&r)).unwrap();
    assert_eq!(reply["mode"], "local");
    assert_eq!(reply["success"], true);
    assert_eq!(
        reply["message"],
        "Local session started. ADS packages are now available."
    );
    assert_eq!(h.server.state.state(), SessionState::LocalSession);
    h.finish().await;
}

#[tokio::test]
async fn start_local_while_attached_to_gui_is_declined_not_confusing() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("start_local_session", Value::Null).await;
    assert!(Harness::text(&r).contains("Already connected"));
    assert_eq!(
        h.server.state.state(),
        SessionState::AttachedToGui,
        "must not downgrade to local"
    );
    h.finish().await;
}

#[tokio::test]
async fn workspace_summary_needs_a_session_then_returns_the_result() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    let r = h.call("workspace_summary", Value::Null).await;
    assert!(Harness::text(&r).contains("No active session"));
    drop(h);

    let reply = WorkerResponse {
        ok: Some(true),
        success: true,
        result: Some(json!({"libraries": ["main"]})),
        ..Default::default()
    };
    let h = Harness::new(Box::new(
        ScriptedWorker::new().with_reply("workspace_summary", reply),
    ));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("workspace_summary", Value::Null).await;
    assert_eq!(
        serde_json::from_str::<Value>(&Harness::text(&r)).unwrap()["libraries"][0],
        "main"
    );
    h.finish().await;
}

#[tokio::test]
async fn workspace_summary_reports_no_workspace_like_the_worker_does() {
    for error in [
        "No workspace is open.",
        r#"{"detail":"SDK operation failed"}"#,
    ] {
        let reply = WorkerResponse {
            ok: Some(true),
            success: false,
            error: Some(error.into()),
            ..Default::default()
        };
        let h = Harness::new(Box::new(
            ScriptedWorker::new().with_reply("workspace_summary", reply),
        ));
        h.server.state.set_state(SessionState::AttachedToGui);
        let r = h.call("workspace_summary", Value::Null).await;
        assert_eq!(r.is_error, Some(false));
        let payload: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
        assert_eq!(
            payload["error"], error,
            "SDK errors remain error strings, including JSON-shaped messages"
        );
        h.finish().await;
    }
}

// -- untouched behaviours ---------------------------------------------

#[tokio::test]
async fn docs_tools_say_how_to_build_a_corpus_instead_of_returning_empty() {
    // "no corpus" and "no such API" are different facts; an empty list would let a
    // model conclude the API does not exist in this version.
    let mut h = Harness::new(Box::new(ScriptedWorker::new()));
    h.server.state.env.corpus_dir = Some(PathBuf::from("/nonexistent/ads-corpus"));
    for (tool, args) in [
        ("search_docs", json!({"query": "workspace"})),
        ("get_docs", json!({"path": ""})),
    ] {
        let r = h.call(tool, args).await;
        assert_eq!(
            r.is_error,
            Some(false),
            "{tool} must report the missing corpus when the corpus is missing"
        );
        let text = Harness::text(&r);
        assert!(text.contains("build_docs_corpus.py"), "{tool}: {text}");
        assert!(
            text.contains("/nonexistent/ads-corpus"),
            "{tool} must name the path we were given: {text}"
        );
    }
    h.finish().await;
}

fn fixture_docs() -> Vec<docs_index::FixtureDoc<'static>> {
    use docs_index::FixtureDoc as D;
    vec![
        D {
            kind: "member",
            name: "keysight.ads.de.Workspace",
            module: "keysight.ads.de",
            role: "class",
            category: "",
            signature: Some("class Workspace(path)"),
            summary: "An ADS Workspace for organizing your design work.",
            content: "Workspace\n\nAn ADS Workspace for organizing your design work.\n",
        },
        D {
            kind: "member",
            name: "keysight.ads.de.Workspace.writable_library_names",
            module: "keysight.ads.de",
            role: "property",
            category: "",
            signature: Some("property writable_library_names: set[str]"),
            summary: "Names of the libraries that are writable.",
            content: "writable_library_names\n\nNames of the libraries that are writable.\n",
        },
        D {
            kind: "page",
            name: "keysight.ads.de",
            module: "keysight.ads.de",
            role: "page",
            category: "",
            signature: None,
            summary: "ADS provides a Python environment integrated with the Design Environment.",
            content: "# Design Environment\n\nADS provides a Python environment.\n",
        },
    ]
}

#[tokio::test]
async fn index_search_returns_the_native_twenty_five_hit_budget() {
    let mut h = Harness::new(Box::new(ScriptedWorker::new()));
    let directory = h.home.join("search-cap-corpus");
    let names: Vec<_> = (0..40)
        .map(|i| format!("keysight.ads.de.CapProbe{i}"))
        .collect();
    let docs: Vec<_> = names
        .iter()
        .map(|name| docs_index::FixtureDoc {
            kind: "member",
            name,
            module: "keysight.ads.de",
            role: "class",
            category: "",
            signature: None,
            summary: "search budget probe",
            content: "search budget probe",
        })
        .collect();
    docs_index::create_corpus(&directory, &docs, &[("ads_version", "641.test")]).unwrap();
    h.server.state.env.corpus_dir = Some(directory);
    h.server.state.env.ads_root = None;
    let result = h.call("search_docs", json!({"query": "probe"})).await;
    assert_eq!(result.is_error, Some(false), "{}", Harness::text(&result));
    let hits: Value = serde_json::from_str(&Harness::text(&result)).unwrap();
    assert_eq!(hits.as_array().unwrap().len(), 25);
    h.finish().await;
}

#[tokio::test]
async fn docs_tools_answer_from_the_configured_corpus() {
    let dir = std::env::temp_dir().join(format!("ads-mcp-docs-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    docs_index::create_corpus(
        &dir,
        &fixture_docs(),
        &[
            ("ads_version", "641.test"),
            ("n_members", "2"),
            ("n_pages", "1"),
        ],
    )
    .expect("fixture corpus");
    let mut h = Harness::new(Box::new(ScriptedWorker::new()));
    h.server.state.env.corpus_dir = Some(dir.clone());
    h.server.state.env.ads_root = None;

    let mut target = ads_protocol::session::SessionRecord {
        schema_version: 1,
        id: 1,
        pid: std::process::id(),
        host: "localhost".into(),
        exposed: false,
        workspace_path: String::new(),
        workspace_name: String::new(),
        rpyc_port: 1,
        version: "650.test".into(),
        transport: None,
        provider_impl: None,
    };
    h.server.state.set_state(SessionState::AttachedToGui);
    h.server.state.set_active(&target);
    let conflict = h.call("get_docs", json!({"path": ""})).await;
    assert_eq!(conflict.is_error, Some(false));
    assert!(Harness::text(&conflict).contains("version mismatch"));
    target.version = "641.test".into();
    h.server.state.set_active(&target);

    let r = h
        .call("search_docs", json!({"query": "writable library names"}))
        .await;
    assert_eq!(r.is_error, Some(false), "{}", Harness::text(&r));
    let hits: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert!(hits.is_array(), "search_docs returns an array: {hits}");
    assert_eq!(
        hits[0]["name"],
        "keysight.ads.de.Workspace.writable_library_names"
    );
    // Stock field names, so clients and prompts written for the stock binary work.
    for key in [
        "kind", "module", "category", "name", "summary", "path", "score",
    ] {
        assert!(
            hits[0].get(key).is_some(),
            "hit missing stock field {key}: {hits}"
        );
    }
    assert_eq!(
        hits[0]["path"], "docs:api/keysight.ads.de/Workspace.writable_library_names",
        "search paths carry the stock docs: prefix"
    );

    let r = h.call("get_docs", json!({"path": ""})).await;
    let index: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(index["kind"], "category");
    assert_eq!(index["modules"][0]["name"], "keysight.ads.de");
    assert_eq!(index["modules"][0]["member_count"], 2);

    let r = h
        .call("get_docs", json!({"path": "api/keysight.ads.de/Workspace"}))
        .await;
    let text = Harness::text(&r);
    assert_eq!(r.is_error, Some(false), "{text}");
    assert!(
        text.starts_with("Workspace\n"),
        "member pages are plain text, like stock: {text:?}"
    );
    assert!(
        !text.starts_with('{'),
        "member pages must not be wrapped in JSON"
    );

    let r = h
        .call("get_docs", json!({"path": "api/keysight.ads.de"}))
        .await;
    let module: Value = serde_json::from_str(&Harness::text(&r)).unwrap();
    assert_eq!(module["kind"], "module");
    assert_eq!(module["module"], "keysight.ads.de");

    let r = h.call("get_docs", json!({"path": "no/such/page"})).await;
    assert_eq!(
        r.is_error,
        Some(false),
        "native misses are prose, without an MCP error marker"
    );
    let text = Harness::text(&r);
    assert!(
        text.contains("not found") && text.contains("get_docs(\"\")"),
        "stock wording: {text}"
    );

    // Arguments are still validated before we touch sqlite.
    let r = h.call("search_docs", json!({})).await;
    assert_eq!(r.is_error, Some(false));
    assert!(Harness::text(&r).contains("query"), "{}", Harness::text(&r));

    std::fs::remove_dir_all(&dir).unwrap();
    h.finish().await;
}

#[tokio::test]
async fn missing_arguments_are_reported() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    let r = h.call("connect_session", Value::Null).await;
    assert_eq!(r.is_error, Some(false));
    assert!(Harness::text(&r).contains("session_id"));
    let r = h.call("execute_python", Value::Null).await;
    assert!(Harness::text(&r).contains("code"));
    h.finish().await;
}

#[tokio::test]
async fn unknown_tool_is_reported() {
    let h = Harness::new(Box::new(ScriptedWorker::new()));
    let r = h.call("drop_all_libraries", Value::Null).await;
    assert!(Harness::text(&r).contains("unknown tool"));
    h.finish().await;
}

#[tokio::test]
async fn list_sessions_reports_transport_in_wire_spelling() {
    let home = std::env::temp_dir().join(format!("ads-mcp-transport-{}", tag()));
    let dir = home.join("hpeesof/de/sessions");
    std::fs::create_dir_all(dir.join("keys")).unwrap();
    let record = ads_protocol::session::SessionRecord {
        schema_version: 1,
        id: 1,
        host: "fedora".into(),
        exposed: false,
        workspace_path: "/tmp/demo_wrk".into(),
        workspace_name: "demo_wrk".into(),
        rpyc_port: 33655,
        version: "unknown".into(),
        pid: std::process::id(),
        transport: Some(ads_protocol::session::Transport::UnixToken),
        provider_impl: Some("ads-mcp-classic".into()),
    };
    std::fs::write(
        dir.join("fedora-1.json"),
        serde_json::to_vec(&record).unwrap(),
    )
    .unwrap();
    std::fs::write(record.key_path(&dir), vec![0u8; 32]).unwrap();

    let s = ServerState::with_worker(
        Env::with_home(&home),
        SurfaceMode::Native,
        Duration::from_secs(1),
        Box::new(ScriptedWorker::new()),
    );
    let mut server = AdsMcpServer::new(s);
    let default = server.dispatch("list_sessions", None).await;
    let value: Value = serde_json::from_str(&Harness::text(&default)).unwrap();
    assert!(value["sessions"][0].get("transport").is_none());
    assert!(value["sessions"][0].get("impl").is_none());
    server.state.diagnostics = true;
    let text = server.dispatch("list_sessions", None).await.content[0]
        .as_text()
        .unwrap()
        .text
        .clone();
    let _ = std::fs::remove_dir_all(&home);
    // Check the *value*, not the bytes: our text is pretty-printed (stock parity)
    // and a substring assertion would silently test the formatting instead.
    let v: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(
        v["sessions"][0]["transport"], "unix_token",
        "wrong spelling: {text}"
    );
    assert!(!text.contains("unixtoken"), "Debug spelling leaked: {text}");
}

#[tokio::test]
async fn production_construction_survives_a_machine_with_no_ads() {
    // ServerState::new must not panic when there is no ADS install: discovery
    // still answers (empty + why), so a client can always at least introspect.
    let s = ServerState::new(
        Env {
            home: "/nonexistent".into(),
            ads_root: Some("/nonexistent".into()),
            corpus_dir: None,
        },
        SurfaceMode::Native,
        Duration::from_secs(2),
    );
    let server = AdsMcpServer::new(s.with_diagnostics(true));
    let r = server.dispatch("list_sessions", None).await;
    let body: Value = serde_json::from_str(r.content[0].as_text().unwrap().text.as_str()).unwrap();
    assert_eq!(body["sessions"].as_array().unwrap().len(), 0);
    assert_eq!(
        body["skipped"].as_array().unwrap().len(),
        1,
        "must explain the unreadable registry"
    );
}

#[tokio::test]
async fn worker_spawn_failure_is_reported_as_a_tool_error() {
    // Not hermetic by design: this is the exact message a user sees when the
    // worker script or interpreter cannot be found.
    let bridge = WorkerBridge::new(WorkerConfig::new(
        "/nonexistent/python3",
        "/nonexistent/worker.py",
        Duration::from_secs(2),
    ));
    let h = Harness::new(Box::new(bridge));
    h.server.state.set_state(SessionState::AttachedToGui);
    let r = h.call("execute_python", json!({"code": "x"})).await;
    assert_eq!(r.is_error, Some(false));
    let t = Harness::text(&r);
    assert!(
        t.contains("worker script not found") || t.contains("cannot spawn"),
        "unhelpful error: {t}"
    );
    assert_eq!(
        h.server.state.state(),
        SessionState::Idle,
        "a worker we never started must not leave a session behind"
    );
    h.finish().await;
}

#[test]
fn worker_script_is_discovered_relative_to_the_repo() {
    // Run from mcp/crates/ads-mcp-classic (cargo's cwd): walking up must find
    // compat/ads_mcp_repl/worker.py, otherwise every session test silently
    // falls back to "script not found".
    let env = Env::detect();
    assert!(
        env.worker_script().is_some(),
        "could not locate compat/ads_mcp_repl/worker.py from {:?}",
        std::env::current_dir()
    );
}

#[tokio::test]
async fn local_license_denial_discards_worker_and_remains_idle() {
    let reply = WorkerResponse {
        ok: Some(false),
        error: Some("ADS license checkout denied".into()),
        ..Default::default()
    };
    let h = Harness::new(Box::new(
        ScriptedWorker::new().with_reply("start_local", reply),
    ));
    let result = h.call("start_local_session", Value::Null).await;
    let body: Value = serde_json::from_str(&Harness::text(&result)).unwrap();
    assert!(body["error"].is_string());
    assert_ne!(body["success"], true);
    assert!(Harness::text(&result).contains("license checkout denied"));
    assert!(Harness::text(&result).contains("Retry explicitly"));
    assert_eq!(h.server.state.state(), SessionState::Idle);
    assert!(!h.worker.lock().await.is_running());
    let worker = h.worker.lock().await;
    let scripted = worker.as_any().downcast_ref::<ScriptedWorker>().unwrap();
    assert_eq!(
        scripted.seen.len(),
        1,
        "failed initialization must not auto-retry"
    );
    drop(worker);
    h.finish().await;
}

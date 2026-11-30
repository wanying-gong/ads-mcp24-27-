//! The MCP server: state machine + tool dispatch.
//!
//! Structure follows Keysight's `pydelegator_mcp::server::PydelegatorMcpServer`:
//! * one `SessionState` that decides the tool surface (`active_tool_router`) and
//!   the wording of every error (`mode` in the stock binary),
//! * a single session-operation lock so two concurrent `execute_python`/
//!   `connect_session` calls cannot interleave on one rpyc connection
//!   (`lock_session_operation`),
//! * one long-lived worker; losing it is an expected event with an explicit
//!   recovery path (`recover_lost_worker`), not a crash.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use rmcp::model::{
    CallToolResult, Content, InitializeResult, ListToolsResult, PaginatedRequestParams,
    ServerCapabilities, ServerInfo, ServerNotification, ToolListChangedNotification,
};
use rmcp::service::Peer;
use rmcp::{ErrorData as McpError, RoleServer, ServerHandler};
use serde_json::{json, Value};
use tool_surface::{tools_for, SessionState, SurfaceMode};
use worker_bridge::handle::WorkerHandle;
use worker_bridge::{WorkerBridge, WorkerConfig};

use ads_protocol::errors::Error;
use ads_protocol::session::SessionRecord;
use ads_protocol::wire::{WorkerRequest, WorkerResponse};
use docs_index::{Doc, DocsIndex};

use crate::env::Env;
use crate::sessions;

/// Shared, cheaply-cloneable server state.
#[derive(Clone, Default)]
struct SessionContext {
    mode: SessionState,
    active: Option<SessionRecord>,
}

pub struct ServerState {
    pub env: Env,
    context: Arc<Mutex<SessionContext>>,
    /// Serialises session-mutating operations (Keysight: `lock_session_operation`).
    pub ops: Arc<tokio::sync::Mutex<()>>,
    pub surface: SurfaceMode,
    /// Whether to publish MCP tool `annotations`.
    ///
    /// Off by default: the stock binary publishes only `{description, inputSchema, name}`
    /// per tool (measured), and a self-written server that quietly adds fields is exactly
    /// the kind of drift a host can trip over. `--tool-annotations` opts in.
    pub tool_annotations: bool,
    /// Whether `search_docs` / `get_docs` are published at all (`--no-docs`).
    /// Hidden rather than left to fail: an offered tool that can only answer "no corpus"
    /// gets read by a model as "this API does not exist".
    pub docs_enabled: bool,
    /// Explicit extensions; the default wire payload follows the official MCP.
    pub diagnostics: bool,
    pub timeout: Duration,
    pub worker: Arc<tokio::sync::Mutex<Box<dyn WorkerHandle>>>,
    /// The worker's process-group id (0 when nothing is running), mirrored out of the bridge so a
    /// termination signal can tear the worker tree down without waiting for `worker` — the call in
    /// flight when a client vanishes is normally a long `execute_python`, and it holds that mutex.
    pub worker_pgid: Arc<std::sync::atomic::AtomicU32>,
    /// The client's peer, captured when the client finishes initializing, so a session
    /// transition can push `notifications/tools/list_changed`. `None` until then —
    /// including in unit tests, which drive `dispatch` without a transport at all.
    pub peer: Arc<tokio::sync::Mutex<Option<Peer<RoleServer>>>>,
    /// `notifications/cancelled` we received, as `"<id>: <reason>"`.
    ///
    /// We record cancellations instead of acting on them (see the `on_cancelled` handler);
    /// keeping the list makes that behaviour testable instead of something a reader has to
    /// trust the log for.
    pub cancelled: Arc<Mutex<Vec<String>>>,
}

impl ServerState {
    /// Production constructor: spawns the compat worker on first use.
    pub fn new(env: Env, surface: SurfaceMode, timeout: Duration) -> Self {
        Self::new_with_hardening(env, surface, timeout, false)
    }

    pub fn new_with_hardening(
        env: Env,
        surface: SurfaceMode,
        timeout: Duration,
        hardened: bool,
    ) -> Self {
        let env_python = std::env::var("ADS_MCP_PYTHON").ok();
        let python = worker_bridge::resolve_python(env.ads_root.as_deref(), env_python.as_deref())
            .or_else(|| {
                which(if cfg!(windows) {
                    "python.exe"
                } else {
                    "python3"
                })
            })
            .unwrap_or_else(|| PathBuf::from("/nonexistent/python3"));
        let script = env
            .worker_script()
            .unwrap_or_else(|| PathBuf::from("/nonexistent/worker.py"));
        let mut cfg = WorkerConfig::new(python, script, timeout);
        if !hardened {
            cfg.max_response_bytes = None;
        }
        // The worker imports keysight.ads.de in-process for local mode, which needs the
        // install's library path; see Env::ads_runtime_env.
        cfg.extra_env = env.ads_runtime_env();
        cfg.extra_env.push((
            "ADS_MCP_HARDENED".into(),
            if hardened { "1" } else { "0" }.into(),
        ));
        // …and `ads_runtime_env` deliberately does not touch HOME, so `--home` has to be pushed
        // separately. The worker derives the rpyc key path and ADS's scratch locations from HOME:
        // without this, `ads-mcp-classic --home X` discovered sessions under X while the worker
        // still dialled for keys in the real `~/.eesoflic`, i.e. the isolation flag isolated the
        // front-end but not the half that talks to ADS.
        cfg.extra_env
            .push(("HOME".to_string(), env.home.display().to_string()));
        #[cfg(windows)]
        cfg.extra_env
            .push(("USERPROFILE".into(), env.home.display().to_string()));
        // Unset in normal use (stock behaviour: inherit our cwd). Verification runs set
        // it so ADS's de_sim.cfg/hpeesofsim.cfg droppings cannot land in the repo and
        // leak from one gate into the next; see Env::worker_cwd.
        cfg.worker_cwd = env.worker_cwd();
        let bridge = WorkerBridge::new(cfg);
        Self::with_worker(env, surface, timeout, Box::new(bridge))
    }

    /// Test constructor (and any future alternative transport).
    pub fn with_worker(
        env: Env,
        surface: SurfaceMode,
        timeout: Duration,
        worker: Box<dyn WorkerHandle>,
    ) -> Self {
        let worker_pgid = worker
            .pgid_handle()
            .unwrap_or_else(|| Arc::new(std::sync::atomic::AtomicU32::new(0)));
        Self {
            env,
            context: Arc::default(),
            ops: Arc::default(),
            surface,
            tool_annotations: false,
            docs_enabled: true,
            diagnostics: false,
            timeout,
            worker: Arc::new(tokio::sync::Mutex::new(worker)),
            // Grabbed before the handle is boxed away, so the signal path can reach the process
            // group without waiting on the worker mutex (a long `execute_python` holds that).
            worker_pgid: worker_pgid.clone(),
            peer: Arc::default(),
            cancelled: Arc::default(),
        }
    }

    /// Turn the docs tools on or off (off means *absent from `tools/list`*, not failing).
    pub fn with_docs_enabled(mut self, on: bool) -> Self {
        self.docs_enabled = on;
        self
    }

    pub fn with_diagnostics(mut self, on: bool) -> Self {
        self.diagnostics = on;
        self
    }

    /// Opt in to publishing MCP tool annotations (off by default, to match the stock
    /// binary's tool objects).
    pub fn with_tool_annotations(mut self, on: bool) -> Self {
        self.tool_annotations = on;
        self
    }

    /// The tools this server publishes right now: the surface for the current mode and
    /// state, minus the docs tools when they are switched off.
    pub fn published_tools(&self) -> Vec<rmcp::model::Tool> {
        let mut tools = tools_for(self.surface, self.state());
        // The 651 reference dropped schema titles while retaining validation keywords.
        if self.env.updated_mcp_contract() {
            for tool in &mut tools {
                if tool.input_schema.contains_key("title") {
                    Arc::make_mut(&mut tool.input_schema).remove("title");
                }
            }
        }
        if !self.docs_enabled {
            tools = tool_surface::without_docs(tools);
        }
        if !self.tool_annotations {
            tools = tool_surface::without_annotations(tools);
        }
        tools
    }

    pub fn state(&self) -> SessionState {
        self.snapshot().mode
    }

    fn snapshot(&self) -> SessionContext {
        self.context
            .lock()
            .expect("session context lock poisoned")
            .clone()
    }

    pub fn set_state(&self, mode: SessionState) {
        let mut context = self.context.lock().expect("session context lock poisoned");
        context.mode = mode;
        if mode != SessionState::AttachedToGui {
            context.active = None;
        }
    }

    /// Publish the mode and record atomically, so readers cannot see half a transition.
    pub fn set_active(&self, record: &SessionRecord) {
        *self.context.lock().expect("session context lock poisoned") = SessionContext {
            mode: SessionState::AttachedToGui,
            active: Some(record.clone()),
        };
    }

    pub fn active(&self) -> Option<SessionRecord> {
        self.snapshot().active
    }

    /// Record that the client gave up on a request (we still run it — the `on_cancelled`
    /// handler explains why).
    pub fn note_cancelled(&self, request_id: &str, reason: &str) {
        let mut notes = self.cancelled.lock().expect("cancelled list lock poisoned");
        if notes.len() == 128 {
            notes.remove(0);
        }
        notes.push(format!(
            "{}: {}",
            request_id.chars().take(128).collect::<String>(),
            reason.chars().take(1024).collect::<String>()
        ));
    }

    /// Cancellations recorded so far; empty until a client sends one.
    pub fn cancelled_notes(&self) -> Vec<String> {
        self.cancelled
            .lock()
            .expect("cancelled list lock poisoned")
            .clone()
    }

    pub async fn attach_peer(&self, peer: Peer<RoleServer>) {
        *self.peer.lock().await = Some(peer);
    }

    /// Push `notifications/tools/list_changed`.
    ///
    /// A delivery failure is logged and swallowed: the client can always call
    /// `tools/list` itself, and failing a `connect_session` that actually succeeded
    /// because a notification could not be written would be a bad trade.
    pub async fn notify_tools_changed(&self) {
        let peer = self.peer.lock().await.clone();
        let Some(peer) = peer else {
            tracing::debug!("no client peer yet; skipping notifications/tools/list_changed");
            return;
        };
        let notification =
            ServerNotification::ToolListChangedNotification(ToolListChangedNotification::default());
        // Bounded on purpose. `send_notification` awaits the client's outbound queue; a client that
        // has stopped reading (or a stdout that has stopped draining) used to hold that await — and
        // with it the session lock — indefinitely, wedging every later tool call behind one
        // undeliverable notification. The client can always call `tools/list` itself.
        const NOTIFY_BUDGET: Duration = Duration::from_millis(500);
        match tokio::time::timeout(NOTIFY_BUDGET, peer.send_notification(notification)).await {
            Ok(Ok(())) => tracing::debug!("sent notifications/tools/list_changed"),
            Ok(Err(err)) => {
                tracing::warn!(%err, "could not deliver notifications/tools/list_changed")
            }
            Err(_) => tracing::warn!(
                "client did not drain the notification queue within {:?}; continuing without it",
                NOTIFY_BUDGET
            ),
        }
    }

    /// `native` | `split`, for messages that must tell the caller which surface they
    /// are talking to (only `split` changes the tool list with state).
    pub fn surface_word(&self) -> &'static str {
        match self.surface {
            SurfaceMode::Native => "native",
            SurfaceMode::Split => "split",
        }
    }

    /// The word the stock binary writes into `mode`: `idle` | `remote` | `local`
    /// (its own state-machine log strings say exactly these).
    pub fn mode(&self) -> &'static str {
        match self.state() {
            SessionState::Idle => "idle",
            SessionState::AttachedToGui => "remote",
            SessionState::LocalSession => "local",
        }
    }
}

fn which(name: &str) -> Option<PathBuf> {
    std::env::var_os("PATH").and_then(|paths| {
        std::env::split_paths(&paths)
            .map(|dir| dir.join(name))
            .find(|p| p.is_file())
    })
}

pub struct AdsMcpServer {
    state: ServerState,
}

impl AdsMcpServer {
    pub fn new(state: ServerState) -> Self {
        Self { state }
    }

    /// Pretty, key-sorted text — what the stock binary emits for struct-shaped
    /// results: `serde_json::to_string_pretty(&Value)`, and because `Value` is a
    /// `BTreeMap` the keys come out alphabetically. Locked by
    /// `tests/golden/tool_texts.json`; clients parse it, so the shape matters more
    /// than the indentation, but matching it keeps our output diffable against
    /// stock logs.
    fn text_pretty(value: &Value) -> CallToolResult {
        CallToolResult::success(vec![Content::text(
            serde_json::to_string_pretty(value).unwrap_or_else(|_| value.to_string()),
        )])
    }

    /// Compact text — the stock binary builds a few replies (disconnect, plain
    /// `{"error": …}`) without indentation; those are reproduced byte-for-byte.
    fn text_compact(value: &Value) -> CallToolResult {
        CallToolResult::success(vec![Content::text(value.to_string())])
    }

    /// Verbatim passthrough: the remote worker already produced the JSON string and
    /// re-serialising it would silently reorder keys the user's own code wrote.
    fn text_raw(text: String) -> CallToolResult {
        CallToolResult::success(vec![Content::text(text)])
    }

    /// Tool-level failure carrying a JSON body, for the cases where the stock binary
    /// answers with `{"error": …}` rather than prose.
    fn tool_error_json(value: &Value) -> CallToolResult {
        CallToolResult::error(vec![Content::text(value.to_string())])
    }

    /// The worker envelope, echoed the way the stock binary echoes it: `id`, `ok`,
    /// `mode`, `stdout`, `stderr`, `success` and `error` when set. `id` is the worker
    /// request id; it is an internal detail, but stock logs have it and dropping it
    /// makes cross-checking our output against theirs needlessly hard.
    fn text_worker_envelope(resp: &WorkerResponse, fallback_mode: &str) -> CallToolResult {
        let mut body = json!({
            "id": resp.id,
            "ok": resp.ok.unwrap_or(true),
            "mode": resp.mode.clone().unwrap_or_else(|| fallback_mode.to_string()),
            "stdout": resp.stdout,
            "stderr": resp.stderr,
            "success": resp.success,
        });
        if let Some(err) = &resp.error {
            body["error"] = json!(err);
        }
        Self::text_pretty(&body)
    }

    /// Tool-level failure: a JSON-RPC *result* with `isError`, not a protocol error,
    /// so the model sees the message and can react.
    fn tool_error(msg: impl Into<String>) -> CallToolResult {
        // Encode the failure before adapting its MCP marker. An SDK message may
        // itself be valid JSON; parsing that message as a result would hide errors.
        Self::tool_error_json(&json!({"error": msg.into()}))
    }

    fn arg_str<'a>(
        args: &'a Option<serde_json::Map<String, Value>>,
        name: &str,
    ) -> Result<&'a str, String> {
        args.as_ref()
            .and_then(|a| a.get(name))
            .and_then(|v| v.as_str())
            .ok_or_else(|| format!("missing required string argument '{name}'"))
    }

    fn arg_u64(args: &Option<serde_json::Map<String, Value>>, name: &str) -> Result<u64, String> {
        args.as_ref()
            .and_then(|a| a.get(name))
            .and_then(|v| v.as_u64())
            .ok_or_else(|| format!("missing required integer argument '{name}'"))
    }

    /// In-process entry point for the eight tools. Public so integration tests
    /// (and any future non-MCP harness, e.g. a CLI) can drive one tool directly.
    pub async fn dispatch(
        &self,
        name: &str,
        args: Option<serde_json::Map<String, Value>>,
    ) -> CallToolResult {
        if matches!(name, "search_docs" | "get_docs") {
            match self.native_documentation(name, &args).await {
                Ok(Some(reply)) => return reply,
                Ok(None) => {}
                Err(error) => return self.public_reply(name, Self::tool_error(error)),
            }
        }
        let reply = match name {
            "list_sessions" => self.list_sessions().await,
            "connect_session" => match Self::arg_u64(&args, "session_id") {
                Ok(id) => self.connect_session(id).await,
                Err(e) => Self::tool_error(e),
            },
            "disconnect_session" => self.disconnect_session().await,
            "start_local_session" => self.start_local_session().await,
            "execute_python" => match Self::arg_str(&args, "code") {
                Ok(code) => self.execute_python(code).await,
                Err(e) => Self::tool_error(e),
            },
            "workspace_summary" => self.workspace_summary().await,
            "search_docs" => match Self::arg_str(&args, "query") {
                Ok(q) => self.search_docs(q),
                Err(e) => Self::tool_error(e),
            },
            "get_docs" => match Self::arg_str(&args, "path") {
                Ok(p) => self.get_docs(p),
                Err(e) => Self::tool_error(e),
            },
            other => Self::tool_error(format!("unknown tool: {other}")),
        };
        self.public_reply(name, reply)
    }

    /// Keep internal diagnostics out of the default, native-compatible tool result.
    fn public_reply(&self, tool: &str, mut reply: CallToolResult) -> CallToolResult {
        if self.state.diagnostics {
            return reply;
        }
        if reply.is_error != Some(true)
            && !matches!(
                tool,
                "list_sessions" | "connect_session" | "start_local_session"
            )
        {
            return reply;
        }
        let Some(text) = reply.content.first().and_then(|content| content.as_text()) else {
            return reply;
        };
        let mut payload = serde_json::from_str::<Value>(&text.text)
            .unwrap_or_else(|_| json!({"error": text.text}));
        if reply.is_error == Some(true) {
            if !payload.is_object() {
                payload = json!({"error": text.text});
            }
            if tool == "workspace_summary" && payload["error"].as_str() == Some(NO_SESSION) {
                payload["error"] = json!(NO_SESSION_SUMMARY);
            }
            return Self::text_compact(&payload);
        }
        let fields: Option<&[&str]> = match tool {
            "list_sessions" => Some(&["active", "discovery_dir", "mode", "sessions"]),
            "start_local_session" if payload["mode"] == "local" => {
                Some(&["success", "message", "mode"])
            }
            "connect_session" if payload["connected"] == true => {
                Some(&["connected", "mode", "note", "session"])
            }
            _ => None,
        };
        if let Some(fields) = fields {
            if let Some(object) = payload.as_object_mut() {
                object.retain(|key, _| fields.contains(&key.as_str()));
            }
            for key in ["active", "session"] {
                if let Some(record) = payload.get_mut(key).and_then(Value::as_object_mut) {
                    record.retain(|key, _| NATIVE_SESSION_FIELDS.contains(&key.as_str()));
                }
            }
            if let Some(sessions) = payload.get_mut("sessions").and_then(Value::as_array_mut) {
                for record in sessions.iter_mut().filter_map(Value::as_object_mut) {
                    record.retain(|key, _| NATIVE_SESSION_FIELDS.contains(&key.as_str()));
                }
            }
            reply = Self::text_pretty(&payload);
        }
        reply
    }

    // -- tools -------------------------------------------------------------

    async fn native_documentation(
        &self,
        tool: &str,
        arguments: &Option<serde_json::Map<String, Value>>,
    ) -> Result<Option<CallToolResult>, String> {
        let backend = std::env::var("ADS_MCP_DOCS_BACKEND").unwrap_or_else(|_| "auto".into());
        if !matches!(backend.as_str(), "auto" | "native" | "index") {
            return Err(format!(
                "Invalid ADS_MCP_DOCS_BACKEND: {backend}; use auto, native or index"
            ));
        }
        // Auto uses our version-specific index and ranking. Native is an explicit
        // opt-in reference reader; it must not bypass improved default search.
        if backend != "native" {
            return Ok(None);
        }
        let target = self.documentation_version();
        let root = crate::native_docs::installation(&self.state.env, target.as_deref());
        let root = root.filter(|root| crate::native_docs::available(root));
        let Some(root) = root else {
            return if backend == "native" {
                Err("No native documentation server for the target ADS build. Prepare an index and use ADS_MCP_DOCS_BACKEND=index.".into())
            } else {
                Ok(None)
            };
        };
        let field = if tool == "get_docs" { "path" } else { "query" };
        Self::arg_str(arguments, field)?;
        crate::native_docs::call(
            &root,
            &self.state.env.home,
            tool,
            arguments.clone().unwrap_or_default(),
            self.state.timeout,
        )
        .await
        .map(Some)
    }

    /// The wire shape of a registry record: the nine upstream fields plus our
    /// `transport` extension. Shared by `list_sessions` and `connect_session` so the
    /// two can never drift.
    fn record_json(s: &SessionRecord) -> Value {
        json!({
            "schema_version": s.schema_version,
            "id": s.id,
            "host": s.host,
            "exposed": s.exposed,
            "workspace_path": s.workspace_path,
            "workspace_name": s.workspace_name,
            "rpyc_port": s.rpyc_port,
            "version": s.version,
            "pid": s.pid,
            // serde gives "tls_psk"/"unix_token"; Debug would leak "tlspsk".
            // Extension over stock, which only ever speaks TLS-PSK.
            "transport": s.transport().as_str(),
        })
    }

    async fn list_sessions(&self) -> CallToolResult {
        let disc = sessions::discover(&self.state.env.session_dir());
        let sessions: Vec<Value> = disc.sessions.iter().map(Self::record_json).collect();
        let active = self.state.active().map(|mut record| {
            if let Some(fresh) = disc.sessions.iter().find(|fresh| {
                fresh.pid == record.pid
                    && fresh.rpyc_port == record.rpyc_port
                    && fresh.host == record.host
                    && fresh.transport() == record.transport()
            }) {
                record.workspace_path.clone_from(&fresh.workspace_path);
                record.workspace_name.clone_from(&fresh.workspace_name);
                record.version.clone_from(&fresh.version);
            }
            Self::record_json(&record)
        });
        Self::text_pretty(&json!({
            // Stock keys: active / discovery_dir / mode / sessions. `connected`,
            // `skipped` and `worker_pid` are ours, all derived from the same state.
            "active": active,
            "discovery_dir": disc.dirs_scanned.first().cloned().unwrap_or_default(),
            "mode": self.state.mode(),
            "sessions": sessions,
            "connected": self.state.state().is_attached(),
            "skipped": disc.skipped,
            "worker_pid": self.state.worker.lock().await.pid(),
        }))
    }

    async fn connect_session(&self, session_id: u64) -> CallToolResult {
        let disc = sessions::discover(&self.state.env.session_dir());
        let Some(record) = disc
            .sessions
            .iter()
            .find(|s| s.id == session_id || s.pid as u64 == session_id)
        else {
            if !self.state.diagnostics {
                return Self::text_compact(
                    &json!({"error": format!("Session '{session_id}' not found")}),
                );
            }
            // Distinguish "never existed" from "found but dead" so the model can act.
            // Exact numeric comparison. This read `s.file.contains(&id.to_string())` before, which
            // reported "registered but dead" for any id that merely *appeared* inside another
            // session's file name: asking for session 123 while `fedora-312345.json` existed told the
            // model its session had died when it had never existed. A substring test on a name is how
            // `design%` once swallowed `DesignCloud/` — same failure, different layer.
            if disc
                .skipped
                .iter()
                .any(|s| s.pid.map(u64::from) == Some(session_id))
            {
                return Self::tool_error(Error::StaleSession(session_id).to_string());
            }
            return Self::tool_error(format!(
                "{}; run list_sessions first (registry: {})",
                Error::NoSuchSession(session_id),
                self.state.env.session_dir().display()
            ));
        };
        let req = WorkerRequest::Connect {
            expected_pid: Some(record.pid),
            port: record.rpyc_port,
            // The worker derives the key path from HOME, like the stock worker.
            host: None,
            transport: Some(record.transport().as_str().to_owned()),
            key_path: Some(
                record
                    .key_path(&self.state.env.session_dir())
                    .display()
                    .to_string(),
            ),
        };
        let mut worker = self.state.worker.lock().await;
        match worker.request(&req).await {
            Ok(resp) if resp.ok.unwrap_or(resp.success) => {
                self.state.set_active(record);
                let mut reply = json!({
                    "connected": true,
                    "mode": "remote",
                    // Measured reference wording retained for client compatibility.
                    "note": "All execute_python calls now run inside the remote ADS process.",
                    "session": Self::record_json(record),
                });
                if let Some(report) = resp.result {
                    reply["initialization"] = report;
                }
                Self::text_pretty(&reply)
            }
            outcome => {
                self.state.set_state(SessionState::Idle);
                worker.abandon().await;
                let detail = match outcome {
                    Ok(resp) => resp
                        .error
                        .unwrap_or_else(|| "worker refused the connection".into()),
                    Err(error) => error.to_string(),
                };
                Self::tool_error(format!(
                    "connect to session {session_id} failed: {detail}; no session is active. \
                     Run list_sessions and reconnect."
                ))
            }
        }
    }

    async fn disconnect_session(&self) -> CallToolResult {
        let mut worker = self.state.worker.lock().await;
        let outcome = worker.request(&WorkerRequest::Disconnect).await;
        match outcome {
            // `unwrap_or(true)` used to mean "a response with neither field is a disconnect", and
            // the state was set to Idle before the answer was even looked at: a worker that
            // disagreed still left us claiming Idle while the ADS session sat attached.
            Ok(resp) if resp.ok.unwrap_or(resp.success) => {
                self.state.set_state(SessionState::Idle);
                Self::text_compact(&json!({
                    "disconnected": true,
                    "message": "Disconnected. Use connect_session or start_local_session to resume.",
                    "mode": "idle",
                }))
            }
            Ok(resp) => Self::tool_error(
                resp.error
                    .unwrap_or_else(|| "disconnect failed without an error string".into()),
            ),
            Err(e) => {
                drop(worker);
                // A worker we cannot talk to cannot keep an attachment either.
                self.state.set_state(SessionState::Idle);
                self.state.worker.lock().await.abandon().await;
                Self::tool_error(format!(
                    "disconnect failed and the worker was discarded: {e}"
                ))
            }
        }
    }

    async fn start_local_session(&self) -> CallToolResult {
        if self.state.state() == SessionState::AttachedToGui {
            return Self::text_pretty(&json!({
                "mode": "remote",
                "note": "Already connected to a remote ADS session. Local mode is unnecessary.",
            }));
        }
        let mut worker = self.state.worker.lock().await;
        match worker.request(&WorkerRequest::StartLocal).await {
            Ok(resp) if resp.ok.unwrap_or(resp.success) => {
                self.state.set_state(SessionState::LocalSession);
                let mut reply = json!({
                    "success": true,
                    "message": "Local session started. ADS packages are now available.",
                    "connected": true,
                    "mode": "local",
                    "note": "Local session started. ADS packages are now available.",
                    "pid": worker.pid(),
                });
                if let Some(report) = resp.result {
                    reply["initialization"] = report;
                }
                Self::text_pretty(&reply)
            }
            failure => {
                let error = match failure {
                    Ok(resp) => resp.error.unwrap_or_else(|| "start_local failed".into()),
                    Err(error) => error.to_string(),
                };
                // A partially initialized SDK must not retain helpers or silently
                // retry checkout on the next unrelated operation.
                worker.abandon().await;
                self.state.set_state(SessionState::Idle);
                Self::tool_error(format!(
                    "start_local_session failed: {error}. Initialization stopped; check ADS license configuration, the client's inherited or explicit environment, DISPLAY and the selected SDK. Retry explicitly after correcting the cause."
                ))
            }
        }
    }

    async fn execute_python(&self, code: &str) -> CallToolResult {
        if !self.state.state().is_attached() {
            return Self::tool_error_json(&json!({"error": NO_SESSION, "success": false}));
        }
        let mut worker = self.state.worker.lock().await;
        match worker
            .request(&WorkerRequest::Execute {
                code: code.to_string(),
            })
            .await
        {
            Ok(resp) if resp.is_connection_lost() => {
                // Keysight: "state: connection lost, reverting to idle".
                self.state.set_state(SessionState::Idle);
                worker.abandon().await;
                if !self.state.diagnostics {
                    return Self::text_worker_envelope(&resp, "remote");
                }
                Self::tool_error(format!(
                    "connection to the ADS session was lost ({}); the worker was discarded and \
                     the REPL state is gone. Call list_sessions and connect again.",
                    resp.error.as_deref().unwrap_or(&resp.stderr)
                ))
            }
            Ok(resp) => Self::text_worker_envelope(&resp, self.state.mode()),
            Err(e) => {
                // A dead or timed-out worker cannot keep our REPL state.
                let remote = self.state.state() == SessionState::AttachedToGui;
                self.state.set_state(SessionState::Idle);
                worker.abandon().await;
                let uncertainty = if remote {
                    "; remote execution may still be running. Inspect ADS before retrying mutating code"
                } else {
                    ""
                };
                Self::tool_error(format!("execute_python failed: {e}; the worker was discarded, so any REPL state is gone{uncertainty}"))
            }
        }
    }

    async fn workspace_summary(&self) -> CallToolResult {
        if !self.state.state().is_attached() {
            return Self::tool_error_json(&json!({"error": NO_SESSION}));
        }
        let mut worker = self.state.worker.lock().await;
        match worker.request(&WorkerRequest::WorkspaceSummary).await {
            // The remote built this JSON itself; pass the string through untouched.
            Ok(resp) if resp.success => match resp.result {
                Some(Value::String(raw)) => Self::text_raw(raw),
                Some(other) => Self::text_pretty(&other),
                None => Self::text_pretty(&json!({"result": null})),
            },
            Ok(resp) if resp.is_connection_lost() => {
                // Same bookkeeping as execute_python: if the session went away during this call,
                // leaving the state Attached means every later call fails with "no worker" instead
                // of the accurate "not connected; run list_sessions".
                self.state.set_state(SessionState::Idle);
                worker.abandon().await;
                if !self.state.diagnostics {
                    return Self::tool_error(
                        resp.error.unwrap_or_else(|| "connection closed".into()),
                    );
                }
                Self::tool_error(format!(
                    "connection to the ADS session was lost ({}); the worker was discarded",
                    resp.transport_error
                        .as_deref()
                        .filter(|s| !s.is_empty())
                        .or(resp.error.as_deref())
                        .unwrap_or("no detail from the worker")
                ))
            }
            Ok(resp) => Self::tool_error(
                resp.error
                    .unwrap_or_else(|| "workspace_summary failed".into()),
            ),
            Err(e) => {
                // Was: report the error and keep both the attachment and the dead worker, so the
                // only way out was a reconnect.
                self.state.set_state(SessionState::Idle);
                worker.abandon().await;
                Self::tool_error(format!(
                    "workspace_summary failed: {e}; the worker was discarded"
                ))
            }
        }
    }

    // -- docs ---------------------------------------------------------------

    fn documentation_version(&self) -> Option<String> {
        if let Ok(version) = std::env::var("ADS_MCP_TARGET_VERSION") {
            return Some(version);
        }
        if let Some(record) = self.state.active() {
            if let Some(root) =
                crate::native_docs::installation_for_process(&self.state.env, record.pid)
            {
                return crate::env::version_stamp(&root);
            }
            return Some(record.version);
        }
        self.state.env.ads_version_stamp()
    }

    /// Open this install's docs corpus, or explain how to build one.
    ///
    /// Never an empty result: "this version has no corpus" and "the API you asked
    /// about does not exist" are different facts, and a model cannot tell them apart
    /// from `[]`.
    fn open_docs(&self) -> Result<DocsIndex, CallToolResult> {
        let version = self.documentation_version();
        if self.state.state() == SessionState::AttachedToGui
            && version
                .as_deref()
                .is_none_or(|v| v.is_empty() || v.starts_with("unknown"))
        {
            return Err(Self::tool_error("The connected session did not report its ADS build. \
                Set ADS_MCP_TARGET_VERSION to its verified build stamp before querying documentation."));
        }
        let root = self
            .state
            .env
            .ads_root
            .as_deref()
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "unset".into());
        match self.state.env.docs_corpus_for_version(version.as_deref()) {
            None => Err(Self::tool_error(format!(
                "no documentation corpus is configured for this front-end (HPEESOF_DIR={root}). \
                 Build one with: python3 tools/build_docs_corpus.py --ads-root <ADS install dir>, \
                 or set ADS_MCP_CORPUS to an existing corpus dir."
            ))),
            Some(dir) => {
                let index = DocsIndex::open(&dir).map_err(|e| Self::tool_error(e.to_string()))?;
                if let Some(expected) = version.as_deref() {
                    if index.meta.ads_version != expected {
                        return Err(Self::tool_error(format!(
                            "Documentation version mismatch: target {expected}, corpus {} at {}. \
                             Select or build the target version's corpus.",
                            index.meta.ads_version,
                            dir.display()
                        )));
                    }
                }
                Ok(index)
            }
        }
    }

    /// BM25 over this version's own corpus. Field names follow the stock
    /// `search_docs` output (`kind/module/category/name/summary/path/score`), and
    /// `score` is higher-is-better like theirs.
    fn search_docs(&self, query: &str) -> CallToolResult {
        let index = match self.open_docs() {
            Ok(i) => i,
            Err(r) => return r,
        };
        match index.search(query, None, None, SEARCH_LIMIT) {
            Ok(hits) if hits.is_empty() => {
                Self::text_raw(format!("No results found for '{query}'."))
            }
            Ok(hits) => match serde_json::to_value(&hits) {
                Ok(v) => Self::text_pretty(&v),
                Err(e) => Self::tool_error(format!("failed to serialise the hits: {e}")),
            },
            Err(e) => Self::tool_error(e.to_string()),
        }
    }

    /// `get_docs` mirrors stock's shapes: JSON objects for the index, module and guide
    /// pages, and **plain text** for member pages (`docs-index` decides which).
    fn get_docs(&self, path: &str) -> CallToolResult {
        let index = match self.open_docs() {
            Ok(i) => i,
            Err(r) => return r,
        };
        match index.get(path) {
            Ok(Some(Doc::Member { content, .. })) => Self::text_raw(content),
            Ok(Some(doc)) => match serde_json::to_value(&doc) {
                Ok(v) => Self::text_pretty(&v),
                Err(e) => Self::tool_error(format!("failed to serialise the document: {e}")),
            },
            // A missing page is plain text, with isError=false in the reference.
            Ok(None) => Self::text_raw(format!(
                // Stock echoes the path *without* the `docs:` prefix it accepts on input
                // (measured); keeping the prefix here would make a client's own
                // substring match on the echoed path fail for no reason.
                "Page '{}' not found. Use get_docs(\"\") for the top-level index.",
                path.strip_prefix("docs:").unwrap_or(path)
            )),
            Err(e) => Self::tool_error(e.to_string()),
        }
    }
}

/// What the host tells its model about this server — the equivalent of stock's
/// `instructions` payload.
///
/// Functional text, not decoration: it decides whether the model looks something up before
/// guessing, whether it knows the REPL is persistent, and whether it discovers the hard way
/// that an ADS workspace directory has to end in `_wrk`. Kept in its own file so the parity
/// harness can read exactly what ships.
///
/// Every `docs:` path in it must resolve in our own corpus — asserted by
/// `tools/verify_feature_parity.py`, because advertising a path we cannot serve is the same
/// dead link we refuse to publish in the docs index.
const INSTRUCTIONS: &str = include_str!("instructions.md");

// Short measured reference errors intentionally preserve the public wire contract.
// This does not establish permission for other reference implementation material.
const NO_SESSION: &str = "No active session. Use connect_session to connect to a running ADS UI, or start_local_session for headless mode. Call list_sessions to see available sessions.";
const NO_SESSION_SUMMARY: &str = "No active session. Use connect_session to connect to a running ADS UI, or start_local_session for headless mode.";

/// Match the measured native search result budget; the tool has no limit argument.
const SEARCH_LIMIT: usize = 25;
const NATIVE_SESSION_FIELDS: &[&str] = &[
    "schema_version",
    "id",
    "host",
    "exposed",
    "workspace_path",
    "workspace_name",
    "rpyc_port",
    "version",
    "pid",
];

impl AdsMcpServer {
    /// Tool names a client would get from `tools/list` right now. Compared before and
    /// after a session-mutating call to decide whether `tools/list_changed` is due.
    /// Why a tool call was refused as "not a tool I can run right now".
    ///
    /// The distinction that matters to the caller is between a typo and a tool that
    /// exists but is hidden in this state — the second one has a next step
    /// (`connect_session` / `start_local_session`), the first one does not.
    fn unknown_tool_message(&self, name: &str, visible: &[rmcp::model::Tool]) -> String {
        let shown: Vec<&str> = visible.iter().map(|t| t.name.as_ref()).collect();
        if !self.state.docs_enabled && tool_surface::DOCS_TOOL_NAMES.contains(&name) {
            return format!(
                "unknown tool {name:?}: this server runs with --no-docs (or ADS_MCP_NO_DOCS=1), \
                 so the documentation tools are not published. Remove the flag to use them; if \
                 no corpus exists yet, build one with tools/build_docs_corpus.py.",
            );
        }
        if tool_surface::ALL_TOOL_NAMES.contains(&name) {
            return format!(
                "unknown tool {name:?}: it is not offered in {} mode while {}. \
                 Tools right now: {}. To reach {name:?}, change state first \
                 (list_sessions, then connect_session; or start_local_session).",
                self.state.surface_word(),
                self.state.mode(),
                shown.join(", "),
            );
        }
        format!(
            "unknown tool {name:?}. Tools right now: {}. If you meant an ADS API call, \
             that is what execute_python is for — not a tool name.",
            shown.join(", "),
        )
    }

    pub fn visible_tools(&self) -> Vec<String> {
        self.state
            .published_tools()
            .into_iter()
            .map(|tool| tool.name.to_string())
            .collect()
    }
}

impl ServerHandler for AdsMcpServer {
    fn get_info(&self) -> ServerInfo {
        // Advertise `listChanged` only where we actually push it. In `native` the surface
        // is static (deliberately, to match stock), and stock itself advertises
        // `{"tools": {}}` with no listChanged at all — so the
        // default mode is now byte-equivalent to stock here, and only `split`, where the
        // surface really does move, claims the capability.
        let caps = ServerCapabilities::builder().enable_tools();
        let capabilities = match self.state.surface {
            SurfaceMode::Split => caps.enable_tool_list_changed().build(),
            SurfaceMode::Native => caps.build(),
        };
        let mut info = InitializeResult::new(capabilities);
        // `Implementation` is `#[non_exhaustive]`: build it up field by field.
        info.server_info.name = ads_protocol::SERVER_NAME.to_string();
        info.server_info.version = ads_protocol::SERVER_VERSION.to_string();
        // Stock sends `instructions` as pretty-printed JSON — `{"content": "..."}` —
        // rather than as prose (measured), so we keep that envelope: a host that parses it
        // stays working, and ours is the field a model actually reads to learn the toolset.
        info.instructions = Some(
            serde_json::to_string_pretty(&serde_json::json!({ "content": INSTRUCTIONS }))
                .expect("instructions serialise"),
        );
        info
    }

    fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: rmcp::service::RequestContext<RoleServer>,
    ) -> impl std::future::Future<Output = Result<ListToolsResult, McpError>> + Send + '_ {
        let tools = self.state.published_tools();
        std::future::ready(Ok(ListToolsResult::with_all_items(tools)))
    }

    fn on_initialized(
        &self,
        context: rmcp::service::NotificationContext<RoleServer>,
    ) -> impl std::future::Future<Output = ()> + Send + '_ {
        // The peer is our only way to reach the client unprompted; grab it here because
        // this is the first point where a notification is guaranteed to be deliverable.
        let peer = context.peer.clone();
        let state = &self.state;
        async move { state.attach_peer(peer).await }
    }

    /// Record cancellation without interrupting the ADS interpreter. An RPyC
    /// disconnect would leave the GUI code running and lose our worker state.
    /// Stdio applies the selected build's reply policy after the call completes.
    fn on_cancelled(
        &self,
        notification: rmcp::model::CancelledNotificationParam,
        _context: rmcp::service::NotificationContext<RoleServer>,
    ) -> impl std::future::Future<Output = ()> + Send + '_ {
        let request_id = notification.request_id.to_string();
        let reason = notification.reason.clone().unwrap_or_default();
        tracing::info!(
            request_id = %request_id,
            reason = %reason,
            "client cancelled; dispatched ADS code can still run to completion"
        );
        self.state.note_cancelled(&request_id, &reason);
        std::future::ready(())
    }

    fn call_tool(
        &self,
        request: rmcp::model::CallToolRequestParams,
        _context: rmcp::service::RequestContext<RoleServer>,
    ) -> impl std::future::Future<Output = Result<CallToolResult, McpError>> + Send + '_ {
        let name = request.name.to_string();
        let args = request.arguments;
        let ops = Arc::clone(&self.state.ops);
        async move {
            // Request-level refusals go out as JSON-RPC `Invalid params` (-32602), the
            // way the stock binary answers them (measured — tools/verify_protocol_matrix.py):
            // "you called this wrong" and "the tool ran and refused" are different facts,
            // and clients (and models) lose one of them if both land in `isError`.
            // The message still has to teach, so each refusal names the fix.
            let visible = self.state.published_tools();
            let Some(tool) = visible.iter().find(|t| t.name.as_ref() == name.as_str()) else {
                return Err(McpError::invalid_params(
                    if self.state.diagnostics
                        || self.state.surface != SurfaceMode::Native
                        || !self.state.docs_enabled
                    {
                        self.unknown_tool_message(&name, &visible)
                    } else {
                        "tool not found".into()
                    },
                    None,
                ));
            };
            let validation = if self.state.diagnostics {
                tool_surface::validate_args(&name, &tool.input_schema, &args)
            } else {
                crate::arguments::validate(&name, &args)
            };
            if let Err(problem) = validation {
                if self.state.env.updated_mcp_contract()
                    && matches!(
                        name.as_str(),
                        "connect_session" | "execute_python" | "get_docs" | "search_docs"
                    )
                    && !self.state.diagnostics
                {
                    return Ok(CallToolResult::error(vec![Content::text(problem)]));
                }
                return Err(McpError::invalid_params(problem, None));
            }
            // Only these can move SessionState, and `execute_python` is in the list because
            // losing the worker mid-call moves it back to Idle.
            let mutating = matches!(
                name.as_str(),
                "connect_session"
                    | "disconnect_session"
                    | "start_local_session"
                    | "execute_python"
                    | "workspace_summary"
            );
            // Documentation and registry reads do not take the operation lock. Summary does:
            // detecting a lost connection changes the session and its visible tool surface.
            let _guard = if mutating {
                Some(ops.lock().await)
            } else {
                None
            };
            let before = if mutating {
                Some(self.visible_tools())
            } else {
                None
            };
            let result = self.dispatch(&name, args).await;
            drop(_guard);
            // Notify after the lock is released: delivery awaits the client's outbound queue, and
            // holding the session lock while a client stops reading would serialise it behind
            // nobody's work. `SurfaceMode::Native` shows the same 8 tools
            // in every state — exactly what the stock binary does, which advertises no
            // listChanged capability at all and whose tools/list is identical before and
            // after connect_session (measured) — so it must not generate notifications.
            if let Some(before) = before {
                if before != self.visible_tools() {
                    self.state.notify_tools_changed().await;
                }
            }
            Ok(result)
        }
    }
}

#[cfg(test)]
mod tests;

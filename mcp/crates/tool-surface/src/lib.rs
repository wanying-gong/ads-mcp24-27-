//! The MCP tool surface.
//!
//! Design borrowed from Keysight's `pydelegator_mcp::server::tool_sessions`,
//! which splits the surface into a `discovery_router` and a `connected_router`
//! and picks between them in `active_tool_router`, then notifies
//! `notifications/tools/list_changed` after `connect_session` so the client
//! re-reads the list. We keep that split ([`SurfaceMode::Split`]) but default to
//! [`SurfaceMode::Native`] — exposing all eight tools always — so that our
//! `tools/list` is byte-comparable with the stock `ads-mcp` (M1 acceptance,
//! `tests/golden/tools_list.json`).
//!
//! Descriptions here are our own wording; the golden test compares names,
//! argument names, JSON types and `required`, not prose.

use std::borrow::Cow;

use rmcp::model::{Tool, ToolAnnotations};
use serde_json::{json, Map, Value};

/// Where the session machinery currently is; decides which tools are offered in
/// [`SurfaceMode::Split`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SessionState {
    #[default]
    Idle,
    AttachedToGui,
    LocalSession,
}

impl SessionState {
    pub fn is_attached(self) -> bool {
        matches!(self, Self::AttachedToGui | Self::LocalSession)
    }
}

/// Which surface to publish.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SurfaceMode {
    /// Always expose all eight tools (stock `ads-mcp` behaviour).
    #[default]
    Native,
    /// Keysight-style: expose discovery tools until something is connected.
    Split,
}

/// Every tool we know about, in `tools/list` order.
/// The two tools that only work when a docs corpus is available.
///
/// They are the only tools worth switching off (`--no-docs`): the rest talk to a session
/// and cost nothing, while these need a built corpus and are pure read-only side queries.
pub const DOCS_TOOL_NAMES: [&str; 2] = ["search_docs", "get_docs"];

/// Drop the docs tools from a published surface.
pub fn without_docs(tools: Vec<Tool>) -> Vec<Tool> {
    tools
        .into_iter()
        .filter(|t| !DOCS_TOOL_NAMES.contains(&t.name.as_ref()))
        .collect()
}

pub const ALL_TOOL_NAMES: [&str; 8] = [
    "list_sessions",
    "connect_session",
    "disconnect_session",
    "start_local_session",
    "execute_python",
    "workspace_summary",
    "search_docs",
    "get_docs",
];

/// Build the published tool list for a given mode/state.
pub fn tools_for(mode: SurfaceMode, state: SessionState) -> Vec<Tool> {
    let mut names: Vec<&str> = match mode {
        SurfaceMode::Native => ALL_TOOL_NAMES.to_vec(),
        SurfaceMode::Split if state.is_attached() => vec![
            "execute_python",
            "workspace_summary",
            "disconnect_session",
            "search_docs",
            "get_docs",
        ],
        SurfaceMode::Split => vec![
            "list_sessions",
            "connect_session",
            "start_local_session",
            "search_docs",
            "get_docs",
        ],
    };
    // Alphabetical, because that is what the stock binary publishes (measured:
    // `tools/list` from ads-mcp 0.7.0 comes back sorted by name — `work/stock_surface.json`).
    // Tool order is host-visible: it is the order a model reads the toolbox in.
    names.sort();
    names.into_iter().map(tool_by_name).collect()
}

/// Remove tool annotations.
///
/// The stock binary publishes exactly `{description, inputSchema, name}` per tool
/// (measured), so that is our default too; annotations are an opt-in enhancement
/// (`--tool-annotations`) rather than something we silently add to the surface.
pub fn without_annotations(tools: Vec<Tool>) -> Vec<Tool> {
    tools
        .into_iter()
        .map(|mut t| {
            t.annotations = None;
            t
        })
        .collect()
}

/// Look up one tool definition.
pub fn tool_by_name(name: &'static str) -> Tool {
    match name {
        "list_sessions" => simple(
            name,
            "List running ADS sessions this server can connect to.

Each record comes from the per-user ADS session registry
(``~/hpeesof/de/sessions/<host>-<pid>.json``) published by an ADS GUI that has
the MCP bridge loaded. Records whose process has died are skipped. Use the
returned ``pid`` as ``connect_session(session_id=...)``.",
            "ListSessionsResponse",
            json!({}),
            &[],
            read_only(),
        ),
        "connect_session" => simple(
            name,
            "Connect to a specific ADS session by its ID (from list_sessions).

All later ``execute_python`` calls run inside that ADS process, on its Qt main
thread, with full access to ``keysight.ads.de``. Only one session is attached at
a time; connecting to a new one disconnects the previous. The connection lives
in a Python worker child process, so ``connect_session`` and ``execute_python``
must be issued to the same server instance.",
            "ConnectSessionRequest",
            json!({
                "session_id": {
                    "type": "integer",
                    // Stock derives these from `session_id: u32` (schemars), and the
                    // binary really does reject a negative id as `Invalid params`.
                    // Saying it in the schema is what lets a client check it before sending.
                    "format": "uint32",
                    "minimum": 0,
                    "description": "Numeric process identifier of the target ADS session. Select it from list_sessions before connecting."
                }
            }),
            &["session_id"],
            default_annotations(),
        ),
        "disconnect_session" => simple(
            name,
            "Disconnect from the current ADS session. After this, ``execute_python``
is unavailable until you ``connect_session`` or ``start_local_session`` again.",
            "DisconnectSessionRequest",
            json!({}),
            &[],
            default_annotations(),
        ),
        "start_local_session" => simple(
            name,
            "Start a local (headless) ADS session: import the ADS Python packages in
the worker and check out a licence (~5-10 s). Use it to script against workspace
files directly, or to work without a running GUI. Not needed when a GUI session
is already connected.",
            "StartLocalSessionRequest",
            json!({}),
            &[],
            default_annotations(),
        ),
        "execute_python" => simple(
            name,
            "Execute Python in the persistent REPL namespace of the attached ADS
process. Requires an active session — use ``connect_session`` first.

State (imports, variables) persists across calls. ``stdout``/``stderr`` are
captured separately from the raised error. Anything touching ``keysight.ads.de``
is marshalled onto the Qt main thread, so a call that blocks blocks the GUI:
never loop forever here.

There is no way to interrupt a running call: a host's ``notifications/cancelled``
is recorded and the call still runs to completion, because the code executes in
the user's own ADS interpreter (the stock server behaves the same way).",
            "ExecutePythonRequest",
            json!({
                "code": {
                    "type": "string",
                    "description": "Source for the active session's persistent Python interpreter. Remote mode executes in the connected ADS GUI; local mode executes in the selected ADS Python worker. Imports and variables survive later calls."
                }
            }),
            &["code"],
            default_annotations(),
        ),
        "workspace_summary" => simple(
            name,
            "Return a structured JSON summary of the active ADS workspace: libraries,
cells, views and open designs.

Use this as a first step to orient yourself before writing ``execute_python``
code. Writable (local) libraries are enumerated in full; read-only libraries are
listed by name only.",
            "WorkspaceSummaryRequest",
            json!({}),
            &[],
            read_only(),
        ),
        "search_docs" => simple(
            name,
            "Search the ADS Python API documentation bundled with the selected ADS
version and return ranked candidates with their ``path`` values.

Search the docs before writing ``execute_python`` code, so snippets are grounded
in the real API of *this* version rather than your memory. Pass the ``path`` of a
hit to ``get_docs`` for the full page.",
            "SearchRequest",
            json!({
                "query": {
                    "type": "string",
                    "description": "Python API topic, symbol, method, class, or workflow to search for"
                }
            }),
            &["query"],
            read_only(),
        ),
        "get_docs" => simple(
            name,
            "Read one ADS Python API documentation page, as written by ``search_docs``
paths (``\"\"`` returns the top-level category index).",
            "DocsRequest",
            json!({
                "path": {
                    "type": "string",
                    "description": "Page identifier returned by search_docs or another document. An empty string opens the documentation index; use its links to browse the selected ADS version."
                }
            }),
            &["path"],
            read_only(),
        ),
        other => unreachable!("tool_by_name({other}) is not in ALL_TOOL_NAMES"),
    }
}

// ---------------------------------------------------------------------------
// schema helpers
// ---------------------------------------------------------------------------

fn annotations(read_only: bool, idempotent: bool, destructive: bool) -> Option<ToolAnnotations> {
    let mut a = ToolAnnotations::default();
    a.read_only_hint = Some(read_only);
    a.idempotent_hint = Some(idempotent);
    a.destructive_hint = Some(destructive);
    Some(a)
}

fn read_only() -> Option<ToolAnnotations> {
    annotations(true, true, false)
}

fn default_annotations() -> Option<ToolAnnotations> {
    annotations(false, false, false)
}

/// Build one tool with a JSON Schema shaped like the stock front-end's
/// (``$schema`` + ``title`` + ``properties`` + ``required``), because clients
/// diff on that shape.
/// Validate a `tools/call` payload against the tool's own input schema.
///
/// Request-level mistakes (unknown tool, missing required parameter, a string where an
/// integer belongs) are **protocol** errors in MCP, and the stock binary agrees: it
/// answers `Invalid params` (-32602) for all of them (measured — `tools/verify_protocol_matrix.py`).
/// Keeping them as `isError` tool results would hide "you called this wrong" inside the
/// same channel as "the tool ran and refused", which is information both clients and
/// models lose.
///
/// The message still has to *teach*, though — a bare "invalid params" wastes the
/// round-trip — so every rejection names the offending parameter and the fix.
///
/// Only the constructs our schemas use are enforced (`type`, `required`, `minimum`,
/// `maximum`, unsigned `format`); unknown properties are accepted so a newer client can
/// pass extra fields without breaking.
pub fn validate_args(
    tool_name: &str,
    schema: &Map<String, Value>,
    args: &Option<Map<String, Value>>,
) -> Result<(), String> {
    let empty = Map::new();
    let props = schema
        .get("properties")
        .and_then(Value::as_object)
        .unwrap_or(&empty);
    let given = args.as_ref().cloned().unwrap_or_default();

    if let Some(required) = schema.get("required").and_then(Value::as_array) {
        for key in required {
            let Some(key) = key.as_str() else { continue };
            if !given.contains_key(key) {
                let shape = props
                    .get(key)
                    .and_then(|p| p.get("type"))
                    .map(|t| t.to_string())
                    .unwrap_or_else(|| "json".to_string());
                return Err(format!(
                    "{tool_name}: missing required parameter {key:?} (type {shape}); \
                     put it in the arguments object and retry"
                ));
            }
        }
    }

    for (key, value) in &given {
        let Some(spec) = props.get(key) else { continue }; // forward-compatible: ignore extras
        if let Some(expected) = spec.get("type").and_then(Value::as_str) {
            if !type_matches(expected, value) {
                return Err(format!(
                    "{tool_name}: parameter {key:?} must be {expected}, got {} \
                     ({}); fix the argument and retry",
                    json_type(value),
                    preview(value)
                ));
            }
        }
        // Range constraints come from the schema, which mirrors what upstream's Rust types
        // actually are (`session_id: u32` → format uint32 + minimum 0). A negative id is
        // therefore a malformed request, not a session that happens to be absent — treating
        // it as "no such session" would send the model hunting for a session that can never
        // exist.
        if let Some(min) = spec.get("minimum").and_then(Value::as_i64) {
            if value.as_i64().is_some_and(|n| n < min) {
                return Err(format!(
                    "{tool_name}: parameter {key:?} must be >= {min}, got {}; it is not a \
                     valid identifier, so do not retry it expecting a different result",
                    value
                ));
            }
        }
        if let Some(max) = spec.get("maximum").and_then(Value::as_i64) {
            if value.as_i64().is_some_and(|n| n > max) {
                return Err(format!(
                    "{tool_name}: parameter {key:?} must be <= {max}, got {}",
                    value
                ));
            }
        }
        if let Some(fmt) = spec.get("format").and_then(Value::as_str) {
            if fmt.starts_with("uint") && value.as_i64().is_some_and(|n| n < 0) {
                return Err(format!(
                    "{tool_name}: parameter {key:?} is a {fmt} and cannot be negative (got {})",
                    value
                ));
            }
        }
    }
    Ok(())
}

fn type_matches(expected: &str, value: &Value) -> bool {
    match expected {
        "string" => value.is_string(),
        "integer" => value.is_i64() || value.is_u64(),
        "number" => value.is_number(),
        "boolean" => value.is_boolean(),
        "object" => value.is_object(),
        "array" => value.is_array(),
        "null" => value.is_null(),
        _ => true, // an type we do not model is not a reason to reject a call
    }
}

fn json_type(value: &Value) -> &'static str {
    match value {
        Value::Null => "null",
        Value::Bool(_) => "boolean",
        Value::Number(_) => "number",
        Value::String(_) => "string",
        Value::Array(_) => "array",
        Value::Object(_) => "object",
    }
}

/// Short, safe rendering of a caller-supplied value for an error message.
///
/// Deliberately char-based, not byte-based. `&text[..40]` panicked when the 40th byte fell
/// inside a multi-byte character, and `preview` runs on `tools/call` arguments: any client could
/// panic the request by sending a long emoji string where a typed parameter was expected
/// (`connect_session {"session_id": "a😀😀…"}`). The panic escaped into the request task, so the
/// call never received any response at all and the host hung until its own timeout (measured).
fn preview(value: &Value) -> String {
    let text = value.to_string();
    let mut chars = text.chars();
    let head: String = chars.by_ref().take(40).collect();
    if chars.next().is_some() {
        format!("{head}…")
    } else {
        head
    }
}

fn simple(
    name: &'static str,
    description: &'static str,
    title: &str,
    properties: Value,
    required: &[&str],
    annotations: Option<ToolAnnotations>,
) -> Tool {
    let props = match properties {
        Value::Object(m) => m,
        _ => serde_json::Map::new(),
    };
    let mut schema = serde_json::Map::new();
    // `$schema` and `title` appear only on schemas schemars generated from an argument
    // struct; the four argument-less tools publish a bare `{"properties":{},"type":"object"}`
    // (measured against ads-mcp 0.7.0, tests/golden/tools_list.json). Publishing them there
    // is a shape difference a client can see, and the draft we claimed was not even the one
    // stock claims — which is what a validator selects on.
    if !props.is_empty() {
        schema.insert(
            "$schema".into(),
            json!("https://json-schema.org/draft/2020-12/schema"),
        );
        schema.insert("title".into(), json!(title));
    }
    schema.insert("type".into(), json!("object"));
    schema.insert("properties".into(), Value::Object(props));
    if !required.is_empty() {
        schema.insert("required".into(), json!(required));
    }
    // `Tool` is `#[non_exhaustive]`, so build it up field by field.
    let mut tool = Tool::default();
    tool.name = Cow::Borrowed(name);
    tool.description = Some(Cow::Borrowed(description));
    tool.input_schema = std::sync::Arc::new(schema);
    tool.annotations = annotations;
    tool
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(items: &[(&str, Value)]) -> Map<String, Value> {
        items
            .iter()
            .map(|(k, v)| (k.to_string(), v.clone()))
            .collect()
    }

    #[test]
    fn without_docs_drops_exactly_the_two_docs_tools() {
        for (surface, state) in [
            (SurfaceMode::Native, SessionState::Idle),
            (SurfaceMode::Native, SessionState::AttachedToGui),
            (SurfaceMode::Split, SessionState::Idle),
            (SurfaceMode::Split, SessionState::AttachedToGui),
        ] {
            let all = tools_for(surface, state);
            let lean = without_docs(all.clone());
            let dropped: Vec<&str> = all
                .iter()
                .map(|t| t.name.as_ref())
                .filter(|n| !lean.iter().any(|t| t.name == *n))
                .collect();
            assert_eq!(
                dropped.len(),
                DOCS_TOOL_NAMES.len(),
                "{surface:?}/{state:?}: only the docs tools may disappear, got {dropped:?}"
            );
            for name in DOCS_TOOL_NAMES {
                assert!(
                    all.iter().any(|t| t.name == name),
                    "{surface:?}/{state:?} should publish {name} in the first place"
                );
            }
            assert!(
                lean.iter()
                    .all(|t| !DOCS_TOOL_NAMES.contains(&t.name.as_ref())),
                "a docs tool survived the filter in {surface:?}/{state:?}"
            );
        }
    }

    #[test]
    fn published_order_is_alphabetical_like_stock() {
        // Hosts render tools in list order, and a model reads them in that order; stock
        // sorts alphabetically, so we must not invent our own "logical" ordering.
        for mode in [SurfaceMode::Native, SurfaceMode::Split] {
            for state in [
                SessionState::Idle,
                SessionState::AttachedToGui,
                SessionState::LocalSession,
            ] {
                let names: Vec<String> = tools_for(mode, state)
                    .into_iter()
                    .map(|t| t.name.to_string())
                    .collect();
                let mut sorted = names.clone();
                sorted.sort();
                assert_eq!(names, sorted, "{mode:?}/{state:?} must be alphabetical");
            }
        }
        // The specific stock order, taken from the binary itself.
        let native: Vec<String> = tools_for(SurfaceMode::Native, SessionState::Idle)
            .into_iter()
            .map(|t| t.name.to_string())
            .collect();
        assert_eq!(
            native,
            vec![
                "connect_session",
                "disconnect_session",
                "execute_python",
                "get_docs",
                "list_sessions",
                "search_docs",
                "start_local_session",
                "workspace_summary",
            ]
        );
    }

    #[test]
    fn annotations_are_present_until_stripped_because_stock_has_none() {
        let with = tools_for(SurfaceMode::Native, SessionState::Idle);
        assert!(
            with.iter().any(|t| t.annotations.is_some()),
            "we do build annotations, so the opt-in has something to offer"
        );
        let without = without_annotations(with);
        assert!(
            without.iter().all(|t| t.annotations.is_none()),
            "--no annotations must mean none at all, matching the stock tool objects"
        );
        assert_eq!(without.len(), 8);
    }

    #[test]
    fn native_surface_has_all_eight() {
        let t = tools_for(SurfaceMode::Native, SessionState::Idle);
        assert_eq!(t.len(), 8);
        let mut got: Vec<&str> = t.iter().map(|x| x.name.as_ref()).collect();
        got.sort();
        let mut want = ALL_TOOL_NAMES.to_vec();
        want.sort();
        assert_eq!(got, want);
    }

    #[test]
    fn split_surface_hides_execution_until_attached() {
        let idle = tools_for(SurfaceMode::Split, SessionState::Idle);
        assert!(!idle.iter().any(|t| t.name == "execute_python"));
        assert!(idle.iter().any(|t| t.name == "list_sessions"));
        let on = tools_for(SurfaceMode::Split, SessionState::AttachedToGui);
        assert!(on.iter().any(|t| t.name == "execute_python"));
        assert!(!on.iter().any(|t| t.name == "list_sessions"));
    }

    #[test]
    fn validate_args_accepts_a_well_formed_call() {
        let tool = tool_by_name("connect_session");
        assert_eq!(
            validate_args(
                "connect_session",
                &tool.input_schema,
                &Some(map(&[("session_id", json!(7))]))
            ),
            Ok(())
        );
    }

    #[test]
    fn validate_args_rejects_missing_required_with_a_fixable_message() {
        let tool = tool_by_name("connect_session");
        let err = validate_args("connect_session", &tool.input_schema, &None).unwrap_err();
        assert!(err.contains("session_id"), "must name the parameter: {err}");
        assert!(
            err.contains("missing required"),
            "must say what is wrong: {err}"
        );
        // A bare "invalid params" would waste the round-trip the client just spent.
        assert!(
            err.len() > 40,
            "message should teach, not just refuse: {err}"
        );
    }

    #[test]
    fn validate_args_rejects_a_string_where_an_integer_belongs() {
        let tool = tool_by_name("connect_session");
        let err = validate_args(
            "connect_session",
            &tool.input_schema,
            &Some(map(&[("session_id", json!("abc"))])),
        )
        .unwrap_err();
        assert!(
            err.contains("integer") && err.contains("string"),
            "must name both types: {err}"
        );
    }

    #[test]
    fn a_negative_session_id_is_a_bad_request_not_a_missing_session() {
        // Upstream types session ids as u32; a negative id must never reach the registry
        // lookup, where it would look like "that session does not exist".
        let tool = tool_by_name("connect_session");
        let err = validate_args(
            "connect_session",
            &tool.input_schema,
            &Some(map(&[("session_id", json!(-1))])),
        )
        .unwrap_err();
        // Must read as "that is not a valid id", not "no such session" — the latter would
        // send the model hunting for a session that can never exist.
        assert!(
            err.contains("0") || err.contains("negative"),
            "must state the bound: {err}"
        );
        assert!(
            !err.contains("missing"),
            "must not look like a missing argument: {err}"
        );
    }

    #[test]
    fn validate_args_ignores_unknown_properties_for_forward_compatibility() {
        // A newer client sending a field we do not model must not be punished for it.
        let tool = tool_by_name("list_sessions");
        assert_eq!(
            validate_args(
                "list_sessions",
                &tool.input_schema,
                &Some(map(&[("some_future_field", json!(1))]))
            ),
            Ok(())
        );
    }

    #[test]
    fn argument_less_tools_have_the_bare_stock_schema() {
        // ads-mcp 0.7.0 publishes `{"properties":{},"type":"object"}` for these — no
        // `$schema`, no `title`. Adding fields they do not have is a visible difference.
        for name in [
            "list_sessions",
            "disconnect_session",
            "start_local_session",
            "workspace_summary",
        ] {
            let schema = &tool_by_name(name).input_schema;
            let keys: Vec<&String> = schema.keys().collect();
            assert_eq!(
                keys,
                vec!["properties", "type"],
                "{name}: only properties+type, as stock publishes"
            );
            assert!(
                schema["properties"].as_object().unwrap().is_empty(),
                "{name}"
            );
        }
    }

    #[test]
    fn argument_schemas_claim_the_draft_stock_claims() {
        // A client picks its validator from `$schema`; claiming draft-07 while stock claims
        // 2020-12 means we are not describing the same document.
        for name in [
            "connect_session",
            "execute_python",
            "search_docs",
            "get_docs",
        ] {
            let schema = &tool_by_name(name).input_schema;
            assert_eq!(
                schema["$schema"],
                json!("https://json-schema.org/draft/2020-12/schema"),
                "{name}"
            );
            assert!(
                schema["title"].is_string(),
                "{name} needs its request-struct title"
            );
        }
    }

    #[test]
    fn session_id_declares_the_unsigned_constraint_that_makes_negative_a_bad_request() {
        let schema = &tool_by_name("connect_session").input_schema;
        let prop = &schema["properties"]["session_id"];
        assert_eq!(prop["format"], json!("uint32"));
        assert_eq!(prop["minimum"], json!(0));
        // and the validator actually enforces it
        let err = validate_args(
            "connect_session",
            schema,
            &Some(map(&[("session_id", json!(-5))])),
        )
        .unwrap_err();
        assert!(
            err.contains("0") || err.contains("negative"),
            "must explain the bound: {err}"
        );
    }

    #[test]
    fn required_and_types_match_the_stock_shape() {
        let by = |n: &str| {
            tools_for(SurfaceMode::Native, SessionState::Idle)
                .into_iter()
                .find(|t| t.name == n)
                .unwrap()
        };
        let conn = tool_by_name("connect_session");
        assert_eq!(conn.input_schema["type"], "object");
        assert_eq!(
            conn.input_schema["properties"]["session_id"]["type"],
            "integer"
        );
        assert_eq!(conn.input_schema["required"][0], "session_id");
        assert_eq!(
            by("execute_python").input_schema["properties"]["code"]["type"],
            "string"
        );
        for n in [
            "list_sessions",
            "disconnect_session",
            "start_local_session",
            "workspace_summary",
        ] {
            let t = by(n);
            assert_eq!(
                t.input_schema["properties"].as_object().unwrap().len(),
                0,
                "{n} takes no args"
            );
        }
    }

    #[test]
    fn every_tool_has_a_description() {
        for t in tools_for(SurfaceMode::Native, SessionState::Idle) {
            let d = t.description.clone().unwrap_or_default();
            assert!(d.len() > 60, "{} has a stub description", t.name);
        }
    }

    /// Regression: `preview` sliced the offending value at byte 40 and panicked when that byte
    /// landed inside a multi-byte character. It is called from `validate_args`, i.e. on data that
    /// arrives straight from `tools/call`, so this was reachable by any client — and because the
    /// panic unwound the request task, the call never got a response (the host just hung).
    #[test]
    fn a_multi_byte_argument_cannot_panic_the_validator() {
        let schema = tools_for(SurfaceMode::Native, SessionState::Idle)
            .into_iter()
            .find(|t| t.name == "connect_session")
            .expect("connect_session is published")
            .input_schema;
        let evil = format!("a{}", "😀".repeat(12)); // byte 40 lands inside an emoji
        let mut args = Map::new();
        args.insert("session_id".into(), json!(evil));
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            validate_args("connect_session", &schema, &Some(args))
        }));
        let outcome = outcome.expect("validating an untrusted argument must never panic");
        let problem = outcome.expect_err("a string is not a valid integer session id");
        assert!(
            problem.contains("😀"),
            "the message should still quote the value: {problem}"
        );
    }

    #[test]
    fn preview_cuts_on_characters_and_says_so() {
        let long = format!("{}tail", "é".repeat(60));
        let p = preview(&json!(long));
        assert!(p.ends_with('…'), "truncated previews are marked: {p}");
        assert_eq!(p.chars().count(), 41, "40 characters plus the marker");
        assert_eq!(preview(&json!("short")), "\"short\"");
    }
}

//! M1 acceptance: our `tools/list` must agree with the stock `ads-mcp` 0.7.0 on
//! tool names, argument names, JSON types and `required`.
//!
//! The golden file was captured from the real Keysight binary, resolved from the installed
//! ADS installation:
//! ```text
//! python3 tools/capture_tools_list.py \
//!     > tests/golden/tools_list.json
//! ```
//! Descriptions are deliberately our own wording, so prose is *not* compared —
//! only shape. The protocol-level round trip (a real client asking a real
//! process) is covered by `tools/probe_mcp.py --binary mcp/target/debug/ads-mcp-classic`.

use std::collections::BTreeMap;

use ads_mcp_classic::{env::Env, server::ServerState};
use serde_json::Value;
use tool_surface::SurfaceMode;

fn golden() -> Vec<Value> {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../tests/golden/tools_list.json"
    );
    let raw = std::fs::read_to_string(path)
        .expect("golden tools/list is missing; regenerate it with tools/capture_tools_list.py");
    let v: Value = serde_json::from_str(&raw).expect("golden file must be valid JSON");
    v["tools"]
        .as_array()
        .expect("golden file must have a tools array")
        .clone()
}

/// What a client actually receives: the publishing path through `ServerState`, not the raw
/// `tools_for` output. Comparing the raw output is how "we publish annotations, stock does
/// not" survived unnoticed — the strip happens where the server publishes.
fn ours() -> Vec<Value> {
    ours_for_build("650.shp")
}

fn ours_for_build(build: &str) -> Vec<Value> {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let home = std::env::temp_dir().join(format!(
        "ads-mcp-golden-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    let config = home.join("config");
    std::fs::create_dir_all(&config).unwrap();
    std::fs::write(config.join("de_ver.cfg"), format!("VERSION={build}\n")).unwrap();
    let mut env = Env::with_home(&home);
    env.ads_root = Some(home.clone());
    let state = ServerState::new(env, SurfaceMode::Native, std::time::Duration::from_secs(5));
    let result = serde_json::to_value(state.published_tools())
        .unwrap()
        .as_array()
        .unwrap()
        .clone();
    std::fs::remove_dir_all(&home).unwrap();
    result
}

#[test]
fn update_01_uses_the_observed_untitled_schemas() {
    let mut expected = golden();
    for tool in &mut expected {
        tool["inputSchema"].as_object_mut().unwrap().remove("title");
    }
    let actual = ours_for_build("651.update0.1");
    for (actual, expected) in actual.iter().zip(&expected) {
        assert_eq!(actual["name"], expected["name"]);
        assert_eq!(
            without_descriptions(&actual["inputSchema"]),
            expected["inputSchema"]
        );
    }
    assert_eq!(actual.len(), expected.len());
}

/// Drop every `description` value, recursively.
///
/// Structure must match the observed reference; wording is maintained separately;
/// the runtime text is authored separately. Splitting the comparison this
/// way is what lets us improve a sentence without letting `$schema`/`format`/`minimum` drift.
fn without_descriptions(value: &Value) -> Value {
    match value {
        Value::Object(map) => Value::Object(
            map.iter()
                .filter(|(k, _)| k.as_str() != "description")
                .map(|(k, v)| (k.clone(), without_descriptions(v)))
                .collect(),
        ),
        Value::Array(items) => Value::Array(items.iter().map(without_descriptions).collect()),
        other => other.clone(),
    }
}

/// `name -> (schema type, sorted property names, required, property types)`
type ToolShape = (String, Vec<String>, Vec<String>, BTreeMap<String, String>);

fn shape(tools: &[Value]) -> BTreeMap<String, ToolShape> {
    let mut out = BTreeMap::new();
    for t in tools {
        let name = t["name"].as_str().unwrap().to_string();
        let schema = &t["inputSchema"];
        let ty = schema["type"].as_str().unwrap_or_default().to_string();
        let mut props: Vec<String> = schema["properties"]
            .as_object()
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default();
        props.sort();
        let required: Vec<String> = schema["required"]
            .as_array()
            .map(|a| a.iter().map(|v| v.as_str().unwrap().to_string()).collect())
            .unwrap_or_default();
        let types: BTreeMap<String, String> = schema["properties"]
            .as_object()
            .map(|m| {
                m.iter()
                    .map(|(k, v)| {
                        (
                            k.clone(),
                            v["type"].as_str().unwrap_or_default().to_string(),
                        )
                    })
                    .collect()
            })
            .unwrap_or_default();
        out.insert(name, (ty, props, required, types));
    }
    out
}

#[test]
fn tool_names_match_the_stock_binary_exactly() {
    let g = golden();
    let mut want: Vec<&str> = g.iter().map(|t| t["name"].as_str().unwrap()).collect();
    want.sort();
    let mut got: Vec<String> = ours()
        .iter()
        .map(|t| t["name"].as_str().unwrap().to_string())
        .collect();
    got.sort();
    let got_ref: Vec<&str> = got.iter().map(|s| s.as_str()).collect();
    assert_eq!(got_ref, want, "tool names must match ads-mcp 0.7.0");
}

#[test]
fn argument_shapes_match_the_stock_binary() {
    let g = shape(&golden());
    let o = shape(&ours());
    assert_eq!(o.keys().collect::<Vec<_>>(), g.keys().collect::<Vec<_>>());
    for name in g.keys() {
        assert_eq!(o[name].0, g[name].0, "{name}: schema type");
        assert_eq!(o[name].1, g[name].1, "{name}: argument names");
        assert_eq!(o[name].2, g[name].2, "{name}: required arguments");
        assert_eq!(o[name].3, g[name].3, "{name}: argument types");
    }
}

#[test]
fn input_schemas_are_identical_to_the_stock_binary() {
    // The field-by-field comparison above reads better on failure, but it let two real
    // differences through for weeks: `$schema` claimed draft-07 while stock claims
    // 2020-12 (and a client chooses its validator from that), and `session_id` omitted the
    // `format: uint32` / `minimum: 0` that stock derives from its `u32` — which is exactly
    // why a negative id is a malformed request rather than a missing session.
    // So compare the whole object, not just the fields we happened to think of.
    let by_name = |tools: Vec<Value>| -> BTreeMap<String, Value> {
        tools
            .into_iter()
            .map(|t| {
                (
                    t["name"].as_str().expect("tool name").to_string(),
                    t["inputSchema"].clone(),
                )
            })
            .collect()
    };
    let g = by_name(golden());
    let o = by_name(ours());
    assert_eq!(o.keys().collect::<Vec<_>>(), g.keys().collect::<Vec<_>>());
    for name in g.keys() {
        assert_eq!(
            without_descriptions(&o[name]),
            without_descriptions(&g[name]),
            "{name}: inputSchema structure must be identical to what ads-mcp 0.7.0 publishes \
             (wording may differ only where declared)"
        );
    }
}

#[test]
fn every_argument_has_its_own_help_text() {
    for tool in ours() {
        for (name, argument) in tool["inputSchema"]["properties"].as_object().unwrap() {
            assert!(
                !argument["description"]
                    .as_str()
                    .unwrap_or_default()
                    .trim()
                    .is_empty(),
                "{}.{name} needs help text",
                tool["name"]
            );
        }
    }
}

#[test]
fn published_tools_carry_no_fields_stock_does_not() {
    // Stock's tool objects are exactly {description, inputSchema, name}; anything extra
    // (annotations, icons, outputSchema) is ours and must be opt-in, not the default.
    for t in ours() {
        let mut keys: Vec<&str> = t
            .as_object()
            .expect("tool object")
            .keys()
            .map(String::as_str)
            .collect();
        keys.sort();
        assert_eq!(
            keys,
            vec!["description", "inputSchema", "name"],
            "{} publishes fields the stock binary does not",
            t["name"]
        );
    }
}

#[test]
fn every_tool_documents_itself() {
    for t in ours() {
        assert!(
            !t["description"].as_str().unwrap_or_default().is_empty(),
            "{} has no description",
            t["name"]
        );
        assert!(
            t["inputSchema"]["properties"].is_object(),
            "{} needs a properties object",
            t["name"]
        );
        assert_eq!(t["inputSchema"]["type"], "object", "{}", t["name"]);
    }
}

/// The structural reference must not accumulate upstream explanatory text.
#[test]
fn golden_keeps_structure_without_upstream_prose() {
    for tool in golden() {
        assert_eq!(tool, without_descriptions(&tool));
    }
}

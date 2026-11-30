//! Native parameter decoding. Serde supplies the same type/range errors as the
//! installed reference, without hand-written imitations of its error strings.

use serde::Deserialize;
use serde_json::{Map, Value};

// The fields are read by Deserialize; no tool execution belongs in this module.
#[allow(dead_code)]
#[derive(Deserialize)]
struct Connection {
    session_id: u32,
}
#[allow(dead_code)]
#[derive(Deserialize)]
struct Execution {
    code: String,
}
#[allow(dead_code)]
#[derive(Deserialize)]
struct Search {
    query: String,
}
#[allow(dead_code)]
#[derive(Deserialize)]
struct Document {
    path: String,
}

pub(crate) fn validate(tool: &str, arguments: &Option<Map<String, Value>>) -> Result<(), String> {
    let value = Value::Object(arguments.clone().unwrap_or_default());
    let result = match tool {
        "connect_session" => serde_json::from_value::<Connection>(value).map(|_| ()),
        "execute_python" => serde_json::from_value::<Execution>(value).map(|_| ()),
        "search_docs" => serde_json::from_value::<Search>(value).map(|_| ()),
        "get_docs" => serde_json::from_value::<Document>(value).map(|_| ()),
        _ => Ok(()),
    };
    result.map_err(|error| format!("failed to deserialize parameters: {error}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn error_messages_match_installed_reference_observations() {
        for (tool, value, expected) in [
            ("connect_session", json!({}), "missing field `session_id`"),
            (
                "connect_session",
                json!({"session_id": "abc"}),
                "invalid type: string \"abc\", expected u32",
            ),
            (
                "connect_session",
                json!({"session_id": -1}),
                "invalid value: integer `-1`, expected u32",
            ),
            (
                "connect_session",
                json!({"session_id": 4294967296_u64}),
                "invalid value: integer `4294967296`, expected u32",
            ),
            (
                "execute_python",
                json!({"code": 3}),
                "invalid type: integer `3`, expected a string",
            ),
            (
                "get_docs",
                json!({"path": null}),
                "invalid type: null, expected a string",
            ),
            (
                "get_docs",
                json!({"path": ["x"]}),
                "invalid type: sequence, expected a string",
            ),
        ] {
            assert_eq!(
                validate(tool, &value.as_object().cloned()).unwrap_err(),
                format!("failed to deserialize parameters: {expected}")
            );
        }
        assert!(validate(
            "connect_session",
            &json!({"session_id": 1, "future": true})
                .as_object()
                .cloned()
        )
        .is_ok());
    }
}

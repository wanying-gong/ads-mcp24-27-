//! Docs search/get contracts against every selected local corpus.
//!
//! The fixture stores structural expectations and API identifiers, not native
//! captures. These tests pin fields, version identity, paths and ranking.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use ads_mcp_classic::{AdsMcpServer, Env, ServerState};
use tool_surface::SurfaceMode;

fn golden_cases() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../tests/golden/tool_texts.json"
    );
    let raw = std::fs::read_to_string(path)
        .expect("golden tool_texts.json is missing; see docs/DEVELOPMENT.md");
    let v: Value = serde_json::from_str(&raw).expect("golden tool_texts.json must be valid JSON");
    v["contract_cases"].clone()
}

fn scratch_home(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "ads-mcp-docs-contract-{tag}-{}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("scratch home");
    dir
}

/// Every installed corpus is a separate contract target. An explicit path is authoritative.
fn corpus_dirs() -> Vec<PathBuf> {
    if let Ok(value) = std::env::var("ADS_MCP_CORPUS") {
        let path = PathBuf::from(value);
        assert!(
            path.join("index.db").is_file(),
            "explicit corpus has no index.db: {}",
            path.display()
        );
        return vec![path];
    }
    let repo = Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(3)
        .unwrap();
    let mut paths: Vec<_> = std::fs::read_dir(repo.join("corpus"))
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .filter(|path| path.join("index.db").is_file())
        .collect();
    paths.sort();
    paths
}

async fn call(corpus: &Path, tool: &str, args: Value) -> (bool, String) {
    let mut state = ServerState::new(
        Env {
            home: scratch_home(tool),
            ads_root: None,
            corpus_dir: Some(corpus.into()),
        },
        SurfaceMode::Native,
        Duration::from_secs(5),
    );
    // Set the corpus explicitly: a test that quietly read the ambient ADS_MCP_CORPUS
    // would pass against whatever corpus happened to be on disk.
    state.env.corpus_dir = Some(corpus.to_path_buf());
    let server = AdsMcpServer::new(state);
    let r = server.dispatch(tool, args.as_object().cloned()).await;
    (
        r.is_error == Some(true),
        r.content
            .iter()
            .filter_map(|c| c.as_text().map(|t| t.text.clone()))
            .collect::<Vec<_>>()
            .join("\n"),
    )
}

fn want_keys(spec: &Value) -> Vec<String> {
    let mut v: Vec<String> = spec["expect_keys"]
        .as_array()
        .unwrap()
        .iter()
        .map(|s| s.as_str().unwrap().to_string())
        .collect();
    v.sort();
    v
}

#[tokio::test]
async fn docs_contract_cases_hold() {
    // This integration binary contains one test; no concurrent tests observe these variables.
    // Neither an MCP client's selected ADS nor native mode may redirect contract fixtures.
    for key in ["HPEESOF_DIR", "ADS_MCP_TARGET_VERSION", "ADS_MCP_NO_DOCS"] {
        std::env::remove_var(key);
    }
    std::env::set_var("ADS_MCP_DOCS_BACKEND", "index");
    let corpora = corpus_dirs();
    if corpora.is_empty() {
        let message =
            "no corpus under <repo>/corpus — run tools/build_docs_corpus.py --ads-root <install>";
        // A skipped contract test is how a docs regression hides, so CI can require one.
        assert!(
            std::env::var_os("ADS_MCP_REQUIRE_CORPUS").is_none(),
            "ADS_MCP_REQUIRE_CORPUS is set but {message}"
        );
        eprintln!("SKIP: {message}");
        return;
    };
    for corpus in corpora {
        eprintln!("contract corpus: {}", corpus.display());
        let cases = golden_cases();
        let cases = cases
            .as_object()
            .expect("golden/tool_texts.json must define contract_cases");
        assert!(!cases.is_empty(), "contract_cases is empty");

        let mut cases_ran = 0;
        for (id, spec) in cases {
            let tool = spec["_tool"]
                .as_str()
                .unwrap_or_else(|| panic!("{id}: contract case needs _tool"));
            let (is_error, text) = call(&corpus, tool, spec["arguments"].clone()).await;
            assert!(!is_error, "{id}: {tool} returned an error: {text}");

            match spec["expect_kind"].as_str() {
                Some("array") => {
                    let hits: Vec<Value> = serde_json::from_str(&text)
                        .unwrap_or_else(|e| panic!("{id}: expected a JSON array: {e}\n{text}"));
                    assert!(
                    !hits.is_empty(),
                    "{id}: no hits at all — a silent empty result is the failure mode this guards"
                );
                    let mut keys: Vec<String> =
                        hits[0].as_object().unwrap().keys().cloned().collect();
                    keys.sort();
                    assert_eq!(
                        keys,
                        want_keys(spec),
                        "{id}: search result field set changed"
                    );
                    let top = hits[0]["name"].as_str().unwrap();
                    assert_eq!(
                        top,
                        if corpus.file_name().unwrap() == "602.update2.2" {
                            "keysight.ads.de.experimental_uu.db.Design.add_instance"
                        } else {
                            spec["expect_first_name"].as_str().unwrap()
                        },
                        "{id}: top hit changed; the member the user named must rank first\n{text}"
                    );
                    if let Some(prefix) = spec["expect_all_paths_prefixed"].as_str() {
                        for hit in &hits {
                            assert!(
                                hit["path"].as_str().unwrap().starts_with(prefix),
                                "{id}: path lost its {prefix:?} prefix: {}",
                                hit["path"]
                            );
                        }
                    }
                    let scores: Vec<i64> =
                        hits.iter().map(|h| h["score"].as_i64().unwrap()).collect();
                    assert!(
                        scores.windows(2).all(|w| w[0] >= w[1]),
                        "{id}: scores not descending: {scores:?}"
                    );
                    assert!(
                        scores[0] > 0,
                        "{id}: BM25 scoring collapsed to zero: {scores:?}"
                    );
                }
                Some("object") => {
                    let value: Value = serde_json::from_str(&text)
                        .unwrap_or_else(|e| panic!("{id}: expected JSON: {e}\n{text}"));
                    let mut keys: Vec<String> =
                        value.as_object().unwrap().keys().cloned().collect();
                    keys.sort();
                    assert_eq!(keys, want_keys(spec), "{id}: index key set changed");
                    let modules = value["modules"].as_array().unwrap().len();
                    assert!(
                    modules >= spec["expect_modules_min_count"].as_u64().unwrap() as usize,
                    "{id}: only {modules} modules advertised — the corpus or module_of() regressed"
                );
                    assert_eq!(value["version"].as_str().unwrap(), corpus.file_name().unwrap().to_str().unwrap(),
                           "{id}: the index must report the corpus it served, unlike stock's hard-coded 0.0.0");
                }
                other => panic!("{id}: unsupported expect_kind {other:?}"),
            }
            cases_ran += 1;
        }
        assert!(
            cases_ran > 0,
            "no contract cases executed — the golden file lost its contract_cases"
        );
        let (error, text) = call(
            &corpus,
            "get_docs",
            serde_json::json!({"path":"docs:no/such/page"}),
        )
        .await;
        assert!(!error);
        assert_eq!(
            text,
            "Page 'no/such/page' not found. Use get_docs(\"\") for the top-level index."
        );
    }
}

//! Read-only, build-specific ADS API documentation index.
//!
//! The corpus is built out of band by `tools/build_docs_corpus.py`: the sphinx HTML
//! that ships with each ADS install becomes one directory per version, holding a
//! sqlite FTS5 index (`index.db`) plus content-addressed page text (`pages/<sha1>.txt`).
//! Per-version directories are what makes goal G2 true — the 2026 front-end can never
//! answer with a 2027-only API, because it is physically looking at a different file.
//!
//! The builder and this reader share the SQLite schema. This crate owns production
//! retrieval and ranking; `tools/query_corpus.py` is a simpler corpus inspection tool,
//! not a second implementation of the production ranking policy.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};
use serde::Serialize;

mod intent;
mod query;

/// FTS5 column weights, `(name, title, module, summary, content)`.
///
/// A name hit has to beat prose that merely mentions the word: `Workspace` must win
/// over a tutorial paragraph about workspaces.
const WEIGHTS: &str = "10.0, 8.0, 3.0, 2.0, 1.0";

/// Name hits beat BM25 by these margins.
const EXACT_NAME_BONUS: f64 = -1000.0;
const QUALIFIED_NAME_BONUS: f64 = -500.0;
const SUBSTRING_NAME_BONUS: f64 = -100.0;

/// Search-side penalties. Our internal `total` is **lower-is-better**, so a penalty is
/// positive. Both below fix defects measured by `tools/verify_search_ranking.py`:
///
/// * Every public class has a twin documented under a private module — `keysight.ads.de.db_uu.
///   _db_x.MomentumMesh` beside `keysight.ads.de.db_uu.MomentumMesh`, `_core.cellviewref.
///   CellviewRef` beside its public alias — and the private twin was winning `mesh` and
///   `cellview`. An underscore-prefixed segment is internal by Python convention, so it loses.
/// * Add-on trees ship deeply nested example scripts (`quantum_addon.src.keysight.ads.
///   quantum_analysis.python.…`, ten segments) that share vocabulary with the API and were
///   outranking it. Depth is a cheap, product-neutral proxy for "this is plumbing".
///
/// Internal rows drop this many tiers (see `search`): enough to clear every public tier, so a
/// private twin (`keysight.ads.de.db_uu._db_x.MomentumMesh`) can never crowd the row it
/// documents out of the top five — while an exact query for the private name still finds it.
const PRIVATE_TIER_BUMP: u8 = 6;
const DEEP_PATH_PENALTY_PER_SEGMENT: f64 = 12.0;
const DEEP_PATH_START: usize = 6;

/// Each distinct query token found in the row's name or title earns this. BM25 alone was
/// losing to rows that matched one loud word: `ann/intro/licensing.html` came top for
/// "harmonic balance" (the licensing text says "balance"), and `workspace_is_open` beat
/// `open_workspace` for "open a workspace". Coverage is the cheap, explainable signal that
/// says "this row is about the thing you asked for".
const COVERAGE_BONUS_PER_TOKEN: f64 = -100.0;

/// A row whose name and title contain **no** query token matched only in its body text, and
/// body text is where vocabulary collisions live. Measured before this: `ann/intro/licensing.html`
/// ranked first for "harmonic balance" (licensing prose says "balance") and dds example pages
/// beat the whole `keysight.ads.de.tech` module for "Technology file".
const ZERO_COVERAGE_PENALTY: f64 = 150.0;

/// The query's tokens appearing **consecutively** in the name. Distinguishes
/// `open_workspace` from `workspace_is_open` for "open a workspace" — both contain both words,
/// but only one is the thing the user named.
const PHRASE_ADJACENCY_BONUS: f64 = -120.0;

/// Weight on `ln(1 + members documented in the row's module)`. The corpus itself says which
/// modules are the product's centre: `keysight.ads.de` carries hundreds of members, an IPC
/// plumbing module a handful. Without this prior, three near-identical
/// `keysight.edatoolbox.ipc.core.platform.*.workspace` rows crowded the DE `Workspace` class
/// out of the top five for the query "workspace".
const MODULE_PRIOR_WEIGHT: f64 = 8.0;

/// Cap on the centrality prior so a single huge module cannot dominate every ordering.
const MAX_MODULE_PRIOR: f64 = 7.0;

/// At most this many hits may share a leaf name (`Platform.workspace`,
/// `AsyncPlatform.workspace`, …). A caller asked for `limit` candidates to choose from; ten
/// hits that are the same member on ten classes answer nothing. Measured: three
/// `*.platform.*.workspace` rows pushed the DE `Workspace` family out of the top five for
/// "workspace".
const MAX_LEAF_REPEATS: usize = 2;

/// The last dotted segment of a name — what [`MAX_LEAF_REPEATS`] counts.
fn leaf_name(name: &str) -> &str {
    name.rsplit('.').next().unwrap_or(name)
}

/// What the three fetch passes collect per row: `(module, category, summary, bm25, title)`,
/// keyed by `(kind, name)`. The best BM25 seen across passes wins.
type Candidate = (String, String, String, f64, String);
type TopicEntry = ((String, String), Candidate);

/// Ordering evidence remains separate from BM25 and from the public ordinal score.
struct Ranked {
    tier: u8,
    state_words: usize,
    topic_weight: f64,
    direct_weight: f64,
    total: f64,
    hit: Hit,
}

/// Words that carry no topical content; a query missing only these is still a full match.
const STOPWORDS: &[&str] = &[
    "a", "an", "the", "to", "of", "for", "in", "on", "at", "by", "be", "as", "is", "are", "do",
    "does", "and", "or", "with", "how", "what", "which", "my", "i", "we", "it", "from", "that",
    "this", "can", "please", "get", "give", "show", "me", "tell", "about", "there", "using", "use",
    "via", "want", "need", "some", "any",
];

/// The query's distinct topical tokens (length ≥ 2, not a stopword).
fn query_tokens(query: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for tok in query::words(query) {
        if (tok.len() < 2 && tok != "s") || STOPWORDS.contains(&tok.as_str()) || out.contains(&tok)
        {
            continue;
        }
        out.push(tok);
    }
    out
}

/// Resolve content evidence separately from a bounded candidate window.
fn matching_rows(
    conn: &Connection,
    expression: &str,
) -> Result<HashSet<(String, String)>, DocsError> {
    let mut stmt = conn.prepare(
        "SELECT d.kind, d.name FROM docs_fts JOIN docs d ON d.id=docs_fts.rowid WHERE docs_fts MATCH ?",
    )?;
    let mut rows = stmt.query([expression])?;
    let mut matches = HashSet::new();
    while let Some(row) = rows.next()? {
        matches.insert((row.get(0)?, row.get(1)?));
    }
    Ok(matches)
}

/// Rows the name channel found but FTS did not enter below every FTS hit; the name bonus is
/// what promotes them, which is the intent — an exact-name query must not miss its row.
const NAME_ONLY_ENTRY: f64 = 1.0;

/// Escape the LIKE wildcards so a query containing `%` or `_` matches literally.
fn like_escape(text: &str) -> String {
    text.replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_")
}

/// Any segment starts with `_` and is not a dunder — internal by Python convention.
fn is_private(name: &str) -> bool {
    name.split('.')
        .any(|s| s.starts_with('_') && !(s.starts_with("__") && s.ends_with("__") && s.len() > 4))
}

/// The plumbing proxy: add-on example scripts nest ten segments deep and share vocabulary with
/// the API they demonstrate.
fn depth_penalty(name: &str) -> f64 {
    let depth = name.split('.').count();
    if depth > DEEP_PATH_START {
        (depth - DEEP_PATH_START) as f64 * DEEP_PATH_PENALTY_PER_SEGMENT
    } else {
        0.0
    }
}

/// How many distinct query tokens the row's name or title covers, and the bonus that earns.
///
/// Two matchings beyond plain substring matter here, and both are ADS reality:
/// * **Initialisms** — `ex_run_hb_simulation` for "harmonic balance", `sp` for "s-parameter".
///   Each letter is the initial of a consecutive query token.
/// * **Prefixes/stems** — `keysight.ads.de.tech.Tech` for "Technology file". Requires ≥ 4
///   characters on the shorter side so `de` does not match everything.
fn coverage(
    tokens: &[String],
    title: &str,
    name: &str,
    idf: &[(String, f64)],
) -> (usize, f64, f64) {
    if tokens.is_empty() {
        return (0, 0.0, 0.0);
    }
    let mut words = query::words(&format!("{name} {title}"));
    // Retain compound identifiers as well as CamelCase words (PCell, LoadPull).
    words.extend(
        format!("{name} {title}")
            .to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .map(str::to_owned),
    );
    let mut hits = 0usize;
    let mut weight = 0.0;
    for tok in tokens {
        let covered = words.iter().any(|w| {
            let w = w.as_str();
            w == tok
                || (w.len() >= 4 && tok.starts_with(w) && tok.len() - w.len() <= 3)
                || (tok.len() >= 4 && w.starts_with(tok) && w.len() - tok.len() <= 3)
                || (w.len() > tok.len()
                    && tok.len() >= 4
                    && w.ends_with(tok)
                    && w.len() - tok.len() <= 3)
                || tokens
                    .windows(w.chars().count().max(1))
                    .any(|window| window.iter().any(|t| t == tok) && initialism(w, window))
        });
        if covered {
            hits += 1;
            weight += idf
                .iter()
                .find(|(t, _)| t == tok)
                .map(|(_, w)| *w)
                .unwrap_or(1.0);
        }
    }
    (hits, weight, hits as f64 * COVERAGE_BONUS_PER_TOKEN)
}

/// Inverse document frequency per query token, corpus-derived: `idf(token) = ln(1 + N/df)`.
///
/// Without this, a generic word was as good a hit as a specific one. "Technology file" is the
/// case: `file` is all over this corpus and lives in the **name** column (weight 10), so
/// `keysight.ads.dds.Picture.file` and four more `dds.*_file` members crowded out
/// `keysight.ads.de.tech.Tech` — the actual answer, matched by the rare word `technology`.
fn idf_weights(conn: &Connection, tokens: &[String]) -> Vec<(String, f64)> {
    let total: i64 = conn
        .query_row("SELECT count(*) FROM docs", [], |r| r.get::<_, i64>(0))
        .unwrap_or(0);
    if total <= 0 {
        return Vec::new();
    }
    let total = total as f64;
    tokens
        .iter()
        .map(|t| {
            let df: i64 = conn
                .query_row(
                    "SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ?",
                    [format!("\"{t}\"")],
                    |r| r.get::<_, i64>(0),
                )
                .unwrap_or(0);
            (t.clone(), (1.0 + total / (1.0 + df as f64)).ln())
        })
        .collect()
}

/// True when a short word reads as the initialism of consecutive `tokens` (`hb` for
/// \[harmonic, balance\]). Words of 2–4 letters only, which is where the ADS vocabulary lives.
///
/// The last clause covers the concatenated form ADS writes constantly — `pcell` for
/// "parameterized cell": a word that *ends with* a token with at most three characters glued
/// in front. Bounded on both sides so it cannot swallow unrelated words.
fn initialism(word: &str, tokens: &[String]) -> bool {
    let chars: Vec<char> = word.chars().collect();
    if chars.len() < 2 || chars.len() > 4 || !chars.iter().all(|c| c.is_ascii_lowercase()) {
        return false;
    }
    tokens.windows(chars.len()).any(|window| {
        window
            .iter()
            .zip(chars.iter())
            .all(|(tok, c)| tok.starts_with(*c))
    })
}

/// State questions retain their predicate signal. Generic filler such as "to"
/// must not promote add_variable_to_var_instance over Design.add_instance.
fn state_matches(raw_tokens: &[String], name: &str, title: &str) -> usize {
    let words = query::words(&format!("{name} {title}"));
    raw_tokens
        .iter()
        .filter(|t| matches!(t.as_str(), "is" | "has" | "can") && words.contains(t))
        .count()
}

/// `PHRASE_ADJACENCY_BONUS` when the query's tokens appear next to each other in the name.
fn phrase_bonus(tokens: &[String], name: &str) -> f64 {
    if tokens.len() < 2 {
        return 0.0;
    }
    // `open_workspace` → "open workspace", so the query "open a workspace" (tokens
    // open, workspace) is found as a phrase; `workspace_is_open` is not.
    let flat = query::normalized(name);
    let phrase = tokens.join(" ");
    if flat.contains(phrase.as_str()) {
        PHRASE_ADJACENCY_BONUS
    } else {
        0.0
    }
}

#[derive(Debug, thiserror::Error)]
pub enum DocsError {
    /// The honest "this version has no corpus yet" message: it names the command that
    /// fixes it instead of returning an empty result the model might read as "no such API".
    #[error("no documentation corpus in {0} — build it with: python3 tools/build_docs_corpus.py --ads-root <ADS install dir>")]
    MissingCorpus(PathBuf),
    #[error("{0} is not a usable corpus ({1}) — rebuild it with tools/build_docs_corpus.py")]
    Corrupt(PathBuf, String),
    #[error("sqlite: {0}")]
    Sqlite(#[from] rusqlite::Error),
    #[error("io: {0}")]
    Io(#[from] std::io::Error),
}

/// One search result. Field names match the stock front-end's `search_docs` output;
/// `score` is an ordinal priority where **higher is better**. The wire field matches
/// stock, but its numeric scale is specific to this index's complete ranking rules.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Hit {
    pub kind: String,
    pub module: String,
    pub category: String,
    pub name: String,
    pub summary: String,
    pub path: String,
    pub score: i64,
}

/// A `get_docs` payload. Stock returns a JSON object for the index/module pages and
/// **plain text** for member and guide pages, so we keep both shapes instead of
/// inventing one.
#[derive(Debug, Clone, Serialize, PartialEq)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Doc {
    Category {
        title: String,
        project: String,
        description: String,
        modules: Vec<ModuleEntry>,
        guides: Vec<GuideEntry>,
        examples: Vec<ExampleEntry>,
        /// Our corpus's ADS version stamp (e.g. `641.update2.1`). Stock reports a
        /// meaningless `"0.0.0"` here; ours is what makes "which version am I talking
        /// to" answerable from the MCP session alone (goal G2).
        version: String,
    },
    Module {
        title: String,
        module: String,
        label: String,
        description: String,
        content: String,
    },
    /// A member doc. Stock returns this as **plain text** (no JSON wrapper), so the
    /// caller passes `content` through verbatim.
    Member { title: String, content: String },
    /// A guide/concept page: `{title, kind, content}`, like stock's skill pages.
    Page { title: String, content: String },
    /// A page the corpus built from a `role='guide'` row. Stock answers these as
    /// `{title, kind:"guide", content}` — the `kind` is the only difference from
    /// `Page`, and it is what tells a client "this is prose to read", not an API listing.
    Guide { title: String, content: String },
    /// A worked example (`examples/...`). Stock's index and pages use `kind:"example"`,
    /// and the coverage gate treats a wrong `kind` as a failure, so we carry it rather
    /// than serving every prose page as `page`.
    Example { title: String, content: String },
    /// A one-call procedural recipe (`skills/...`). Measured: the official corpus has 25
    /// `guide` and 3 `skill` pages — two distinct prose kinds, not one.
    Skill { title: String, content: String },
    /// A category landing page: `{title, kind:"category", content}`. The official corpus
    /// cannot be crawled to these (its category bodies contain no links); we
    /// synthesise them from our own rows so that everything we advertise is reachable.
    /// The explicit rename is load-bearing: the enum's `rename_all = "lowercase"` would
    /// otherwise emit `"categorypage"`, and `kind` is contractual.
    #[serde(rename = "category")]
    CategoryPage { title: String, content: String },
}

/// Path roots that are categories in the official vocabulary. `system` is included so
/// `get_docs("system")` answers with a listing instead of letting the suffix fallback
/// resolve it to some unrelated member.
pub const CATEGORY_ROOTS: [&str; 9] = [
    "api",
    "examples",
    "design",
    "getting-started",
    "technology",
    "simulation",
    "troubleshooting",
    "skills",
    "system",
];

/// Top-level directories whose pages are prose to read, not API listings. Used to report
/// `kind:"guide"` for sphinx-sourced pages that our builder ingested as plain `page` rows
/// (measured: official serves `technology/layers` etc. as `kind:"guide"`).
pub const GUIDE_CATEGORIES: [&str; 5] = [
    "design",
    "getting-started",
    "technology",
    "simulation",
    "troubleshooting",
];

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct ModuleEntry {
    pub name: String,
    pub label: String,
    pub description: String,
    pub member_count: i64,
    pub path: String,
}

/// A guide/howto page listed by the index. Stock's own `guides` list is empty in 2027,
/// so only the *existence* of the field is contractual; the entry shape follows
/// [`ExampleEntry`] for internal consistency.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct GuideEntry {
    pub title: String,
    #[serde(rename = "type")]
    pub entry_type: String,
    pub path: String,
    pub summary: String,
    pub category: String,
}

/// An example page, with the modules its code touches. The stock index carries this
/// shape (`type/path/modules/summary/cross_module/category`) and models use it to hop
/// from a worked example to the API it exercises.
#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct ExampleEntry {
    pub title: String,
    #[serde(rename = "type")]
    pub entry_type: String,
    pub path: String,
    pub modules: Vec<String>,
    pub summary: String,
    pub cross_module: bool,
    pub category: String,
}

#[derive(Debug, Clone, Default)]
pub struct Meta {
    pub ads_version: String,
    pub ads_product: String,
    pub ads_root: String,
    pub n_members: i64,
    pub n_pages: i64,
}

#[derive(Debug)]
pub struct DocsIndex {
    conn: Connection,
    dir: PathBuf,
    pub meta: Meta,
    /// `ln(1 + members in module)` per module — the corpus-derived "how central is this
    /// module" prior used by [`search`]. See [`MODULE_PRIOR_WEIGHT`].
    module_prior: HashMap<String, f64>,
    /// Documented classes and module functions are useful starting points for
    /// an unqualified topic; nested properties remain available below them.
    entry_points: HashSet<String>,
    /// Execution requests prefer callable APIs over fields that describe their options.
    callable_names: HashSet<String>,
    /// Topic entry points can be missed by bounded FTS windows of dense members.
    topic_entries: Vec<TopicEntry>,
    /// Only inheritance edges stated in this build's installed class documentation.
    class_bases: HashMap<String, Vec<String>>,
}

struct RequestedClass {
    name: String,
    words: Vec<String>,
    bases: HashSet<String>,
}

/// Free text → a safe FTS5 `MATCH` expression: strip operators (a user typing `AND`
/// or a stray quote must not break the query), require all tokens, and OR in prefix
/// matches so a partial word still finds something.
fn fts_expression(query: &str) -> String {
    let tokens: Vec<&str> = query
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|t| !t.is_empty())
        .collect();
    if tokens.is_empty() {
        return String::new();
    }
    let exact = tokens
        .iter()
        .map(|t| format!("\"{t}\""))
        .collect::<Vec<_>>()
        .join(" AND ");
    let loose = tokens
        .iter()
        .map(|t| format!("\"{t}\"*"))
        .collect::<Vec<_>>()
        .join(" OR ");
    format!("{exact} OR {loose}")
}

/// The path a client passes back to `get_docs`.
///
/// Stock prefixes *search* paths with `docs:` and leaves *index* paths bare, and its
/// own `get_docs` accepts both; we reproduce that exactly so paths copied out of a
/// search result work unchanged ([`DocsIndex::get`] strips the prefix).
pub fn doc_path(kind: &str, module: &str, name: &str) -> String {
    if kind == "member" {
        let prefix = format!("{module}.");
        if !module.is_empty() && name.starts_with(&prefix) {
            format!("docs:api/{module}/{}", &name[prefix.len()..])
        } else {
            format!("docs:api/{name}")
        }
    } else {
        format!("docs:{}", name.trim_end_matches(".html"))
    }
}

/// Inverse of [`doc_path`]: candidate `docs.name` values a path could refer to.
fn name_candidates(path: &str) -> Vec<String> {
    let path = path.trim_start_matches("docs:").trim_start_matches('/');
    let mut out = vec![path.to_string()];
    // Sphinx page rows are stored with the `.html` suffix in `name`, while the index
    // advertises clean paths (`DesignCloud/howto/job`). Without this candidate the index
    // publishes paths its own `get_docs` cannot serve — measured: 27 dead links per corpus.
    // (`rtrim(name, '.html')` would work too but SQLite strips a *character set*, so
    // `.../plot` would match a query for `.../plo`.)
    if !path.ends_with(".html") {
        out.push(format!("{path}.html"));
    }
    if let Some(rest) = path.strip_prefix("api/") {
        out.push(rest.replace('/', "."));
        if let Some((module, member)) = rest.split_once('/') {
            out.push(format!("{module}.{member}"));
        }
    }
    out
}

/// Split `api/<module>/<Section>` into its two halves; `None` for anything shallower.
fn api_module_and_leaf(bare: &str) -> Option<(&str, &str)> {
    let rest = bare.strip_prefix("api/")?;
    let (module, leaf) = rest.rsplit_once('/')?;
    if module.is_empty() || leaf.is_empty() {
        None
    } else {
        Some((module, leaf))
    }
}

/// A string is safe to embed in a GLOB pattern only if it carries no GLOB metacharacters: a
/// pattern we did not write is a match we cannot reason about.
fn globbable(s: &str) -> bool {
    !s.is_empty() && !s.contains(['*', '?', '['])
}

/// The directory a corpus page name sits in: `pypde/docs/examples/x.html` → `examples`.
/// Used for the official `kind` vocabulary, because our rows keep the sphinx tree prefix while
/// the official surface is rooted at the tree itself.
fn parent_segment(name: &str) -> Option<&str> {
    name.trim_end_matches('/')
        .trim_end_matches(".html")
        .rsplit('/')
        .nth(1)
}

fn one_line(text: &str, width: usize) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= width {
        flat
    } else {
        format!("{}…", flat.chars().take(width).collect::<String>())
    }
}

impl DocsIndex {
    /// Open a corpus directory produced by `tools/build_docs_corpus.py`.
    ///
    /// Opened read-only, once per tool call rather than cached: a query is a couple of
    /// milliseconds, and it keeps `Connection` (which is `Send` but not `Sync`) out of
    /// the server's shared state entirely.
    pub fn open(dir: impl AsRef<Path>) -> Result<Self, DocsError> {
        let dir = dir.as_ref().to_path_buf();
        let db = dir.join("index.db");
        if !db.exists() {
            return Err(DocsError::MissingCorpus(dir));
        }
        let conn = Connection::open_with_flags(
            &db,
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )?;
        // Guard against a corpus built by a different builder version or truncated by
        // a partial run: a clear error beats an empty search result. sqlite records a
        // virtual table in sqlite_master with type='table', so don't filter on type.
        let has_fts: i64 = conn
            .query_row(
                "SELECT count(*) FROM sqlite_master WHERE name = 'docs_fts'",
                [],
                |r| r.get(0),
            )
            .unwrap_or(0);
        if has_fts == 0 {
            return Err(DocsError::Corrupt(dir, "no docs_fts table".into()));
        }
        if let Err(e) = conn.query_row("SELECT count(*) FROM docs_fts", [], |r| r.get::<_, i64>(0))
        {
            return Err(DocsError::Corrupt(
                dir,
                format!("docs_fts is unreadable: {e}"),
            ));
        }
        let mut meta = Meta::default();
        {
            // Scoped so the borrow of `conn` ends before `conn` moves into Self.
            let mut stmt = conn.prepare("SELECT key, value FROM meta")?;
            let mut rows = stmt.query([])?;
            while let Some(r) = rows.next()? {
                let k: String = r.get(0)?;
                let v: String = r.get(1)?;
                match k.as_str() {
                    "ads_version" => meta.ads_version = v,
                    "ads_product" => meta.ads_product = v,
                    "ads_root" => meta.ads_root = v,
                    "n_members" => meta.n_members = v.parse().unwrap_or(0),
                    "n_pages" => meta.n_pages = v.parse().unwrap_or(0),
                    _ => {}
                }
            }
        }
        let mut module_prior: HashMap<String, f64> = HashMap::new();
        {
            let mut stmt = conn.prepare(
                "SELECT module, count(*) FROM docs WHERE kind = 'member' AND module <> ''
                 GROUP BY module",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(r) = rows.next()? {
                let module: String = r.get(0)?;
                let n: i64 = r.get(1)?;
                module_prior.insert(module, (1.0 + n as f64).ln());
            }
        }
        let entry_points = {
            let mut stmt = conn.prepare(
                "SELECT name FROM docs WHERE kind = 'member' AND role IN ('class', 'function')",
            )?;
            let rows = stmt.query_map([], |row| row.get::<_, String>(0))?;
            rows.collect::<Result<HashSet<_>, _>>()?
        };
        let callable_names = {
            let mut stmt = conn.prepare(
                "SELECT name FROM docs WHERE kind = 'member' AND role IN ('class', 'function', 'method')",
            )?;
            let rows = stmt.query_map([], |row| row.get::<_, String>(0))?;
            rows.collect::<Result<HashSet<_>, _>>()?
        };
        let topic_entries = {
            let mut stmt = conn.prepare(
                "SELECT kind, name, module, category, summary, title FROM docs
                 WHERE kind='page' OR role IN ('class', 'function')",
            )?;
            let rows = stmt.query_map([], |row| {
                Ok((
                    (row.get(0)?, row.get(1)?),
                    (
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                        NAME_ONLY_ENTRY,
                        row.get(5)?,
                    ),
                ))
            })?;
            rows.collect::<Result<Vec<_>, _>>()?
        };
        let class_bases = {
            let mut stmt = conn.prepare("SELECT d.name, d.module, f.content FROM docs d JOIN docs_fts f ON f.rowid=d.id WHERE d.role='class'")?;
            let rows = stmt.query_map([], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                ))
            })?;
            let mut bases = HashMap::new();
            for row in rows {
                let (name, module, content) = row?;
                let parents = content
                    .lines()
                    .find_map(|line| line.trim().strip_prefix("Bases:"))
                    .map(|line| {
                        line.split(',')
                            .filter_map(|base| {
                                let base = base.trim();
                                let qualified = if base.contains('.') {
                                    base.to_string()
                                } else {
                                    format!("{module}.{base}")
                                };
                                entry_points.contains(&qualified).then_some(qualified)
                            })
                            .collect()
                    })
                    .unwrap_or_default();
                bases.insert(name, parents);
            }
            bases
        };
        Ok(Self {
            conn,
            dir,
            meta,
            module_prior,
            entry_points,
            callable_names,
            topic_entries,
            class_bases,
        })
    }

    /// Resolve requested class names once per search, rather than rescanning the
    /// whole class graph for every candidate row.
    fn requested_classes(&self, tokens: &[String]) -> Vec<RequestedClass> {
        let mut requested = Vec::new();
        for class in self.class_bases.keys() {
            let words = query::words(leaf_name(class));
            if words.is_empty() || !words.iter().all(|word| tokens.contains(word)) {
                continue;
            }
            let mut pending = self.class_bases.get(class).cloned().unwrap_or_default();
            let mut bases = HashSet::new();
            while let Some(base) = pending.pop() {
                if !bases.insert(base.clone()) {
                    continue;
                }
                if let Some(parents) = self.class_bases.get(&base) {
                    pending.extend(parents.iter().cloned());
                }
            }
            requested.push(RequestedClass {
                name: class.clone(),
                words,
                bases,
            });
        }
        requested
    }

    /// Credit a documented base property when the caller names its derived class.
    /// Only ranking uses these terms; the returned identifier remains the real base API.
    fn inherited_owner_terms(
        name: &str,
        candidates: &HashSet<String>,
        requested: &[RequestedClass],
    ) -> Vec<String> {
        let Some((owner, member)) = name.rsplit_once('.') else {
            return Vec::new();
        };
        let mut terms = Vec::new();
        for class in requested {
            if class.bases.contains(owner)
                && !candidates.contains(&format!("{}.{member}", class.name))
            {
                terms.extend(class.words.iter().cloned());
            }
        }
        terms.sort();
        terms.dedup();
        terms
    }

    /// An inherited alias should not crowd out its documented base method unless
    /// the caller specifically requested the derived class. Never infer inheritance
    /// from naming conventions or from another ADS build.
    fn inherited_alias(&self, name: &str, candidates: &HashSet<String>, tokens: &[String]) -> bool {
        let Some((owner, member)) = name.rsplit_once('.') else {
            return false;
        };
        let owner_words = query::words(leaf_name(owner));
        if !owner_words.is_empty() && owner_words.iter().all(|word| tokens.contains(word)) {
            return false;
        }
        let mut pending = self.class_bases.get(owner).cloned().unwrap_or_default();
        let mut seen = HashSet::new();
        while let Some(base) = pending.pop() {
            if !seen.insert(base.clone()) {
                continue;
            }
            if candidates.contains(&format!("{base}.{member}")) {
                return true;
            }
            if let Some(parents) = self.class_bases.get(&base) {
                pending.extend(parents.iter().cloned());
            }
        }
        false
    }

    pub fn dir(&self) -> &Path {
        &self.dir
    }

    /// Retrieve by full text, names and topic entry points, then rank by intent
    /// and coverage before using BM25 to break ties. Filters apply to every channel.
    pub fn search(
        &self,
        query: &str,
        kind: Option<&str>,
        module: Option<&str>,
        limit: usize,
    ) -> Result<Vec<Hit>, DocsError> {
        let limit = limit.clamp(1, 50);
        let tokens = query_tokens(query);
        let format_terms: Vec<_> = tokens
            .iter()
            .filter(|word| {
                matches!(
                    word.as_str(),
                    "csv" | "touchstone" | "smatrixio" | "hdf5" | "mdf"
                )
            })
            .cloned()
            .collect();
        let normalized = if tokens.is_empty() {
            query::normalized(query)
        } else {
            tokens.join(" ")
        };
        let intent = intent::Intent::new(query, &tokens);
        let base_expression = fts_expression(&normalized);
        let expr = std::iter::once(base_expression.as_str())
            .chain(intent.topics.iter().map(|topic| topic.expression))
            .map(|part| format!("({part})"))
            .collect::<Vec<_>>()
            .join(" OR ");
        if base_expression.is_empty() {
            return Ok(Vec::new());
        }
        let mut where_bits = Vec::new();
        let mut args: Vec<String> = Vec::new();
        if !expr.is_empty() {
            where_bits.push("docs_fts MATCH ?".to_string());
            args.push(expr.clone());
        }
        if let Some(k) = kind {
            where_bits.push("d.kind = ?".to_string());
            args.push(k.to_string());
        }
        if let Some(m) = module {
            where_bits.push("d.module LIKE ?".to_string());
            args.push(format!("%{m}%"));
        }
        let clause = if where_bits.is_empty() {
            String::new()
        } else {
            format!("WHERE {}", where_bits.join(" AND "))
        };
        // NB: `MATCH` may only appear in WHERE — sqlite rejects it inside a
        // SELECT/CASE expression ("unable to use function MATCH in the requested context").
        let score_expr = if expr.is_empty() {
            "0".to_string()
        } else {
            format!("bm25(docs_fts, {WEIGHTS})")
        };
        let sql = format!(
            "SELECT d.kind, d.name, d.module, d.category, d.summary, {score_expr} AS score, d.title
             FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
             {clause}
             ORDER BY score ASC LIMIT ?"
        );
        let mut args2: Vec<String> = args.clone();
        // Over-fetch generously: the name bonus can promote a row BM25 put far down, and the
        // fetch window is where exact-name rows used to disappear (measured: the query
        // "keysight.ads.de.Workspace" never saw the class row at all).
        args2.push((limit * 3).max(80).to_string());
        let ql = query.trim().to_lowercase();
        let idf = idf_weights(&self.conn, &tokens);
        // (kind, name) → (module, category, summary, bm25, title)
        let mut cand: HashMap<(String, String), Candidate> = HashMap::new();
        {
            let mut stmt = self.conn.prepare(&sql)?;
            let mut rows = stmt.query(rusqlite::params_from_iter(args2.iter()))?;
            while let Some(r) = rows.next()? {
                let kind: String = r.get(0)?;
                let name: String = r.get(1)?;
                let module: String = r.get(2)?;
                let category: String = r.get(3)?;
                let summary: String = r.get(4)?;
                let bm25: f64 = r.get(5)?;
                let title: String = r.get(6)?;
                cand.insert((kind, name), (module, category, summary, bm25, title));
            }
        }
        // The name channel, run as its own query because `MATCH` may only appear in WHERE and
        // the FTS pass above can only return rows it already ranked into the window.
        {
            let pat = like_escape(&ql);
            // The caller's filters apply here too — a `kind: "member"` search that leaked page
            // rows through this second channel would silently ignore the filter (a unit test
            // caught exactly that).
            let mut name_args: Vec<String> = vec![pat, ql.clone()];
            let mut sql_tail = String::new();
            if let Some(k) = kind {
                sql_tail.push_str(" AND kind = ?");
                name_args.push(k.to_string());
            }
            if let Some(m) = module {
                sql_tail.push_str(" AND module LIKE ?");
                name_args.push(format!("%{m}%"));
            }
            name_args.push(((limit * 6).max(60)).to_string());
            let mut stmt = self.conn.prepare(&format!(
                "SELECT kind, name, module, category, summary, title FROM docs
                  WHERE (lower(name) = ?2 OR lower(title) = ?2
                      OR lower(name) LIKE '%.' || ?1 ESCAPE '\\'
                      OR lower(name) LIKE '%' || ?1 || '%' ESCAPE '\\'){sql_tail}
                  ORDER BY CASE WHEN lower(name)=?2 THEN 0 WHEN lower(title)=?2 THEN 1 ELSE 2 END, length(name) LIMIT ?",
            ))?;
            let mut rows = stmt.query(rusqlite::params_from_iter(name_args.iter()))?;
            while let Some(r) = rows.next()? {
                let kind: String = r.get(0)?;
                let name: String = r.get(1)?;
                if cand.contains_key(&(kind.clone(), name.clone())) {
                    continue; // FTS already scored it; its bm25 is the better signal
                }
                cand.insert(
                    (kind, name),
                    (r.get(2)?, r.get(3)?, r.get(4)?, NAME_ONLY_ENTRY, r.get(5)?),
                );
            }
        }
        // Third pass: FTS restricted to the name and title columns. The name channel above
        // matches the *whole* query string against `name`, which is right for
        // "keysight.ads.de.Workspace" but useless for "plot a dataset" — the row the user
        // wants (`ex_create_sim_and_plot`) matches on a single token, and BM25 over all five
        // columns had no way to surface it inside the fetch window. Column-filtered MATCH is
        // how FTS5 expresses "the word appears in the name".
        if !tokens.is_empty() {
            let mut recall_terms = tokens.clone();
            recall_terms.extend(
                intent
                    .topics
                    .iter()
                    .flat_map(|topic| topic.recall.iter())
                    .map(|word| (*word).to_owned()),
            );
            for token in &tokens {
                let aliases: &[&str] = match token.as_str() {
                    "rotate" => &["orient", "orientation"],
                    "rfpro" => &["empro"],
                    "simulation" => &["simulate", "simulator", "sim"],
                    "technology" => &["tech"],
                    "application" => &["app"],
                    "property" => &["props", "properties", "attributes"],
                    "changed" => &["modified", "change"],
                    _ => &[],
                };
                recall_terms.extend(aliases.iter().map(|term| term.to_string()));
            }
            for (phrase, abbreviation) in [
                (["parameterized", "cell"], "pcell"),
                (["harmonic", "balance"], "hb"),
                (["s", "parameter"], "sp"),
            ] {
                if tokens.windows(2).any(|words| words == phrase) {
                    recall_terms.push(abbreviation.to_owned());
                }
            }
            let or_expr = recall_terms
                .iter()
                .map(|t| format!("\"{t}\""))
                .collect::<Vec<_>>()
                .join(" OR ");
            let col_expr = format!("name:({or_expr}) OR title:({or_expr})");
            let mut col_where = String::from(" WHERE docs_fts MATCH ?");
            let mut col_args: Vec<String> = vec![col_expr];
            if let Some(k) = kind {
                col_where.push_str(" AND d.kind = ?");
                col_args.push(k.to_string());
            }
            if let Some(m) = module {
                col_where.push_str(" AND d.module LIKE ?");
                col_args.push(format!("%{m}%"));
            }
            col_args.push(((limit * 10).max(200)).to_string());
            let mut stmt = self.conn.prepare(&format!(
                "SELECT d.kind, d.name, d.module, d.category, d.summary,
                        bm25(docs_fts, {WEIGHTS}) AS score, d.title
                 FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
                 {col_where}
                 ORDER BY score ASC LIMIT ?",
            ))?;
            let mut rows = stmt.query(rusqlite::params_from_iter(col_args.iter()))?;
            while let Some(r) = rows.next()? {
                let kind: String = r.get(0)?;
                let name: String = r.get(1)?;
                let module: String = r.get(2)?;
                let category: String = r.get(3)?;
                let summary: String = r.get(4)?;
                let bm25: f64 = r.get(5)?;
                let title: String = r.get(6)?;
                // Keep the **best** BM25 across passes rather than the first one seen: a row
                // the general pass scored poorly (short summary, thin content) but the
                // name/title pass scored strongly should not be stuck with the poor number.
                match cand.get(&(kind.clone(), name.clone())) {
                    Some(prev) if prev.3 <= bm25 => {}
                    _ => {
                        cand.insert((kind, name), (module, category, summary, bm25, title));
                    }
                }
            }
        }
        for ((entry_kind, name), entry) in &self.topic_entries {
            let primary = if entry_kind == "page" {
                intent.primary_topic(&entry.4)
            } else {
                intent.conceptual && intent.primary_topic(leaf_name(name))
            };
            if primary
                && kind.is_none_or(|value| value == entry_kind)
                && module.is_none_or(|value| entry.0.contains(value))
            {
                cand.entry((entry_kind.clone(), name.clone()))
                    .or_insert_with(|| entry.clone());
            }
        }
        // Retrieval admits partial matches, but ranking distinguishes documents
        // containing every topical word from an unrelated match on one loud verb.
        let all_terms = normalized
            .split_whitespace()
            .map(|word| format!("\"{word}\"*"))
            .collect::<Vec<_>>()
            .join(" AND ");
        let full_matches = matching_rows(&self.conn, &all_terms)?;
        let format_matches = if format_terms.is_empty() {
            None
        } else {
            Some(matching_rows(
                &self.conn,
                &fts_expression(&format_terms.join(" ")),
            )?)
        };
        let topic_matches = intent
            .topics
            .iter()
            .map(|topic| {
                matching_rows(&self.conn, topic.expression).map(|rows| (topic.words, rows))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let operation_pages = if intent.execution {
            matching_rows(&self.conn, &intent.operation_expression())?
        } else {
            HashSet::new()
        };
        // Keep predicate words for state questions; generic filler does not rank.
        let raw: Vec<String> = query
            .to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .filter(|t| t.len() >= 2)
            .map(str::to_string)
            .collect();
        // Coverage decides the tier; BM25 only orders inside it. That
        // is deliberate. Additive weights never survive contact with an unknown BM25 scale:
        // a body-text match worth -600 in BM25 simply outran any constant we were willing to
        // call sane, which is how `ann/intro/licensing.html` topped "harmonic balance" and dds
        // example pages beat the whole `tech` module for "Technology file".
        let mut scored: Vec<Ranked> = Vec::new();
        let candidate_names: HashSet<String> = cand.keys().map(|(_, name)| name.clone()).collect();
        let identifier_query = intent.literal;
        let requested_classes = self.requested_classes(&tokens);
        let exact_function_operation = candidate_names.iter().any(|name| {
            self.entry_points.contains(name) && query::words(leaf_name(name)) == tokens
        });
        let canonical_class = intent.conceptual
            && self
                .class_bases
                .keys()
                .any(|name| intent.primary_topic(leaf_name(name)));
        let direct_operation = candidate_names.iter().any(|name| {
            self.callable_names.contains(name) && query::words(leaf_name(name)) == tokens
        });
        for ((kind, name), (module, category, summary, bm25, title)) in cand {
            if is_private(&name)
                && !intent.private_names
                && !leaf_name(&name).eq_ignore_ascii_case(ql.trim_end_matches(['(', ')']))
            {
                continue;
            }
            let nl = name.to_lowercase();
            let full_match = full_matches.contains(&(kind.clone(), name.clone()));
            // A qualified/underscore identifier must not degrade into unrelated
            // results for one generic segment such as "missing" or "read".
            if identifier_query && !full_match && !nl.contains(ql.trim_end_matches(['(', ')'])) {
                continue;
            }
            let leaf_words = query::words(leaf_name(&name));
            let mut parent_words =
                query::words(name.rsplit_once('.').map_or("", |(parent, _)| parent));
            let inherited_terms =
                Self::inherited_owner_terms(&name, &candidate_names, &requested_classes);
            parent_words.extend(inherited_terms.iter().cloned());
            let mut semantic_name = format!("{name} {}", inherited_terms.join(" "));
            for (words, matches) in &topic_matches {
                if kind != "category" && matches.contains(&(kind.clone(), name.clone())) {
                    semantic_name.push(' ');
                    semantic_name.push_str(&words.join(" "));
                }
            }
            let named_operation = !leaf_words.is_empty()
                && tokens.starts_with(&leaf_words)
                && tokens[leaf_words.len()..]
                    .iter()
                    .all(|word| parent_words.contains(word));
            let class_facet = !identifier_query
                && tokens.iter().any(|word| intent::facet(word))
                && requested_classes.iter().any(|class| class.name == name)
                && leaf_words.iter().any(|word| !intent::facet(word));
            let topic_entry = (kind == "page" && !direct_operation && intent.primary_topic(&title))
                || (intent.conceptual
                    && self.class_bases.contains_key(&name)
                    && intent.primary_topic(leaf_name(&name)))
                || (intent.conceptual
                    && !canonical_class
                    && self.callable_names.contains(&name)
                    && intent.primary_topic(leaf_name(&name)));
            let bonus = if nl == ql {
                EXACT_NAME_BONUS
            } else if nl.ends_with(&format!(".{ql}"))
                || named_operation
                || class_facet
                || topic_entry
                || (kind == "page" && !tokens.is_empty() && query_tokens(&title) == tokens)
            {
                QUALIFIED_NAME_BONUS
            } else if nl.contains(&ql) {
                SUBSTRING_NAME_BONUS
            } else {
                0.0
            };
            let (hits, weight, cov) = coverage(&tokens, &title, &semantic_name, &idf);
            let (_, direct_weight, _) = coverage(&tokens, &title, &name, &idf);
            let exact = bonus == EXACT_NAME_BONUS;
            // A format is a constraint, not just a ranking hint. A legacy corpus
            // with no Touchstone documentation must not answer with Picture.file.
            // Keep body-only evidence and CamelCase names as well as exact APIs.
            if !exact
                && format_matches.as_ref().is_some_and(|matches| {
                    !matches.contains(&(kind.clone(), name.clone()))
                        && coverage(&format_terms, &title, &name, &[]).0 == 0
                })
            {
                continue;
            }
            let tier: u8 = if exact {
                0
            } else if bonus == QUALIFIED_NAME_BONUS {
                1
            } else if hits >= 2 {
                2
            } else if hits == 1 {
                3
            } else if bonus == SUBSTRING_NAME_BONUS {
                4
            } else {
                5
            };
            let tier = if !identifier_query
                && tokens.len() == 1
                && self.entry_points.contains(&name)
                && coverage(&tokens, "", leaf_name(&name), &[]).0 == 1
            {
                tier.saturating_sub(1)
            } else {
                tier
            };
            // A canonical class is the starting point for a whole-topic query;
            // a broad example index only lists some uses of that topic.
            let tier = if intent.conceptual
                && self.class_bases.contains_key(&name)
                && intent.primary_topic(leaf_name(&name))
            {
                tier.saturating_sub(1)
            } else {
                tier
            };
            // A predicate/getter is weaker evidence for an action request. An
            // explicit API name or a question asking for state keeps its priority.
            let leaf = leaf_name(&name).to_lowercase();
            let asking_state = intent.state;
            let predicate = ["get_", "is_", "has_", "can_"]
                .iter()
                .any(|prefix| leaf.starts_with(prefix))
                || leaf.ends_with("_exists");
            let tier = if !exact
                && !identifier_query
                && !asking_state
                && (predicate || (tokens.len() == 1 && leaf.starts_with("set_")))
            {
                tier + 1
            } else {
                tier
            };
            let tier =
                if intent.execution && kind == "member" && !self.callable_names.contains(&name) {
                    tier + 2
                } else {
                    tier
                };
            // A method must name its own action; the owning options class is
            // not evidence that replace()/mapping() writes a data file.
            let operation_name = if kind == "member" && !self.class_bases.contains_key(&name) {
                leaf_name(&name)
            } else {
                &name
            };
            let operation_title = if kind == "member" { "" } else { &title };
            let tier = if intent.execution
                && coverage(&intent.verbs, operation_title, operation_name, &[]).0 == 0
                && !(kind == "page" && operation_pages.contains(&(kind.clone(), name.clone())))
            {
                tier + 1
            } else {
                tier
            };
            let subject_name = if kind == "member" {
                name.rsplit_once('.')
                    .map(|(owner, member)| format!("{} {member}", leaf_name(owner)))
                    .unwrap_or_else(|| name.clone())
            } else {
                String::new()
            };
            let subject_title = if kind == "member" { "" } else { title.as_str() };
            let tier = if !identifier_query
                && !exact
                && asking_state
                && !intent.subjects.is_empty()
                && coverage(&intent.subjects, subject_title, &subject_name, &[]).0
                    < intent.subjects.len()
            {
                tier + 1
            } else {
                tier
            };
            let tier = if intent.conceptual
                && !intent.topics.is_empty()
                && kind == "member"
                && !self.callable_names.contains(&name)
            {
                tier + 1
            } else {
                tier
            };
            // Internal rows drop a whole tier rather than a fixed number of points, so a
            // private twin can never crowd out the public row it documents — while an exact
            // query for that private name still finds it (tier 0, `exact` above).
            let tier = if !exact && is_private(&name) {
                tier + PRIVATE_TIER_BUMP
            } else {
                tier
            };
            // Prefer the user-unit variant only when that same API is present.
            // ADS 2024 documents both experimental_uu and experimental_dbu;
            // alphabetical tie-breaking otherwise favours database units.
            let user_variant = name
                .replace(".experimental_dbu.", ".experimental_uu.")
                .replace(".db_dbu.", ".db_uu.");
            let tier = if !exact
                && user_variant != name
                && candidate_names.contains(&user_variant)
                && !raw
                    .iter()
                    .any(|word| matches!(word.as_str(), "dbu" | "database"))
            {
                tier + 1
            } else {
                tier
            };
            // A requested file format is a constraint: an unrelated report
            // preference must not beat the version's CSV documentation.
            let tier = if !exact
                && !format_terms.is_empty()
                && coverage(&format_terms, &title, &name, &[]).0 == 0
            {
                tier + 2
            } else {
                tier
            };
            let tier = if !identifier_query
                && !exact
                && self.inherited_alias(&name, &candidate_names, &tokens)
            {
                tier + 1
            } else {
                tier
            };
            // Product intent is a constraint: a generic create_view page must
            // not beat RFPro documentation just because it repeats "create".
            let tier = if !identifier_query
                && !exact
                && tokens.iter().any(|t| t == "rfpro")
                && !full_match
                && coverage(&["rfpro".into()], &summary, &semantic_name, &[]).0 == 0
            {
                tier + 2
            } else {
                tier
            };
            let tier = if !intent.literal
                && !asking_state
                && !intent.object.is_empty()
                && !full_match
                && coverage(&intent.object, &title, &semantic_name, &[]).0 < intent.object.len()
            {
                tier + 1
            } else {
                tier
            };
            let tier = if intent.execution
                && (kind == "page" || self.callable_names.contains(&name))
                && coverage(&intent.verbs, operation_title, operation_name, &[]).0 > 0
            {
                tier.saturating_sub(1)
            } else {
                tier
            };
            // A module overview can mention a topic only in its member list.
            // That body reference must not outrank a dedicated topic entry point.
            let tier = if !intent.literal
                && !intent.topics.is_empty()
                && kind == "page"
                && direct_weight == 0.0
                && !intent.primary_topic(&title)
            {
                tier + 1
            } else {
                tier
            };
            let prior = self
                .module_prior
                .get(&module)
                .copied()
                .unwrap_or(0.0)
                .min(MAX_MODULE_PRIOR);
            // "move instance" names both the operation and its owning object.
            // Preserve canonical module functions such as open_workspace when present.
            let owner_operation_bonus = if named_operation
                && leaf_words.len() < tokens.len()
                && !exact_function_operation
            {
                -200.0
            } else {
                0.0
            };
            let total = bm25
                + bonus
                + owner_operation_bonus
                + cov
                + if full_match { -25.0 } else { 0.0 }
                + phrase_bonus(&tokens, &name)
                - prior * MODULE_PRIOR_WEIGHT
                + depth_penalty(&name)
                + if hits == 0 && !tokens.is_empty() && bonus == 0.0 {
                    ZERO_COVERAGE_PENALTY
                } else {
                    0.0
                };
            let raw_hits = state_matches(&raw, &name, &title);
            scored.push(Ranked {
                tier,
                state_words: raw_hits,
                topic_weight: weight,
                // Literal terms are stronger than equivalent-topic context when
                // their overall topical coverage is otherwise equal.
                direct_weight,
                total,
                hit: Hit {
                    summary: one_line(&summary, 200),
                    path: doc_path(&kind, &module, &name),
                    score: 0,
                    kind,
                    module,
                    category,
                    name,
                },
            });
        }
        // Ties are common (BM25 collapses when the matching columns are identical), and the
        // old order then fell out of rowid, i.e. arbitrarily. Break them readably: the
        // shorter, more canonical name first — `Design.add_instance` before
        // `Design.add_instance_from_file` — which is also what a user expects to see first.
        scored.sort_by(|a, b| {
            a.tier
                .cmp(&b.tier)
                .then_with(|| b.state_words.cmp(&a.state_words))
                .then_with(|| b.topic_weight.total_cmp(&a.topic_weight))
                .then_with(|| b.direct_weight.total_cmp(&a.direct_weight))
                .then_with(|| a.total.total_cmp(&b.total))
                .then_with(|| a.hit.name.len().cmp(&b.hit.name.len()))
                .then_with(|| a.hit.name.cmp(&b.hit.name))
        });
        let mut out: Vec<Hit> = Vec::with_capacity(limit);
        let mut repeats: HashMap<String, usize> = HashMap::new();
        let score_ceiling = scored.len() as i64;
        for (rank, ranked) in scored.into_iter().enumerate() {
            let mut hit = ranked.hit;
            let key = leaf_name(&hit.name).to_lowercase();
            let seen = repeats.entry(key).or_insert(0);
            if *seen >= MAX_LEAF_REPEATS {
                continue;
            }
            *seen += 1;
            // A raw BM25 total omits the higher-priority coverage/private-API
            // tiers. Publish an ordinal score so it agrees with the full order.
            // Scores belong to this query; they are not cross-query thresholds.
            hit.score = score_ceiling - rank as i64;
            out.push(hit);
            if out.len() == limit {
                break;
            }
        }
        Ok(out)
    }

    /// Resolve a `get_docs` path. Stock's own wording for a miss is reused verbatim so
    /// that clients trained on the stock messages behave the same here.
    pub fn get(&self, path: &str) -> Result<Option<Doc>, DocsError> {
        let trimmed = path.trim();
        if trimmed.is_empty()
            || trimmed == "/"
            || trimmed == "index"
            || trimmed == "docs:index"
            || trimmed == "index.html"
        {
            // `index` is an alias of the top level, measured: stock's `get_docs("index")`
            // returns the same eight fields as `get_docs("")`.
            return Ok(Some(self.category_index()?));
        }
        // What was asked for, once, without the decorations clients add — every fallback below
        // has to agree on it.
        let bare = trimmed.trim_start_matches("docs:").trim_start_matches('/');
        // The first segment doubles as the official vocabulary when it is a known root.
        let official_root = bare
            .split('/')
            .next()
            .filter(|r| CATEGORY_ROOTS.contains(r));
        for cand in name_candidates(trimmed) {
            if let Some(row) = self.row_by_name(&cand)? {
                return Ok(Some(self.render_as(row, official_root)?));
            }
        }
        // A category root has no row of its own in our corpus (the official one has a body
        // and no links). Synthesise the listing *before* every fuzzy stage below, which would
        // otherwise resolve `design` to some unrelated page or member and report it as found.
        let bare_root = bare.trim_end_matches(".html");
        if CATEGORY_ROOTS.contains(&bare_root) {
            return Ok(Some(self.category_page(bare_root)?));
        }
        // The official surface is rooted at each sphinx tree, our rows keep the tree prefix:
        // `examples/rfpro/ex_create_rfpro_view` is `emtools/examples/rfpro/….html` here, and
        // `design/connectivity` is `pydocs/concepts/connectivity.html` (both measured). A build
        // artefact must not decide whether a page is reachable.
        if let Some(row) = self.row_by_tree_path(bare)? {
            return Ok(Some(self.render_as(row, official_root)?));
        }
        // Keysight also regrouped the prose trees: official `design/connectivity` is
        // `pydocs/concepts/connectivity.html`, so not even the directory survives the move. Match
        // on the leaf for prose roots, and only when that leaf names exactly one page — an
        // ambiguous leaf is answered with an honest 404 rather than a guess. A path containing
        // GLOB metacharacters is not a literal request at all, so heuristics do not apply to it.
        if official_root.is_some_and(|r| r != "api") && globbable(bare) {
            let leaf = bare
                .rsplit('/')
                .next()
                .unwrap_or(bare)
                .trim_end_matches(".html");
            if let Some(row) = self.row_by_unique_leaf(leaf)? {
                return Ok(Some(self.render_as(row, official_root)?));
            }
        }
        // The official corpus also publishes two catch-all pages per module, `api/<module>/API` and
        // `api/<module>/Other`. Those headings exist nowhere in the sphinx source — they are the
        // vendor's own regrouping — so the builder cannot derive them and we do not transcribe
        // them either. What we *can* do honestly is answer the request with our own listing: the
        // members of that module which no section page claims, computed from the `members` column the
        // builder fills in. The body below is ours; only the two group names were observed by reading
        // the official docs surface through its documented `get_docs` interface.
        if let Some((module, leaf)) = api_module_and_leaf(bare) {
            if leaf == "API" || leaf == "Other" {
                let top_level = leaf == "API";
                let rows = self.catch_all_members(module, top_level)?;
                if !rows.is_empty() {
                    let mut content = format!(
                        "# {module} — {leaf}\n\nGenerated by our docs index from this corpus's own \
                         rows. {}\n\n",
                        if top_level {
                            format!(
                                "The {n} names `{module}` itself defines — classes, functions and \
                                 module data, not members documented inside a class. Each name links \
                                 to its own page.",
                                n = rows.len()
                            )
                        } else {
                            format!(
                                "The {n} members this corpus documents under `{module}` that no \
                                 section page of the module lists, grouped by the class that owns \
                                 them. Class names link to their pages; the members under them are \
                                 shown as `code` because they are documented on their class's page \
                                 rather than having one of their own.",
                                n = rows.len()
                            )
                        }
                    );
                    if top_level {
                        content.push_str("## Names\n\n");
                        for (name, role, _) in &rows {
                            let short = name.strip_prefix(&format!("{module}.")).unwrap_or(name);
                            content.push_str(&format!("- `docs:api/{module}/{short}`"));
                            if !role.is_empty() {
                                content.push_str(&format!(" — {role}"));
                            }
                            content.push('\n');
                        }
                    } else {
                        // Grouped by owner, and only owners are linked: a nested constant has no page
                        // of its own, so linking one would advertise a dead path — the same class of
                        // defect as the index once publishing pages `get_docs` could not serve.
                        const CAP: usize = 200;
                        let mut shown = 0usize;
                        let mut last_owner = String::new();
                        for (name, role, _) in &rows {
                            let rest = name.strip_prefix(&format!("{module}.")).unwrap_or(name);
                            let owner = rest.split('.').next().unwrap_or(rest);
                            if owner != last_owner {
                                content.push_str(&format!("\n### `docs:api/{module}/{owner}`\n\n"));
                                last_owner = owner.to_string();
                            }
                            if shown >= CAP {
                                continue;
                            }
                            shown += 1;
                            let member = rest.rsplit('.').next().unwrap_or(rest);
                            content.push_str(&format!("- `{member}`"));
                            if !role.is_empty() {
                                content.push_str(&format!(" — {role}"));
                            }
                            content.push('\n');
                        }
                        if rows.len() > shown {
                            content.push_str(&format!(
                                "\n…and {} more; `search_docs` with the module as a term finds them.\n",
                                rows.len() - shown
                            ));
                        }
                    }
                    let sections = self.sections_of(module)?;
                    content.push_str("\nSections of this module:");
                    if sections.is_empty() {
                        content.push_str(" none in this corpus.\n");
                    } else {
                        content.push(' ');
                        content.push_str(
                            &sections
                                .iter()
                                .map(|(t, _)| format!("`docs:api/{module}/{t}`"))
                                .collect::<Vec<_>>()
                                .join(", "),
                        );
                        content.push_str(".\n");
                    }
                    content.push_str(
                        "\nThe two group names `API` and `Other` come from the official ADS docs \n\
                         surface, read through its documented `get_docs` interface; the listing above \n\
                         is computed from our own corpus rows and written here, not transcribed.\n",
                    );
                    return Ok(Some(Doc::CategoryPage {
                        title: format!("{module} — {leaf}"),
                        content,
                    }));
                }
            }
        }
        // A module the index advertises always has members, but may have no page row of
        // its own (the sphinx build didn't emit one). Synthesise it rather than 404ing
        // on a path we ourselves published — the index must not contain dead links.
        if let Some(stripped) = bare.strip_prefix("api/") {
            let module = stripped.replace('/', ".");
            let members = self.members_of(&module)?;
            if !members.is_empty() {
                return Ok(Some(Doc::Module {
                    title: module.clone(),
                    module: module.clone(),
                    label: module.clone(),
                    description: String::new(),
                    content: self.module_content_from_members(&module, &members),
                }));
            }
            // A public module page can exist with no members of its own: the official corpus
            // publishes `api/keysight.ads.de.experimental.lpp` while its members are documented
            // under the private `…experimental._lpp`. Our section rows know that module, so the
            // page is assembled from them instead of 404ing on a path we advertise ourselves.
            let sections = self.sections_of(&module)?;
            if !sections.is_empty() {
                let mut content = format!("# {module}\n\n## Sections\n\n");
                for (title, summary) in &sections {
                    content.push_str(&format!("- `docs:api/{module}/{title}`"));
                    if !summary.is_empty() {
                        content.push_str(&format!(" — {summary}"));
                    }
                    content.push('\n');
                }
                return Ok(Some(Doc::Module {
                    title: module.clone(),
                    module: module.clone(),
                    label: module.clone(),
                    description: String::new(),
                    content,
                }));
            }
        }
        // Last resort, same as query_corpus.py: a suffix match beats "not found" for a
        // path the client assembled slightly wrong. Prose paths are excluded: answering
        // `design/instances` with the member `keysight.ads.de….instances` returned an API listing
        // where the official corpus serves a guide, which is a wrong answer delivered politely.
        if official_root.is_none_or(|root| root == "api") {
            // A member documented under a private submodule is published by the official corpus
            // under its public module: `api/keysight.ads.de/NS` is `keysight.ads.de._pde.NS`
            // (measured). The generic suffix stage below cannot answer it — its 3-character floor
            // rejects `NS`, and lowering that floor would let bogus paths resolve to unrelated
            // members, which is the failure that floor was added for. So match inside the module
            // subtree instead, where the request itself constrains the candidate set.
            if let Some((module, leaf)) = bare
                .strip_prefix("api/")
                .and_then(|rest| rest.rsplit_once('/'))
            {
                if let Some(row) = self.row_by_module_leaf(module, leaf)? {
                    return Ok(Some(self.render_as(row, official_root)?));
                }
                if let Some(row) = self.row_by_reexport(module, leaf)? {
                    return Ok(Some(self.render_as(row, official_root)?));
                }
            }
            // A slash carries a module or category constraint. Dropping that
            // constraint can turn a missing path into an unrelated `.page`
            // property in an older release's documentation.
            if !bare.contains('/') {
                if let Some(row) = self.row_by_suffix(trimmed)? {
                    return Ok(Some(self.render_as(row, official_root)?));
                }
            }
        }
        Ok(None)
    }

    /// Resolve a public path whose row is stored under a sphinx tree prefix.
    ///
    /// GLOB, not LIKE: LIKE folds ASCII case and would let `examples/…` answer for `EXAMPLES/…`
    ///, and the separator is written literally so a match can only start at a
    /// directory boundary — `les/rfpro/x` must not resolve to `emtools/examples/rfpro/x.html`.
    /// Shortest name wins, so the answer is deterministic when two trees ship the same page.
    fn row_by_tree_path(&self, path: &str) -> Result<Option<Row>, DocsError> {
        if !globbable(path) {
            return Ok(None);
        }
        Ok(self
            .conn
            .query_row(
                "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
                 FROM docs
                 WHERE kind != 'member'
                   AND (name GLOB ('*/' || ?1) OR name GLOB ('*/' || ?1 || '.html'))
                 ORDER BY length(name), name LIMIT 1",
                params![path],
                Row::from_row,
            )
            .optional()?)
    }

    /// Leaf-name lookup for the prose roots, which Keysight regrouped (official
    /// `design/connectivity` ← `pydocs/concepts/connectivity.html`). Safe only under a
    /// uniqueness guarantee: two pages sharing the leaf means we do not know which one the caller
    /// meant, and a plausible wrong page is worse than a 404.
    fn row_by_unique_leaf(&self, leaf: &str) -> Result<Option<Row>, DocsError> {
        if !globbable(leaf) {
            return Ok(None);
        }
        let mut stmt = self.conn.prepare(
            "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
             FROM docs
             WHERE kind != 'member'
               AND (name GLOB ('*/' || ?1) OR name GLOB ('*/' || ?1 || '.html'))
             ORDER BY length(name), name LIMIT 2",
        )?;
        let rows = stmt
            .query_map(params![leaf], Row::from_row)?
            .collect::<Result<Vec<_>, _>>()?;
        Ok(if rows.len() == 1 {
            rows.into_iter().next()
        } else {
            None
        })
    }

    fn row_by_name(&self, name: &str) -> Result<Option<Row>, DocsError> {
        Ok(self
            .conn
            .query_row(
                "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
                 FROM docs WHERE name = ?1 OR detail_path = ?1 OR rtrim(detail_path, '.html') = ?1 LIMIT 1",
                params![name],
                Row::from_row,
            )
            .optional()?)
    }

    fn row_by_reexport(&self, module: &str, leaf: &str) -> Result<Option<Row>, DocsError> {
        // Public ADS modules re-export enums documented in sibling/private
        // modules. Require an actual requested module in this corpus, preserve
        // the complete member name, and stay within the same package family.
        if !globbable(module) || !globbable(leaf) {
            return Ok(None);
        }
        let known: bool = self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM docs WHERE module = ?1 OR name = ?1)",
            [module],
            |row| row.get(0),
        )?;
        if !known {
            return Ok(None);
        }
        // ADS components are keysight.ads.<component>; standalone data
        // packages such as keysight.pwdatatools have a two-segment root.
        let depth = if module.starts_with("keysight.ads.") {
            3
        } else {
            2
        };
        let family = module.split('.').take(depth).collect::<Vec<_>>().join(".");
        Ok(self.conn.query_row(
            "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
             FROM docs WHERE kind = 'member' AND name GLOB (?1 || '.*')
             AND name GLOB ('*.' || ?2) ORDER BY length(name), name LIMIT 1",
            params![family, leaf], Row::from_row,
        ).optional()?)
    }

    fn row_by_suffix(&self, path: &str) -> Result<Option<Row>, DocsError> {
        // Resolve by trailing dotted identifier, e.g. `.../writable_library_names` ->
        // `keysight.ads.de.Workspace.writable_library_names`. The match must land on a
        // segment boundary: matching a bare tail with `LIKE '%page'` resolved the
        // deliberately bogus path `no/such/page` to `keysight.ads.dds.Page` and reported
        // it as found. GLOB (not LIKE) because `_` is literal there, and identifiers are
        // [A-Za-z0-9_] so no other GLOB metacharacter can appear.
        let tail = path.rsplit('/').next().unwrap_or(path);
        let tail = tail.rsplit('.').next().unwrap_or(tail);
        if tail.len() < 3 || !tail.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
            return Ok(None);
        }
        Ok(self
            .conn
            .query_row(
                "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
                 FROM docs WHERE name = ?1 OR name GLOB ?2 ORDER BY length(name) LIMIT 1",
                params![tail, format!("*.{}", tail)],
                Row::from_row,
            )
            .optional()?)
    }

    /// `official_root` is the first segment of the requested path when that segment is one of
    /// the official category roots. It decides the prose vocabulary, measured against the
    /// official corpus: `examples/**` is `kind:"example"`, `skills/**` is `kind:"skill"`, every
    /// other prose root is `kind:"guide"`. Our builder records all of those as plain `page` rows,
    /// so without this the coverage gate sees nine "official kind=example, ours kind=page".
    fn render_as(&self, row: Row, official_root: Option<&str>) -> Result<Doc, DocsError> {
        let body = self.page_text(&row.page_file)?;
        if row.kind == "member" {
            let mut content = body;
            if content.trim().is_empty() {
                content = match (&row.signature, &row.summary) {
                    (Some(sig), s) if !sig.is_empty() => format!("{sig}\n\n{}", s.trim()),
                    _ => row.summary.clone(),
                };
            }
            return Ok(Doc::Member {
                title: row.name.clone(),
                content,
            });
        }
        if let Some(root) = official_root.filter(|r| *r != "api") {
            let title = row.title.clone();
            return Ok(match root {
                "examples" => Doc::Example {
                    title,
                    content: body,
                },
                "skills" => Doc::Skill {
                    title,
                    content: body,
                },
                _ => Doc::Guide {
                    title,
                    content: body,
                },
            });
        }
        // A guide/concept page that happens to be named like a module still reads as a
        // module page when we have members under it.
        let members = self.members_of(&row.name)?;
        if !members.is_empty() {
            let description = one_line(&row.summary, 400);
            let content = if body.trim().is_empty() {
                self.module_content_from_members(&row.name, &members)
            } else {
                body
            };
            return Ok(Doc::Module {
                title: row.name.clone(),
                module: row.name.clone(),
                label: if row.title.is_empty() || row.title == row.name {
                    row.name.clone()
                } else {
                    row.title.clone()
                },
                description,
                content,
            });
        }
        if row.kind == "module" {
            // An explicit module row from the builder: the page sphinx documents the module on.
            // Reached only when no members carry this module string — otherwise the synthesised
            // listing above is both richer and consistent with the rest of the surface (measured:
            // the public `…experimental.lpp` page documents `…experimental._lpp.*` members).
            return Ok(Doc::Module {
                title: row.name.clone(),
                module: row.name.clone(),
                label: if row.title.is_empty() || row.title == row.name {
                    row.name.clone()
                } else {
                    row.title.clone()
                },
                description: one_line(&row.summary, 400),
                content: body,
            });
        }
        if row.role == "guide" {
            return Ok(Doc::Guide {
                title: row.title.clone(),
                content: body.clone(),
            });
        }
        if row.role == "skill" {
            return Ok(Doc::Skill {
                title: row.title.clone(),
                content: body.clone(),
            });
        }
        if row.role == "category" {
            return Ok(Doc::CategoryPage {
                title: row.title.clone(),
                content: body.clone(),
            });
        }
        // Kind by path, for sphinx-sourced rows our builder recorded as plain `page`: the
        // official surface labels these `example` / `guide`, and `kind` is contractual. The
        // row's own directory is what counts, since its name keeps the sphinx tree prefix.
        if parent_segment(&row.name) == Some("examples")
            || parent_segment(&row.category) == Some("examples")
        {
            return Ok(Doc::Example {
                title: row.title.clone(),
                content: body.clone(),
            });
        }
        if GUIDE_CATEGORIES.contains(&row.category.split('/').next().unwrap_or("")) {
            return Ok(Doc::Guide {
                title: row.title.clone(),
                content: body.clone(),
            });
        }
        if row.role == "guide" {
            return Ok(Doc::Guide {
                title: row.title.clone(),
                content: body,
            });
        }
        Ok(Doc::Page {
            title: row.title.clone(),
            content: body,
        })
    }

    fn page_text(&self, page_file: &str) -> Result<String, DocsError> {
        let path = self.dir.join(page_file);
        match std::fs::read_to_string(&path) {
            Ok(s) => Ok(s),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Err(DocsError::Corrupt(
                self.dir.clone(),
                format!("{page_file} is referenced by index.db but missing on disk"),
            )),
            Err(e) => Err(e.into()),
        }
    }

    /// `api/<module>/<leaf>` where the member is documented under a submodule of `<module>`.
    ///
    /// Ambiguity is answered with a 404 rather than a guess: if two submodules each have a member
    /// of that name, we do not know which one the client meant.
    fn row_by_module_leaf(&self, module: &str, leaf: &str) -> Result<Option<Row>, DocsError> {
        if leaf.is_empty() || !leaf.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
            return Ok(None);
        }
        let exact = format!("{module}.{leaf}");
        let mut stmt = self
            .conn
            .prepare(
                "SELECT kind, name, title, module, category, role, signature, page_file, detail_path, summary
                 FROM docs WHERE kind = 'member' AND (name = ?1 OR name GLOB ?2)
                 ORDER BY length(name), name LIMIT 2",
            )?;
        let rows: Vec<Row> = stmt
            .query_map(params![exact, format!("{module}.*.{leaf}")], Row::from_row)?
            .collect::<Result<_, _>>()?;
        // One candidate is an answer we can defend: the exact name, or the only member of that leaf
        // in the module subtree. Two distinct names means two submodules compete, and then the
        // honest answer is the 404 — unless the exact name is among them.
        if rows.len() > 1 && !rows.iter().any(|r| r.name == exact) {
            return Ok(None);
        }
        Ok(rows.into_iter().next())
    }

    /// Section (category) pages belonging to a module, as `(title, one-line summary)`.
    fn sections_of(&self, module: &str) -> Result<Vec<(String, String)>, DocsError> {
        let mut stmt = self.conn.prepare(
            "SELECT title, summary FROM docs WHERE kind = 'category' AND module = ?1
                 ORDER BY name",
        )?;
        let rows = stmt.query_map(params![module], |r| {
            Ok((
                r.get::<_, String>(0)?,
                one_line(&r.get::<_, String>(1)?, 120),
            ))
        })?;
        let mut out = Vec::new();
        for r in rows {
            out.push(r?);
        }
        Ok(out)
    }

    /// The members behind the two official catch-all pages of `module`.
    ///
    /// `top_level` (the `API` page) is every name the module itself defines. Without it (the `Other`
    /// page) it is the nested members that **no** section page claims — read from the builder's
    /// `members` column, a JSON list of qualified names per section, and compared exactly.
    /// Re-deriving that from the sections' prose would move the substring hazard into the index,
    /// which is where `design%` once swallowed `DesignCloud/`.
    fn catch_all_members(
        &self,
        module: &str,
        top_level: bool,
    ) -> Result<Vec<(String, String, String)>, DocsError> {
        let mut claimed: HashSet<String> = HashSet::new();
        if !top_level {
            let mut stmt = self.conn.prepare(
                "SELECT members FROM docs
                 WHERE kind = 'category' AND module = ?1 AND members IS NOT NULL",
            )?;
            let rows = stmt.query_map(params![module], |r| r.get::<_, Option<String>>(0))?;
            for r in rows {
                let Some(json) = r? else { continue };
                if let Ok(serde_json::Value::Array(items)) = serde_json::from_str(&json) {
                    for item in items {
                        if let Some(name) = item.as_str() {
                            claimed.insert(name.to_string());
                        }
                    }
                }
            }
        }
        let prefix = format!("{module}.");
        let mut stmt = self.conn.prepare(
            "SELECT name, role, summary FROM docs
             WHERE kind = 'member' AND module = ?1 ORDER BY name",
        )?;
        let rows = stmt.query_map(params![module], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ))
        })?;
        let mut out = Vec::new();
        for r in rows {
            let (name, role, summary) = r?;
            let Some(rest) = name.strip_prefix(&prefix) else {
                continue;
            };
            // A name with a further dot lives inside a class/submodule; without one it is the
            // module's own. `top_level` picks which of the two the caller wants.
            if rest.contains('.') == top_level {
                continue;
            }
            if !top_level && claimed.contains(&name) {
                continue;
            }
            out.push((name, role, summary));
        }
        Ok(out)
    }

    fn members_of(&self, module: &str) -> Result<Vec<String>, DocsError> {
        let mut stmt = self
            .conn
            .prepare("SELECT name FROM docs WHERE kind = 'member' AND module = ?1 ORDER BY name")?;
        let rows = stmt.query_map(params![module], |r| r.get::<_, String>(0))?;
        let mut out = Vec::new();
        for r in rows {
            out.push(r?);
        }
        Ok(out)
    }

    fn module_content_from_members(&self, module: &str, members: &[String]) -> String {
        let mut s = format!("# {module}\n\n## Members\n\n");
        for m in members {
            s.push_str(&format!(
                "- {}\n",
                m.strip_prefix(&format!("{module}.")).unwrap_or(m)
            ));
        }
        s
    }

    /// The `get_docs("")` payload: one entry per module that actually has members.
    /// Synthesise a category landing page from our own rows, so that every category root we
    /// advertise is reachable. The official corpus cannot be crawled this way — measured, its
    /// category bodies contain no links at all — and our own gate forbids advertising a
    /// path `get_docs` cannot serve, so the listing has to come from the rows themselves.
    fn category_page(&self, root: &str) -> Result<Doc, DocsError> {
        let mut lines: Vec<String> = Vec::new();
        if root == "api" {
            let mut stmt = self.conn.prepare(
                "SELECT module, count(*) FROM docs
                 WHERE kind = 'member' AND module <> '' AND substr(module, 1, 1) <> '_'
                 GROUP BY module ORDER BY module",
            )?;
            let pairs: Vec<(String, i64)> = stmt
                .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?
                .collect::<Result<_, _>>()?;
            for (module, n) in pairs {
                lines.push(format!("- `docs:api/{module}` — {n} members"));
            }
        } else {
            // GLOB, not LIKE: LIKE folds ASCII case, which once made `design%` swallow
            // `DesignCloud/...` and publish dead links. GLOB is case-sensitive and our
            // roots are plain lowercase letters, so no GLOB metacharacter can appear.
            let mut stmt = self.conn.prepare(
                "SELECT name, title, summary FROM docs
                 WHERE kind = 'page' AND (name GLOB ?1 OR category = ?2)
                 ORDER BY name LIMIT 300",
            )?;
            let rows: Vec<(String, String, String)> = stmt
                .query_map(params![format!("{root}/*"), root], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?))
                })?
                .collect::<Result<_, _>>()?;
            for (name, title, summary) in rows {
                let summary = one_line(&summary, 160);
                if summary.is_empty() {
                    lines.push(format!("- `docs:{name}` — {title}"));
                } else {
                    lines.push(format!("- `docs:{name}` — {summary}"));
                }
            }
        }
        let heading = match root {
            "api" => "Python API modules",
            "examples" => "Worked examples",
            "design" => "Building and editing designs",
            "getting-started" => "Getting started",
            "technology" => "Technology: layers, rules, substrates",
            "simulation" => "Setting up, running and reading simulations",
            "troubleshooting" => "Troubleshooting",
            "skills" => "Skills: one-call procedural recipes",
            "system" => "System guidance",
            other => other,
        };
        let body = if lines.is_empty() {
            format!("# {heading}\n\nNo pages in this category in this corpus yet.\n")
        } else {
            format!("# {heading}\n\n{}\n", lines.join("\n"))
        };
        Ok(Doc::CategoryPage {
            title: heading.to_string(),
            content: body,
        })
    }

    fn category_index(&self) -> Result<Doc, DocsError> {
        // Private modules (`_pde_app`, …) stay out of the *index*, matching stock, whose
        // index only lists public modules — but get_docs still resolves their paths, so
        // a member found by search never 404s. Hiding them from search too would make
        // real APIs undiscoverable; the index is navigation, not a permission list.
        let mut stmt = self.conn.prepare(
            "SELECT module, count(*) FROM docs WHERE kind = 'member' AND module <> '' AND substr(module, 1, 1) <> '_' GROUP BY module ORDER BY module",
        )?;
        let pairs: Vec<(String, i64)> = stmt
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect::<Result<_, _>>()?;
        let mut modules = Vec::with_capacity(pairs.len());
        for (module, member_count) in pairs {
            let (label, description) = match self.row_by_name(&module)? {
                Some(row) => (
                    if row.title.is_empty() || row.title == module {
                        module.clone()
                    } else {
                        row.title
                    },
                    one_line(&row.summary, 300),
                ),
                None => (module.clone(), String::new()),
            };
            modules.push(ModuleEntry {
                name: module.clone(),
                label,
                description,
                member_count,
                path: format!("api/{module}"),
            });
        }
        let project = "ads".to_string();
        let description = format!(
            "ADS Python API documentation for MCP embedding ({} members in {} pages).",
            self.meta.n_members, self.meta.n_pages
        );
        // Our own authored guides live under `getting-started/` and `design/` (built from
        // docs_corpus/guides by tools/build_docs_corpus.py). Stock leaves its `guides` list
        // **empty in 2027 even though the pages exist** — measured — so a client following
        // the index can never discover them. Advertising ours costs nothing and makes the
        // pages reachable without being told their exact path.
        let guides = self
            .list_pages(
                &[
                    "pydocs/concepts",
                    "pydocs/howto",
                    "pydocs/intro",
                    "getting-started",
                    "design",
                ],
                "guide",
            )?
            .into_iter()
            .map(|(title, path, summary, category)| GuideEntry {
                title,
                entry_type: "guide".into(),
                path,
                summary,
                category,
            })
            .collect();
        let examples = self
            .list_pages(&["pypde/examples"], "example")?
            .into_iter()
            .map(|(title, path, summary, category)| {
                let body = self.content_of(&path).unwrap_or_default();
                let modules = self.related_modules(&format!("{title} {body}"));
                ExampleEntry {
                    cross_module: modules.len() > 1,
                    modules,
                    title,
                    entry_type: "example".into(),
                    path,
                    summary,
                    category,
                }
            })
            .collect();
        Ok(Doc::Category {
            title: "ADS Python API Documentation".into(),
            project,
            description,
            modules,
            guides,
            examples,
            version: self.meta.ads_version.clone(),
        })
    }

    /// Pages whose category starts with one of `prefixes`, as
    /// `(title, path, one-line summary, category)`.
    fn list_pages(
        &self,
        prefixes: &[&str],
        _kind_hint: &str,
    ) -> Result<Vec<(String, String, String, String)>, DocsError> {
        if prefixes.is_empty() {
            return Ok(Vec::new());
        }
        // Case-sensitive prefix match. `category LIKE 'design%'` looked right but SQLite's
        // LIKE is case-insensitive for ASCII, so our authored-guide prefix `design` also
        // swallowed `DesignCloud/...` — 27 unrelated pages advertised as our guides.
        // `=` on TEXT uses BINARY collation, and the `…/` arm keeps `design` from matching
        // a sibling category such as `designer`.
        let mut sql = String::from(
            "SELECT name, title, summary, category FROM docs WHERE kind = 'page' AND (",
        );
        let mut args: Vec<String> = Vec::new();
        let mut conds: Vec<String> = Vec::new();
        for p in prefixes {
            let bound = format!("{p}/");
            args.push(p.to_string());
            args.push(bound.clone());
            conds.push(format!(
                "(category = ?{} OR substr(category, 1, {}) = ?{})",
                args.len() - 1,
                bound.chars().count(),
                args.len()
            ));
        }
        sql.push_str(&conds.join(" OR "));
        sql.push_str(") ORDER BY name");
        let mut stmt = self.conn.prepare(&sql)?;
        let rows = stmt.query_map(rusqlite::params_from_iter(args.iter()), |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
            ))
        })?;
        let mut out = Vec::new();
        for r in rows {
            let (name, title, summary, category) = r?;
            out.push((
                title,
                name.trim_end_matches(".html").to_string(),
                one_line(&summary, 200),
                category,
            ));
        }
        Ok(out)
    }

    /// Every module name this corpus documents.
    fn known_modules(&self) -> Result<std::collections::BTreeSet<String>, DocsError> {
        let mut stmt = self
            .conn
            .prepare("SELECT DISTINCT module FROM docs WHERE module <> ''")?;
        let rows = stmt.query_map([], |r| r.get::<_, String>(0))?;
        let mut out = std::collections::BTreeSet::new();
        for r in rows {
            out.insert(r?);
        }
        Ok(out)
    }

    /// Modules mentioned in free text, restricted to [`DocsIndex::known_modules`].
    fn related_modules(&self, text: &str) -> Vec<String> {
        extract_modules(text, &self.known_modules().unwrap_or_default())
    }

    /// Full text of a page by the bare path we publish in the index.
    fn content_of(&self, path: &str) -> Option<String> {
        let row = self
            .row_by_name(path)
            .ok()
            .flatten()
            .or_else(|| self.row_by_suffix(path).ok().flatten())?;
        self.page_text(&row.page_file).ok()
    }
}

/// Dotted `keysight.…` mentions in a page, kept only when they name a module this
/// corpus actually documents.
///
/// Matching against the corpus (instead of a regex) is what stops
/// `keysight.ads.de.db_uu.create_schematic` — a *function* — being reported as a
/// module, which is exactly the kind of detail a model would then pass to
/// `get_docs("api/keysight.ads.de.db_uu.create_schematic")` and get nothing from.
fn extract_modules(text: &str, known: &std::collections::BTreeSet<String>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for token in text
        .split(|c: char| !(c.is_ascii_alphanumeric() || c == '.' || c == '_'))
        .map(|t| t.trim_matches('.'))
        .filter(|t| t.starts_with("keysight."))
    {
        // Longest module prefix wins: `a.b.c` may be `a.b` + a member name.
        let mut candidate = token;
        while candidate.contains('.') {
            if known.contains(candidate) {
                if !out.iter().any(|m| m == candidate) {
                    out.push(candidate.to_string());
                }
                break;
            }
            match candidate.rfind('.') {
                Some(pos) => candidate = &candidate[..pos],
                None => break,
            }
        }
    }
    out.sort();
    out.dedup();
    out
}

/// A row for [`create_corpus`] — the test fixture's input shape.
#[doc(hidden)]
pub struct FixtureDoc<'a> {
    pub kind: &'a str,
    pub name: &'a str,
    pub module: &'a str,
    pub role: &'a str,
    /// Left empty to fall back to `pypde/de`, like the API rows the builder emits.
    pub category: &'a str,
    pub signature: Option<&'a str>,
    pub summary: &'a str,
    /// Full page text; written to `pages/<sha1>.txt` like the real builder.
    pub content: &'a str,
}

/// Build a throwaway corpus with **the same DDL the Python builder uses**
/// (`tests/corpus_schema.sql`, which `tests/test_build_docs_corpus.py` pins against
/// `tools/build_docs_corpus.py::SCHEMA`). `#[doc(hidden)]`: production never calls it.
#[doc(hidden)]
pub fn create_corpus(
    dir: &Path,
    docs: &[FixtureDoc<'_>],
    meta: &[(&str, &str)],
) -> Result<(), DocsError> {
    const SCHEMA: &str = include_str!("../../../../tests/corpus_schema.sql");
    std::fs::create_dir_all(dir.join("pages"))?;
    let conn = Connection::open(dir.join("index.db"))?;
    conn.execute_batch(SCHEMA)?;
    for (i, d) in docs.iter().enumerate() {
        let digest = sha1_hex(d.content);
        std::fs::write(dir.join("pages").join(format!("{digest}.txt")), d.content)?;
        conn.execute(
            "INSERT INTO docs (id, kind, name, title, module, category, role, signature, summary, page_file, detail_path, content)
             VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)",
            params![
                i as i64 + 1, d.kind, d.name,
                d.name.rsplit('.').next().unwrap_or(d.name),
                d.module, if d.category.is_empty() { "pypde/de" } else { d.category }, d.role, d.signature, d.summary,
                format!("pages/{digest}.txt"), format!("{}.html", d.name), d.content
            ],
        )?;
    }
    for (k, v) in meta {
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?1, ?2)",
            params![k, v],
        )?;
    }
    Ok(())
}

/// sha1 of the page text, to name fixture files the way the builder does
/// (content-addressed `pages/<sha1>.txt`). Hand-rolled rather than pulling a crate
/// for one call in a test helper.
fn sha1_hex(text: &str) -> String {
    let mut msg: Vec<u8> = text.as_bytes().to_vec();
    let bit_len = (msg.len() as u64) * 8;
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    let mut h: [u32; 5] = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 80];
        for (i, b) in chunk.chunks(4).enumerate() {
            w[i] = u32::from_be_bytes([b[0], b[1], b[2], b[3]]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = h;
        for (i, &wi) in w.iter().enumerate() {
            let f = match i {
                0..=19 => (b & c) | ((!b) & d),
                20..=39 => b ^ c ^ d,
                40..=59 => (b & c) | (b & d) | (c & d),
                _ => b ^ c ^ d,
            };
            let k = match i {
                0..=19 => 0x5A82_7999,
                20..=39 => 0x6ED9_EBA1,
                40..=59 => 0x8F1B_BCDC,
                _ => 0xCA62_C1D6,
            };
            let tmp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = tmp;
        }
        for (slot, val) in h.iter_mut().zip([a, b, c, d, e]) {
            *slot = slot.wrapping_add(val);
        }
    }
    h.iter().map(|w| format!("{w:08x}")).collect()
}

#[allow(dead_code)]
struct Row {
    kind: String,
    name: String,
    title: String,
    module: String,
    category: String,
    role: String,
    #[allow(dead_code)]
    signature: Option<String>,
    page_file: String,
    #[allow(dead_code)]
    detail_path: String,
    summary: String,
}

impl Row {
    fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            kind: r.get(0)?,
            name: r.get(1)?,
            title: r.get(2)?,
            module: r.get(3)?,
            category: r.get(4)?,
            role: r.get(5)?,
            signature: r.get(6)?,
            page_file: r.get(7)?,
            detail_path: r.get(8)?,
            summary: r.get(9)?,
        })
    }
}

#[cfg(test)]
mod tests;

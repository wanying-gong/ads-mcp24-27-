//! Environment / deployment resolution.
//!
//! Unlike the stock binary — which bakes in ``HPEESOF_DIR`` semantics — we take
//! explicit roots so one install can serve several ADS versions on the same
//! machine.

use std::path::{Path, PathBuf};

/// Where the ADS session registry lives.
pub const SESSION_REGISTRY_REL: &str = "hpeesof/de/sessions";

fn installation_value(text: &str, name: &str) -> Option<String> {
    let mut found = None;
    for (key, value) in text
        .trim_start_matches('\u{feff}')
        .lines()
        .filter_map(|line| line.split_once('='))
    {
        if key.trim() != name {
            continue;
        }
        let value = value.trim();
        if found.is_some_and(|previous| previous != value) {
            return None;
        }
        found = Some(value);
    }
    found.filter(|value| !value.is_empty()).map(str::to_owned)
}

pub fn version_stamp(root: &Path) -> Option<String> {
    let text = std::fs::read_to_string(root.join("config/de_ver.cfg")).ok()?;
    installation_value(&text, "VERSION").filter(|stamp| kernel_number(stamp).is_some())
}

fn kernel_number(stamp: &str) -> Option<u32> {
    let mut parts = stamp.split(['.', '-', '_']);
    let kernel = parts.next()?;
    if kernel.is_empty()
        || !kernel.bytes().all(|byte| byte.is_ascii_digit())
        || !parts
            .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_alphanumeric()))
    {
        return None;
    }
    kernel.parse().ok()
}

#[derive(Debug, Clone)]
pub struct Env {
    /// `$HOME`, overridable for tests and for driving a sandboxed GUI.
    pub home: PathBuf,
    /// ADS install root (`$HPEESOF_DIR` or `--ads-root`).
    pub ads_root: Option<PathBuf>,
    /// Explicit docs corpus dir (`$ADS_MCP_CORPUS`), highest priority in
    /// [`Env::docs_corpus_dir`]. A field rather than only an env read so tests can
    /// pin it without racing other tests over the process environment.
    pub corpus_dir: Option<PathBuf>,
}

impl Env {
    /// Environment the Python worker needs to import the ADS packages.
    ///
    /// A worker started with the ambient environment of an MCP host cannot import
    /// `keysight.ads.de` at all: that module links `libael_python.so`, which lives in
    /// `<root>/lib/linux_x86_64` and is found only via `LD_LIBRARY_PATH`. Measured on both
    /// installs: bare `import keysight.ads.de` fails with
    /// `ImportError: libael_python.so: cannot open shared object file`, and succeeds once
    /// the install's library and bin directories are on the path. So the spawn environment
    /// is not a convenience, it is the difference between a headless session and an empty
    /// namespace.
    ///
    /// Existing values are *prepended to*, never replaced: a user who already curated
    /// `LD_LIBRARY_PATH` (or ran us from an ADS shell) keeps their setup.
    ///
    /// Windows uses DLL lookup through PATH; Linux uses LD_LIBRARY_PATH.
    pub fn ads_runtime_env(&self) -> Vec<(String, String)> {
        let Some(root) = self.ads_root.as_ref() else {
            return Vec::new();
        };
        let root = root.to_string_lossy().trim_end_matches('/').to_string();
        #[cfg(windows)]
        {
            let mut directories = vec![
                root.clone() + "/bin",
                root.clone() + "/lib/win32_64",
                root.clone() + "/tools/python",
                root.clone() + "/common/bin",
            ];
            if let Some(previous) = std::env::var_os("PATH") {
                directories.push(previous.to_string_lossy().into_owned());
            }
            return vec![
                ("HPEESOF_DIR".into(), root),
                ("PATH".into(), directories.join(";")),
            ];
        }
        #[cfg(not(windows))]
        self.posix_runtime_env(root)
    }

    #[cfg(not(windows))]
    fn posix_runtime_env(&self, root: String) -> Vec<(String, String)> {
        let sep = if cfg!(windows) { ';' } else { ':' };
        let lib = format!("{root}/lib/linux_x86_64");
        let bin = format!("{root}/bin");
        let mut out: Vec<(String, String)> = Vec::new();
        out.push(("HPEESOF_DIR".into(), root.clone()));
        // Deliberately not conditional on the directories existing: an ADS install that
        // lacks lib/linux_x86_64 is broken anyway, and a wrong path in the variable is
        // harmless, whereas skipping it would reintroduce the confusing ImportError.
        let libs: Vec<String> = std::env::var("LD_LIBRARY_PATH")
            .unwrap_or_default()
            .split(sep)
            .filter(|p| !p.is_empty() && *p != lib && *p != bin)
            .map(str::to_string)
            .collect();
        out.push((
            "LD_LIBRARY_PATH".into(),
            join_path_list(&[lib, bin.clone()], sep, &libs),
        ));
        let path: Vec<String> = std::env::var("PATH")
            .unwrap_or_default()
            .split(sep)
            .filter(|p| !p.is_empty() && *p != bin)
            .map(str::to_string)
            .collect();
        out.push(("PATH".into(), join_path_list(&[bin], sep, &path)));
        // `keysight.ads.de` pulls in Qt; without a platform plugin an import on a
        // display-less host prints plugin errors (and on some builds aborts).
        // ADS 2024 requires xcb and a usable DISPLAY; offscreen crashes that SDK.
        // Never override an explicit platform choice.
        if std::env::var_os("QT_QPA_PLATFORM").is_none() {
            let product = self
                .ads_root
                .as_ref()
                .and_then(|root| std::fs::read_to_string(root.join("config/de_ver.cfg")).ok())
                .and_then(|text| installation_value(&text, "PRODUCT"));
            let legacy_qt = product.is_some_and(|product| {
                let mut words = product.split_whitespace();
                words
                    .next()
                    .is_some_and(|word| word.eq_ignore_ascii_case("ADS"))
                    && words.next() == Some("2024")
            }) || self.ads_version_stamp().as_deref().and_then(kernel_number)
                == Some(602);
            let platform = if legacy_qt { "xcb" } else { "offscreen" };
            out.push(("QT_QPA_PLATFORM".into(), platform.into()));
        }
        out
    }

    /// `ADS_MCP_NO_DOCS` — hide the docs tools entirely.
    ///
    /// Read from the environment as well as the command line because most MCP hosts
    /// configure a server with a `command` + `env` block and never let you add arguments.
    /// Accepted spellings: `1`, `true`, `yes`, `on` (case-insensitive).
    pub fn docs_disabled_from_env() -> bool {
        std::env::var_os("ADS_MCP_NO_DOCS")
            .map(|v| {
                matches!(
                    v.to_string_lossy().trim().to_ascii_lowercase().as_str(),
                    "1" | "true" | "yes" | "on"
                )
            })
            .unwrap_or(false)
    }

    pub fn detect() -> Self {
        let home = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" })
            .or_else(|| std::env::var_os("HOME"))
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/"));
        let ads_root = std::env::var_os("HPEESOF_DIR").map(PathBuf::from);
        let corpus_dir = std::env::var_os("ADS_MCP_CORPUS").map(PathBuf::from);
        Self {
            home,
            ads_root,
            corpus_dir,
        }
    }

    pub fn with_home(home: impl Into<PathBuf>) -> Self {
        Self {
            home: home.into(),
            ads_root: std::env::var_os("HPEESOF_DIR").map(PathBuf::from),
            corpus_dir: std::env::var_os("ADS_MCP_CORPUS").map(PathBuf::from),
        }
    }

    /// `$HOME/hpeesof/de/sessions` — same directory the stock provider writes.
    pub fn session_dir(&self) -> PathBuf {
        self.home.join(SESSION_REGISTRY_REL)
    }

    /// Bundled sphinx HTML docs for this install
    /// Central or component-local DE documentation, for startup diagnostics.
    pub fn docs_html_dir(&self) -> Option<PathBuf> {
        let root = self.ads_root.as_ref()?;
        ["doc/python/de/html", "de/python/docs/html"]
            .into_iter()
            .map(|relative| root.join(relative))
            .find(|candidate| candidate.is_dir())
    }

    /// Version stamp from ``config/de_ver.cfg``, a small key=value file whose
    /// ``VERSION`` value keys the per-version docs corpus:
    ///
    /// ```text
    /// VERSION=641.update2.1
    /// PRODUCT=ADS 2026 Update 2.1
    /// ```
    pub fn ads_version_stamp(&self) -> Option<String> {
        version_stamp(self.ads_root.as_deref()?)
    }

    /// Select the MCP contract introduced by ADS 2027 Update 0.1.
    pub fn updated_mcp_contract(&self) -> bool {
        self.ads_version_stamp()
            .as_deref()
            .and_then(kernel_number)
            .is_some_and(|kernel| kernel >= 651)
    }

    /// Per-version docs corpus (`corpus/<version stamp>/index.db`, built by
    /// `tools/build_docs_corpus.py`).
    ///
    /// Resolution order, first hit wins:
    /// 1. [`Env::corpus_dir`] — explicit override (`--corpus` / tests). **Authoritative**:
    ///    returned even when the path is wrong, so the error names the path the operator
    ///    set instead of silently serving a different version's corpus.
    /// 2. `$ADS_MCP_CORPUS` — same treatment.
    /// 3. `<repo>/corpus/<ads_version_stamp>` — the version named by `HPEESOF_DIR`.
    ///    Keying on the stamp is what keeps 2026 and 2027 apart.
    /// 4. `<repo>/corpus/<single dir>` — only when there is exactly one corpus.
    ///
    /// Returns `None` rather than guessing a *different version's* corpus: answering a
    /// 2026 question out of a 2027 index is worse than saying "no corpus".
    pub fn docs_corpus_dir(&self) -> Option<PathBuf> {
        self.docs_corpus_for_version(self.ads_version_stamp().as_deref())
    }

    /// Resolve documentation for the execution target, independently of the worker's install.
    pub fn docs_corpus_for_version(&self, stamp: Option<&str>) -> Option<PathBuf> {
        if let Some(p) = &self.corpus_dir {
            return Some(p.clone());
        }
        if let Some(p) = std::env::var_os("ADS_MCP_CORPUS") {
            return Some(PathBuf::from(p));
        }
        let roots: Vec<PathBuf> = {
            let mut v = Vec::new();
            if let Some(runtime) = std::env::var_os("ADS_MCP_RUNTIME") {
                v.push(PathBuf::from(runtime).join("corpus"));
            }
            if let Some(cache) = std::env::var_os("ADS_MCP_CACHE") {
                v.push(PathBuf::from(cache).join("corpus"));
            }
            v.push(self.home.join(".cache/ads-mcp/corpus"));
            if let Some(dir) = self.corpus_dir.as_ref().and_then(|p| p.parent()) {
                v.push(dir.to_path_buf());
            }
            if let Ok(exe) = std::env::current_exe() {
                let mut dir = exe.as_path();
                while let Some(p) = dir.parent() {
                    v.push(p.join("corpus"));
                    dir = p;
                }
            }
            if let Ok(cwd) = std::env::current_dir() {
                v.push(cwd.join("corpus"));
            }
            v
        };
        for base in &roots {
            if let Some(stamp) = stamp.filter(|stamp| kernel_number(stamp).is_some()) {
                let cand = base.join(stamp);
                if cand.join("index.db").is_file() {
                    return Some(cand);
                }
            }
        }
        // No stamp (or no matching corpus): only fall back when unambiguous.
        if stamp.is_none() {
            for base in &roots {
                let mut only: Option<PathBuf> = None;
                let mut ambiguous = false;
                if let Ok(entries) = std::fs::read_dir(base) {
                    for e in entries.flatten() {
                        let p = e.path();
                        if p.join("index.db").is_file() {
                            if only.is_some() {
                                ambiguous = true;
                            }
                            only = Some(p);
                        }
                    }
                }
                if !ambiguous {
                    if let Some(p) = only {
                        return Some(p);
                    }
                }
            }
        }
        None
    }

    /// Directory to run the Python worker in, from `ADS_MCP_WORKER_CWD`.
    ///
    /// Unset means inherit our cwd — exactly what stock `ads-mcp` does, since
    /// `_mcp_worker.py` never touches the working directory. Set it when the caller
    /// must not have ADS droppings land in the repository: `create_workspace` and the
    /// simulators write `de_sim.cfg` / `hpeesofsim.cfg` into whatever directory the
    /// worker is standing in, so a verification run launched from the repo root both
    /// litters the repo and leaves state that the *next* ADS run from that directory
    /// reads back (one gate contaminating the next).
    pub fn worker_cwd(&self) -> Option<PathBuf> {
        std::env::var_os("ADS_MCP_WORKER_CWD").map(PathBuf::from)
    }

    /// Worker script implementing the JSON-lines protocol (`compat/ads_mcp_repl/worker.py`).
    pub fn worker_script(&self) -> Option<PathBuf> {
        if let Some(p) = std::env::var_os("_ADS_MCP_WORKER_SCRIPT") {
            return Some(PathBuf::from(p));
        }
        if let Some(runtime) = std::env::var_os("ADS_MCP_RUNTIME") {
            return Some(PathBuf::from(runtime).join("ads_mcp_repl/worker.py"));
        }
        let locate = |directory: &Path| {
            directory
                .ancestors()
                .take(5)
                .map(|parent| parent.join("compat/ads_mcp_repl/worker.py"))
                .find(|candidate| candidate.is_file())
        };
        std::env::current_exe()
            .ok()
            .and_then(|path| path.parent().and_then(locate))
            .or_else(|| {
                std::env::current_dir()
                    .ok()
                    .and_then(|directory| locate(&directory))
            })
    }
}

/// `head` first, then `tail`, joined by the platform path separator.
///
/// The first occurrence of an entry wins, so an entry the caller is about to add is not
/// repeated further down the list.
#[cfg(any(not(windows), test))]
fn join_path_list(head: &[String], sep: char, tail: &[String]) -> String {
    let mut seen: Vec<&str> = Vec::new();
    let mut parts: Vec<String> = Vec::new();
    for part in head.iter().chain(tail.iter()) {
        if seen.contains(&part.as_str()) {
            continue;
        }
        seen.push(part.as_str());
        parts.push(part.clone());
    }
    parts.join(&sep.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn without_an_install_there_is_nothing_to_inject() {
        // Pinned explicitly: `with_home` inherits `$HPEESOF_DIR`, so leaving it unset here
        // would silently test a developer's shell instead of the no-install case.
        let mut e = Env::with_home("/h");
        e.ads_root = None;
        assert!(
            e.ads_runtime_env().is_empty(),
            "with no ads_root we must not invent an environment"
        );
    }

    #[test]
    #[cfg(unix)]
    fn the_worker_gets_the_library_path_that_makes_keysight_importable() {
        // Without this the worker starts, seeds nothing, and local mode is an empty
        // namespace — the failure we actually hit before this existed.
        let mut e = Env::with_home("/h");
        e.ads_root = Some(PathBuf::from("/opt/ADS2027"));
        let env = e.ads_runtime_env();
        let get = |k: &str| {
            env.iter()
                .find(|(n, _)| n == k)
                .map(|(_, v)| v.clone())
                .unwrap_or_default()
        };
        assert_eq!(
            get("HPEESOF_DIR"),
            "/opt/ADS2027",
            "trailing separator trimmed"
        );
        assert!(
            get("LD_LIBRARY_PATH").starts_with("/opt/ADS2027/lib/linux_x86_64:"),
            "libael_python.so lives there; the loader has to see it first: {}",
            get("LD_LIBRARY_PATH")
        );
        assert!(
            get("LD_LIBRARY_PATH").contains("/opt/ADS2027/bin"),
            "bin carries the sibling libraries: {}",
            get("LD_LIBRARY_PATH")
        );
        assert!(
            get("PATH").starts_with("/opt/ADS2027/bin:"),
            "ads binaries first: {}",
            get("PATH")
        );
    }

    #[test]
    #[cfg(unix)]
    fn an_explicit_platform_choice_is_respected() {
        // We only add the headless fallback; if the operator set QT_QPA_PLATFORM (say to
        // "xcb" to drive a real display) overriding it would break their setup.
        let mut e = Env::with_home("/h");
        e.ads_root = Some(PathBuf::from("/opt/ADS2027"));
        let env = e.ads_runtime_env();
        let present = env.iter().any(|(k, _)| k == "QT_QPA_PLATFORM");
        assert_eq!(
            present,
            std::env::var_os("QT_QPA_PLATFORM").is_none(),
            "the variable is added only when the environment does not already choose one"
        );
    }

    #[test]
    fn prepending_never_drops_or_duplicates_what_was_already_there() {
        let joined = join_path_list(
            &["/ads/lib".into(), "/ads/bin".into()],
            ':',
            &["/usr/lib".into(), "/opt/lib".into()],
        );
        assert_eq!(joined, "/ads/lib:/ads/bin:/usr/lib:/opt/lib");
        let deduped = join_path_list(&["/ads/bin".into()], ':', &["/ads/bin".into()]);
        assert_eq!(deduped, "/ads/bin", "an existing entry is not repeated");
    }

    #[test]
    fn session_dir_matches_upstream_layout() {
        let e = Env::with_home("/h");
        assert_eq!(e.session_dir(), PathBuf::from("/h/hpeesof/de/sessions"));
    }

    #[test]
    fn version_stamp_is_the_value_not_the_whole_file() {
        let dir = std::env::temp_dir().join(format!("ads-mcp-ver-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("config")).unwrap();
        std::fs::write(
            dir.join("config/de_ver.cfg"),
            "VERSION=641.update2.1\nPRODUCT=ADS 2026 Update 2.1\n",
        )
        .unwrap();
        let e = Env {
            home: "/".into(),
            ads_root: Some(dir.clone()),
            corpus_dir: None,
        };
        assert_eq!(e.ads_version_stamp().as_deref(), Some("641.update2.1"));
        std::fs::write(dir.join("config/de_ver.cfg"), "PRODUCT=ADS\n").unwrap();
        assert_eq!(
            e.ads_version_stamp(),
            None,
            "a file without VERSION must not guess"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn missing_install_is_absent_not_panic() {
        let e = Env {
            home: "/nonexistent".into(),
            ads_root: Some("/nonexistent".into()),
            corpus_dir: None,
        };
        assert!(e.docs_html_dir().is_none());
        assert!(e.ads_version_stamp().is_none());
    }

    #[test]
    fn finds_real_install_when_present() {
        let e = Env {
            home: "/".into(),
            ads_root: Some("/usr/local/ADS2027".into()),
            corpus_dir: None,
        };
        if Path::new("/usr/local/ADS2027/config/de_ver.cfg").is_file() {
            let stamp = e.ads_version_stamp().unwrap();
            assert!(
                stamp.starts_with("6") && !stamp.contains('\n') && !stamp.contains('='),
                "bad stamp {stamp:?}"
            );
            assert!(e.docs_html_dir().is_some());
        }
    }
}

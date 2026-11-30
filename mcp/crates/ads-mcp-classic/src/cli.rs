//! Command line. Hand-rolled: the surface is tiny and we want zero surprise
//! dependencies in a binary that ships next to an ADS install.

use std::time::Duration;

use tool_surface::SurfaceMode;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Config {
    pub home: Option<String>,
    pub ads_root: Option<String>,
    pub surface: SurfaceMode,
    pub timeout: Duration,
    pub log_level: String,
    /// Whether `--log-level` was actually passed, so an environment default
    /// (`ADS_MCP_CLASSIC_LOG`, or stock's `ADS_MCP_LOG`) can win over the built-in default
    /// but never over an explicit choice by the operator.
    pub log_level_explicit: bool,
    /// Publish MCP tool `annotations` (off by default: stock publishes none).
    pub tool_annotations: bool,
    /// Publish `search_docs` / `get_docs` at all.
    ///
    /// Off with `--no-docs` or `ADS_MCP_NO_DOCS=1`. The two tools are hidden rather than
    /// left in place to fail: a host should never be offered a tool that can only answer
    /// "no corpus built", because a model will call it once, read the failure as fact, and
    /// stop trusting the API it was asking about.
    pub docs_enabled: bool,
    pub diagnostics: bool,
    /// Opt in to bounded captures and recovery from malformed MCP frames.
    pub hardened: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            home: None,
            ads_root: None,
            surface: SurfaceMode::Native,
            // Generous: execute_python runs on the GUI's Qt main thread, and a
            // real simulation setup can take a while.
            timeout: Duration::ZERO,
            log_level: "info".into(),
            log_level_explicit: false,
            tool_annotations: false,
            docs_enabled: true,
            diagnostics: false,
            hardened: false,
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum ParseError {
    MissingValue(String),
    BadValue { flag: String, value: String },
    Unknown(String),
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ParseError::MissingValue(flag) => write!(f, "{flag} needs a value"),
            ParseError::BadValue { flag, value } => write!(f, "{flag} got invalid value '{value}'"),
            ParseError::Unknown(flag) => write!(f, "unknown option {flag}"),
        }
    }
}

impl std::error::Error for ParseError {}

pub const USAGE: &str = "\
ads-mcp-classic — MCP front-end for Keysight ADS design sessions

Usage:
  ads-mcp-classic [OPTIONS]

Options:
  --home <PATH>          user home whose hpeesof/de/sessions registry to read
                         (default: $HOME)
  --ads-root <PATH>      ADS install root, for bundled API docs
                         (default: $HPEESOF_DIR)
  --no-docs              do not publish search_docs/get_docs at all (also $ADS_MCP_NO_DOCS=1);
                         use it when no corpus has been built and a lean tool list is wanted
  --surface <native|split>
                         tool surface: 'native' always publishes all eight tools
                         (default, matches stock ads-mcp); 'split' hides
                         execution tools until something is connected
  --timeout <SECONDS>    per-call worker timeout (default: none; 0 disables)
  --log-level <LEVEL>    trace|debug|info|warn|error (default: info); logs go to
                         stderr, never stdout (env: $ADS_MCP_CLASSIC_LOG, or $ADS_MCP_LOG
                         for compatibility with the stock ads-mcp; an explicit
                         --log-level beats both)
  --tool-annotations     publish MCP tool annotations (readOnlyHint and friends). Off by
                         default: the stock ads-mcp publishes none, so neither do we
  --diagnostics          include additional connection/runtime diagnostics; off by default
  --hardened             opt in to capture/frame limits and malformed-frame recovery
  -h, --help             print this help
  -V, --version          print version and exit
";

pub fn parse<I: IntoIterator<Item = String>>(iter: I) -> Result<(Config, bool, bool), ParseError> {
    let mut cfg = Config::default();
    let mut help = false;
    let mut version = false;
    let mut iter = iter.into_iter();
    while let Some(arg) = iter.next() {
        let mut take = |flag: &str| -> Result<String, ParseError> {
            iter.next()
                .ok_or_else(|| ParseError::MissingValue(flag.to_string()))
        };
        match arg.as_str() {
            "--home" => cfg.home = Some(take("--home")?),
            "--ads-root" => cfg.ads_root = Some(take("--ads-root")?),
            "--surface" => {
                let v = take("--surface")?;
                cfg.surface = match v.as_str() {
                    "native" => SurfaceMode::Native,
                    "split" => SurfaceMode::Split,
                    _ => {
                        return Err(ParseError::BadValue {
                            flag: "--surface".into(),
                            value: v,
                        })
                    }
                };
            }
            "--timeout" => {
                let v = take("--timeout")?;
                let bad = || ParseError::BadValue {
                    flag: "--timeout".into(),
                    value: v.clone(),
                };
                let secs: u64 = v.parse().map_err(|_| bad())?;
                cfg.timeout = Duration::from_secs(secs);
            }
            "--log-level" => {
                cfg.log_level = take("--log-level")?;
                cfg.log_level_explicit = true;
            }
            "--tool-annotations" => cfg.tool_annotations = true,
            "--no-docs" => cfg.docs_enabled = false,
            "--diagnostics" => cfg.diagnostics = true,
            "--hardened" => cfg.hardened = true,
            "-h" | "--help" => help = true,
            "-V" | "--version" => version = true,
            other => return Err(ParseError::Unknown(other.to_string())),
        }
    }
    Ok((cfg, help, version))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(v: &[&str]) -> Vec<String> {
        v.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn defaults_match_the_stock_binary() {
        let (cfg, help, version) = parse(args(&[])).unwrap();
        assert!(!help && !version);
        assert_eq!(cfg.surface, SurfaceMode::Native);
        assert_eq!(cfg.timeout, Duration::ZERO);
        assert!(cfg.home.is_none() && cfg.ads_root.is_none());
    }

    #[test]
    fn flags_are_parsed() {
        let (cfg, _, _) = parse(args(&[
            "--home",
            "/tmp/scratch",
            "--ads-root",
            "/usr/local/ADS2026_Update2.1",
            "--surface",
            "split",
            "--timeout",
            "5",
            "--log-level",
            "debug",
        ]))
        .unwrap();
        assert_eq!(cfg.home.as_deref(), Some("/tmp/scratch"));
        assert_eq!(
            cfg.ads_root.as_deref(),
            Some("/usr/local/ADS2026_Update2.1")
        );
        assert_eq!(cfg.surface, SurfaceMode::Split);
        assert_eq!(cfg.timeout, Duration::from_secs(5));
        assert_eq!(cfg.log_level, "debug");
    }

    #[test]
    fn help_and_version_short_circuit() {
        assert!(parse(args(&["--help"])).unwrap().1);
        assert!(parse(args(&["-V"])).unwrap().2);
    }

    #[test]
    fn bad_input_is_rejected_with_a_clear_message() {
        assert_eq!(
            parse(args(&["--surface", "wat"])),
            Err(ParseError::BadValue {
                flag: "--surface".into(),
                value: "wat".into()
            })
        );
        assert!(
            !parse(args(&[])).unwrap().0.tool_annotations,
            "annotations stay off by default, because stock publishes none"
        );
        assert!(
            parse(args(&["--tool-annotations"]))
                .unwrap()
                .0
                .tool_annotations,
            "--tool-annotations opts in"
        );
        assert!(
            !parse(args(&[])).unwrap().0.log_level_explicit,
            "a default log level must not look like an explicit choice, or it would beat the env"
        );
        assert!(
            parse(args(&["--log-level", "debug"]))
                .unwrap()
                .0
                .log_level_explicit,
            "--log-level is an explicit choice"
        );
        assert!(
            !parse(args(&["--no-docs"])).unwrap().0.docs_enabled,
            "--no-docs must hide the docs tools"
        );
        assert!(
            parse(args(&[])).unwrap().0.docs_enabled,
            "docs are published unless someone asks otherwise"
        );
        assert_eq!(
            parse(args(&["--timeout", "0"])).unwrap().0.timeout,
            Duration::ZERO
        );
        assert_eq!(
            parse(args(&["--timeout", "abc"])),
            Err(ParseError::BadValue {
                flag: "--timeout".into(),
                value: "abc".into()
            })
        );
        assert_eq!(
            parse(args(&["--home"])),
            Err(ParseError::MissingValue("--home".into()))
        );
        assert_eq!(
            parse(args(&["--nope"])),
            Err(ParseError::Unknown("--nope".into()))
        );
        assert!(ParseError::MissingValue("--home".into())
            .to_string()
            .contains("needs a value"));
    }
}

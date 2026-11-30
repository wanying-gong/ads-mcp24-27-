//! Read local native documentation through the installed ADS MCP server.
//!
//! No vendor files or decryption keys are copied. Each query owns one short-lived
//! process; its lifetime includes handshake, tool call, shutdown and reaping.

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

use rmcp::model::{CallToolRequestParams, CallToolResult};
use rmcp::ServiceExt;
use serde_json::Value;
use tokio::process::Command;

use crate::env::{version_stamp, Env};

fn installations(env: &Env) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = env.ads_root.iter().cloned().collect();
    let profiles = env.home.join(".config/ads-mcp/installations.json");
    if let Ok(file) = std::fs::File::open(&profiles) {
        let mut bytes = Vec::new();
        if file.take(65_537).read_to_end(&mut bytes).is_ok() && bytes.len() <= 65_536 {
            if let Ok(Value::Object(entries)) = serde_json::from_slice(&bytes) {
                roots.extend(
                    entries
                        .values()
                        .filter_map(Value::as_str)
                        .map(PathBuf::from),
                );
            }
        }
    }
    if let Ok(entries) = std::fs::read_dir("/usr/local") {
        let mut installed: Vec<_> = entries.flatten().map(|entry| entry.path()).collect();
        installed.sort();
        roots.extend(installed.into_iter().filter(|root| {
            root.file_name()
                .is_some_and(|name| name.to_string_lossy().starts_with("ADS"))
        }));
    }
    roots
}

/// Resolve an exact build, never a different version merely because it is installed.
pub fn installation(env: &Env, target: Option<&str>) -> Option<PathBuf> {
    installations(env).into_iter().find(|root| {
        root.is_absolute()
            && target.is_some_and(|expected| version_stamp(root).as_deref() == Some(expected))
    })
}

fn installation_for_executable(env: &Env, executable: &Path) -> Option<PathBuf> {
    let executable = executable.canonicalize().ok()?;
    let mut roots: Vec<_> = installations(env)
        .into_iter()
        .filter_map(|root| root.canonicalize().ok())
        .filter(|root| executable.starts_with(root) && version_stamp(root).is_some())
        .collect();
    // The closest containing installation wins, independent of profile order.
    roots.sort_by_key(|root| std::cmp::Reverse(root.components().count()));
    roots.into_iter().next()
}

/// Native ADS records report a kernel number (650), not the install build (650.shp).
/// Process identity supplies the exact local installation without guessing a patch release.
pub fn installation_for_process(env: &Env, pid: u32) -> Option<PathBuf> {
    let executable = host_platform::process_executable(pid)?;
    installation_for_executable(env, &executable)
}

pub fn available(root: &Path) -> bool {
    root.join(if cfg!(windows) {
        "bin/ads-mcp.exe"
    } else {
        "bin/ads-mcp"
    })
    .is_file()
        && root.join("mcp/de/manifest.bin").is_file()
}

pub async fn call(
    root: &Path,
    home: &Path,
    tool: &str,
    arguments: serde_json::Map<String, Value>,
    timeout: Duration,
) -> Result<CallToolResult, String> {
    if !matches!(tool, "search_docs" | "get_docs") {
        return Err("The native documentation adapter accepts documentation tools only".into());
    }
    let env = Env {
        home: home.into(),
        ads_root: Some(root.into()),
        corpus_dir: None,
    };
    let mut child = Command::new(root.join(if cfg!(windows) {
        "bin/ads-mcp.exe"
    } else {
        "bin/ads-mcp"
    }))
    .envs(env.ads_runtime_env())
    .env("HOME", home)
    .env(if cfg!(windows) { "USERPROFILE" } else { "HOME" }, home)
    .current_dir(home)
    .stdin(Stdio::piped())
    .stdout(Stdio::piped())
    .stderr(Stdio::inherit())
    .kill_on_drop(true)
    .spawn()
    .map_err(|error| format!("Cannot start the installed ADS documentation server: {error}"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or("Native server stdout is unavailable")?;
    let stdin = child
        .stdin
        .take()
        .ok_or("Native server stdin is unavailable")?;
    let operation = async {
        let client = ().serve((stdout, stdin)).await.map_err(|error| error.to_string())?;
        let reply = client
            .call_tool(CallToolRequestParams::new(tool.to_owned()).with_arguments(arguments))
            .await
            .map_err(|error| error.to_string());
        let _ = client.cancel().await;
        reply
    };
    let result = if timeout.is_zero() {
        operation.await
    } else {
        tokio::time::timeout(timeout, operation)
            .await
            .map_err(|_| "The installed ADS documentation server timed out".to_owned())
            .and_then(|result| result)
    };
    // Only documentation was requested, so the native server has no ADS execution worker.
    // Explicitly reap after cancellation, timeout or protocol error.
    if tokio::time::timeout(Duration::from_secs(1), child.wait())
        .await
        .is_err()
    {
        let _ = child.kill().await;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_different_installed_build_is_not_a_match() {
        let env = Env {
            home: "/nonexistent".into(),
            ads_root: None,
            corpus_dir: None,
        };
        assert!(installation(&env, Some("deliberately-nonexistent-build")).is_none());
        assert!(installation(&env, None).is_none());
    }

    #[test]
    fn an_executable_identifies_its_exact_build_without_matching_a_kernel_number() {
        let root = std::env::temp_dir().join(format!("native-docs-build-{}", std::process::id()));
        std::fs::create_dir_all(root.join("bin")).unwrap();
        std::fs::create_dir_all(root.join("config")).unwrap();
        std::fs::write(root.join("config/de_ver.cfg"), "VERSION=650.shp\n").unwrap();
        std::fs::write(root.join("bin/gui"), b"").unwrap();
        let env = Env {
            home: "/nonexistent".into(),
            ads_root: Some(root.clone()),
            corpus_dir: None,
        };
        assert!(
            installation(&env, Some("650")).is_none(),
            "a kernel number is not an exact build"
        );
        assert_eq!(
            installation_for_executable(&env, &root.join("bin/gui")),
            Some(root.canonicalize().unwrap())
        );
        assert!(installation_for_executable(&env, Path::new("/proc/self/exe")).is_none());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn a_hung_native_documentation_process_is_killed_and_reaped() {
        use std::os::unix::fs::PermissionsExt;
        let root = std::env::temp_dir().join(format!("native-docs-timeout-{}", std::process::id()));
        std::fs::create_dir_all(root.join("bin")).unwrap();
        let binary = root.join(if cfg!(windows) {
            "bin/ads-mcp.exe"
        } else {
            "bin/ads-mcp"
        });
        let pid_file = root.join("pid");
        std::fs::write(
            &binary,
            format!(
                "#!/bin/sh\necho $$ > '{}'\nexec sleep 30\n",
                pid_file.display()
            ),
        )
        .unwrap();
        std::fs::set_permissions(&binary, std::fs::Permissions::from_mode(0o700)).unwrap();
        let reply = call(
            &root,
            &root,
            "get_docs",
            serde_json::Map::new(),
            Duration::from_millis(100),
        )
        .await;
        assert!(reply.unwrap_err().contains("timed out"));
        let pid: i32 = std::fs::read_to_string(pid_file)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        assert_eq!(
            unsafe { libc::kill(pid, 0) },
            -1,
            "the owned native process must be reaped"
        );
        std::fs::remove_dir_all(root).unwrap();
    }
}

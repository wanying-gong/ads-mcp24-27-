#![cfg(unix)]
//! A terminated front-end must not leave its Python worker behind.
//!
//! The worker holds the rpyc connection into the user's ADS session and, in local mode, a license
//! seat — so an orphan is not a tidy-up problem, it is a session that stays pinned to a dead
//! front-end. `kill_on_drop` cannot help when the process dies from a signal (no destructor runs),
//! and the obvious fix — asking the bridge to abandon the worker — needs the bridge mutex, which is
//! held by exactly the long `execute_python` that is in flight when a client goes away. These tests
//! pin the design that actually works: the front-end signals the process group it created itself.

use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};

const BIN: &str = env!("CARGO_BIN_EXE_ads-mcp-classic");

/// A worker that starts, answers the hello, then emulates a long ADS call: it never returns,
/// ignores SIGTERM/SIGINT and ignores stdin EOF — so nothing but a signal to its *process group*
/// can end it.
const BUSY_WORKER: &str = r#"
import json, os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)
with open(os.environ["ADS_MCP_TEST_PIDFILE"], "w") as f:
    f.write(str(os.getpid()))
sys.stdout.write(json.dumps({"id": 0, "ok": True, "hello": True}) + "\n")
sys.stdout.flush()
for line in sys.stdin:
    try:
        req = json.loads(line)
    except Exception:
        continue
    method = req.get("method")
    if method == "shutdown":
        break
    if method == "execute":
        while True:
            time.sleep(0.2)
    sys.stdout.write(json.dumps({
        "id": req.get("id"), "ok": True, "success": True,
        "stdout": "fake\n", "stderr": "", "transport_error": "",
    }) + "\n")
    sys.stdout.flush()
"#;

struct Fixture {
    dir: PathBuf,
    server: Child,
    stdin: ChildStdin,
    lines: tokio::io::Lines<BufReader<ChildStdout>>,
}

impl Fixture {
    async fn start() -> Self {
        let dir = std::env::temp_dir().join(format!(
            "ads-mcp-teardown-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.subsec_nanos())
                .unwrap_or(1)
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let script = dir.join("busy_worker.py");
        std::fs::write(&script, BUSY_WORKER).unwrap();

        let mut cmd = Command::new(BIN);
        cmd.arg("--no-docs")
            .env("ADS_MCP_CLASSIC_LOG", "error")
            .env("_ADS_MCP_WORKER_SCRIPT", &script)
            .env("ADS_MCP_TEST_PIDFILE", dir.join("worker.pid"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        let mut server = cmd.spawn().expect("server spawns");
        let stdin = server.stdin.take().unwrap();
        let stdout = server.stdout.take().unwrap();
        let mut fx = Self {
            dir,
            server,
            stdin,
            lines: BufReader::new(stdout).lines(),
        };
        fx.send(&json!({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": { "name": "teardown-test", "version": "1" }
            }
        }))
        .await;
        fx.read_line().await.expect("initialize answered");
        fx.send(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}))
            .await;
        fx
    }

    async fn send(&mut self, value: &Value) {
        self.stdin
            .write_all(value.to_string().as_bytes())
            .await
            .unwrap();
        self.stdin.write_all(b"\n").await.unwrap();
        self.stdin.flush().await.unwrap();
    }

    async fn read_line(&mut self) -> Option<String> {
        tokio::time::timeout(Duration::from_secs(20), self.lines.next_line())
            .await
            .ok()?
            .ok()?
    }

    fn pidfile(&self) -> PathBuf {
        self.dir.join("worker.pid")
    }

    async fn shutdown(self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

/// Read field 5 of `/proc/<pid>/stat` (the process group id), skipping the parenthesised comm.
fn pgid_of(pid: u32) -> Option<u32> {
    let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let rest = stat.rsplit_once(") ")?.1;
    rest.split_whitespace().nth(2)?.parse().ok()
}

fn alive(pid: u32) -> bool {
    Path::new(&format!("/proc/{pid}")).exists()
}

async fn send_signal(pid: u32, name: &str) {
    // `kill` rather than libc: the workspace keeps its dependency set pinned and small.
    let status = Command::new("kill")
        .arg(format!("-{name}"))
        .arg(pid.to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .await
        .expect("kill helper runs");
    assert!(status.success(), "kill -{name} {pid} failed");
}

async fn wait_for_worker_pid(fx: &Fixture) -> u32 {
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        if let Ok(s) = std::fs::read_to_string(fx.pidfile()) {
            if let Ok(pid) = s.trim().parse::<u32>() {
                if alive(pid) {
                    return pid;
                }
            }
        }
        assert!(Instant::now() < deadline, "the worker never started");
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

/// The scenario that actually produces orphans: a client fires a long `execute_python`, then the
/// front-end is terminated while that call — and therefore the bridge mutex — is still in flight.
#[tokio::test]
async fn terminating_the_server_while_a_call_is_in_flight_reaps_the_worker() {
    let mut fx = Fixture::start().await;
    fx.send(&json!({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": { "name": "start_local_session", "arguments": {} }
    }))
    .await;
    fx.read_line().await.expect("start_local_session answered");

    // A call that never returns: the front-end sits inside `WorkerHandle::request` holding the
    // worker mutex for the rest of its life.
    fx.send(&json!({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": { "name": "execute_python", "arguments": { "code": "run_sim()" } }
    }))
    .await;

    let worker = wait_for_worker_pid(&fx).await;
    // The whole teardown depends on the worker leading its own group.
    assert_eq!(
        pgid_of(worker),
        Some(worker),
        "the worker must lead its own process group, or a group signal cannot reach it"
    );

    let server_pid = fx.server.id().expect("server pid");
    send_signal(server_pid, "TERM").await;

    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        match fx.server.try_wait().expect("try_wait") {
            Some(status) => {
                assert!(status.success(), "a signalled exit is orderly: {status:?}");
                break;
            }
            None => {
                assert!(
                    Instant::now() < deadline,
                    "the server never exited after SIGTERM (it hangs on teardown)"
                );
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        }
    }

    let deadline = Instant::now() + Duration::from_secs(15);
    while alive(worker) && Instant::now() < deadline {
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(
        !alive(worker),
        "worker {worker} outlived the front-end that owned it (it ignores SIGTERM/SIGINT and \
         stdin EOF, so only the group teardown can end it)"
    );
    fx.shutdown().await;
}

/// SIGHUP is how a terminal goes away; the same promise applies.
#[tokio::test]
async fn hangup_also_reaps_the_worker() {
    let mut fx = Fixture::start().await;
    fx.send(&json!({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": { "name": "start_local_session", "arguments": {} }
    }))
    .await;
    fx.read_line()
        .await
        .expect("attached before we hang a call");
    fx.send(&json!({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": { "name": "execute_python", "arguments": { "code": "run_sim()" } }
    }))
    .await;
    let worker = wait_for_worker_pid(&fx).await;
    send_signal(fx.server.id().unwrap(), "HUP").await;
    let _ = tokio::time::timeout(Duration::from_secs(30), fx.server.wait())
        .await
        .expect("the server exits on SIGHUP");
    let deadline = Instant::now() + Duration::from_secs(15);
    while alive(worker) && Instant::now() < deadline {
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(!alive(worker), "worker {worker} survived SIGHUP");
    fx.shutdown().await;
}

/// Normal end of session must also leave nothing behind — and must still answer the last request.
#[tokio::test]
async fn closing_stdin_ends_the_session_and_the_worker() {
    let mut fx = Fixture::start().await;
    fx.send(&json!({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": { "name": "start_local_session", "arguments": {} }
    }))
    .await;
    let reply = fx.read_line().await.expect("answered before stdin closes");
    assert!(reply.contains("\"result\""), "{reply}");
    let pidfile = fx.pidfile();
    let dir = fx.dir.clone();
    drop(fx.stdin); // EOF, like a host that exits
    let deadline0 = Instant::now() + Duration::from_secs(20);
    let worker = loop {
        if let Ok(s) = std::fs::read_to_string(&pidfile) {
            if let Ok(pid) = s.trim().parse::<u32>() {
                break pid;
            }
        }
        assert!(Instant::now() < deadline0, "the worker never started");
        tokio::time::sleep(Duration::from_millis(50)).await;
    };
    let _ = tokio::time::timeout(Duration::from_secs(30), fx.server.wait())
        .await
        .expect("the server exits when stdin closes");
    let deadline = Instant::now() + Duration::from_secs(10);
    while alive(worker) && Instant::now() < deadline {
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(!alive(worker), "worker {worker} survived stdin EOF");
    let _ = std::fs::remove_dir_all(&dir);
}

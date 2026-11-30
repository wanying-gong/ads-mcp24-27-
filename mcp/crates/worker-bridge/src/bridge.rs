//! Spawn and supervise the Python worker that owns the rpyc connection.
//!
//! Why a subprocess at all (same reasons as Keysight, see
//! `docs/DEVELOPMENT.md` §1): the rpyc connection and the REPL
//! namespace must live in one long-lived Python process, so
//! `connect_session` and `execute_python` have to reach the same worker. That
//! also keeps crypto/networking (TLS-PSK, rpyc) out of the front-end entirely.
//!
//! Lifetimes we guarantee:
//! * `kill_on_drop` — dropping the bridge never orphans a Python process;
//! * a timed-out request kills the worker, because its late reply would
//!   desynchronise request/response pairing (documented, tested).

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use ads_protocol::errors::Error;
use ads_protocol::wire::{WorkerRequest, WorkerResponse};
use tokio::io::BufReader;
use tokio::process::{Child, ChildStdin, ChildStdout, Command};

use crate::framing::Framed;

/// Signal only the process group created for our worker. A direct syscall avoids
/// depending on PATH or spawning a helper during runtime shutdown.
#[cfg(unix)]
async fn signal_worker_group(pid: u32, signal: &str) -> bool {
    if pid <= 1 || pid > i32::MAX as u32 {
        return false;
    }
    let signal = match signal {
        "TERM" => libc::SIGTERM,
        "KILL" => libc::SIGKILL,
        _ => return false,
    };
    // SAFETY: a positive, checked group id is negated; kill does not dereference pointers.
    unsafe { libc::kill(-(pid as i32), signal) == 0 }
}

#[cfg(windows)]
async fn signal_worker_group(pid: u32, _signal: &str) -> bool {
    host_platform::kill_worker(pid)
}

/// Tear down a worker process group from the outside: SIGTERM the group, give it two seconds to
/// behave, then SIGKILL it.
///
/// This exists for the shutdown path in `main`, which must not take the bridge mutex — the request
/// in flight when a client disappears is typically a long `execute_python`, and that call is exactly
/// what holds the lock. Measured with a worker that ignores SIGTERM, SIGINT and stdin EOF: without
/// this the worker survived its owner and kept the ADS session (and, in local mode, a license seat)
/// attached to a dead front-end.
pub async fn terminate_group(pgid: u32) {
    if pgid <= 1 {
        return; // 0 = no worker; never signal a whole-system or group-0 target
    }
    if signal_worker_group(pgid, "TERM").await
        && wait_for_group_exit(pgid, Duration::from_secs(2)).await
    {
        tracing::debug!(pgid, "worker group exited after SIGTERM");
        return;
    }
    tracing::debug!(pgid, "escalating to SIGKILL for the worker group");
    let _ = signal_worker_group(pgid, "KILL").await;
    if !wait_for_group_exit(pgid, Duration::from_secs(1)).await {
        tracing::warn!(pgid, "worker group is still present after SIGKILL");
    }
}

/// Poll until no process reports this group id, or the budget runs out.
async fn wait_for_group_exit(pgid: u32, budget: Duration) -> bool {
    const POLL: Duration = Duration::from_millis(50);
    let deadline = Instant::now() + budget;
    loop {
        if !group_has_members(pgid) {
            return true;
        }
        if Instant::now() >= deadline {
            return !group_has_members(pgid);
        }
        tokio::time::sleep(POLL).await;
    }
}

/// Is any process still in this process group?
///
/// A `/proc/<pgid>` check alone is not enough: the leader can be reaped while its children linger,
/// and those children are the whole reason the worker leads its own group.
#[cfg(unix)]
fn group_has_members(pgid: u32) -> bool {
    let Ok(entries) = std::fs::read_dir("/proc") else {
        // No /proc (or it went away): assume members so we escalate rather than exit early. Better
        // to send one extra SIGKILL than to orphan an ADS helper.
        return true;
    };
    entries
        .filter_map(Result::ok)
        .filter(|e| {
            e.file_name()
                .to_string_lossy()
                .chars()
                .all(|c| c.is_ascii_digit())
        })
        .any(|e| {
            std::fs::read_to_string(format!("/proc/{}/stat", e.file_name().to_string_lossy()))
                .ok()
                .and_then(|stat| {
                    // The comm field is parenthesised and may contain spaces, so parse after it.
                    let rest = stat.rsplit_once(") ")?.1;
                    let fields: Vec<_> = rest.split_whitespace().collect();
                    if matches!(fields.first().copied(), Some("Z" | "X")) {
                        return None;
                    }
                    fields.get(2).and_then(|s| s.parse::<u32>().ok())
                })
                == Some(pgid)
        })
}

#[cfg(windows)]
fn group_has_members(_pgid: u32) -> bool {
    false
}

/// How to launch a worker.
#[derive(Debug, Clone)]
pub struct WorkerConfig {
    /// Interpreter to run (an ADS-bundled python is preferred: it ships `rpyc`).
    pub python: PathBuf,
    /// Optional native environment wrapper, invoked directly without a shell.
    pub launcher: Option<PathBuf>,
    pub launcher_args: Vec<String>,
    /// Remove inherited runtime overrides before applying extra_env.
    pub remove_env: Vec<String>,
    /// Worker script implementing the JSON-lines protocol.
    pub script: PathBuf,
    /// Extra environment for the child (in addition to our own environment).
    pub extra_env: Vec<(String, String)>,
    /// Directory to run the worker in. `None` (the default, and what stock
    /// `ads-mcp` does) inherits our own cwd.
    ///
    /// This exists because ADS writes `de_sim.cfg` / `hpeesofsim.cfg` into the
    /// *current* directory of whatever process touches the design environment. With
    /// the stock behaviour, a verification run started from the repository root
    /// litters the repository with ADS droppings — and, worse, the next ADS run from
    /// that same directory reads the leftovers of the previous one, so gates start
    /// contaminating each other. Setting this lets a harness send the droppings to a
    /// scratch directory without changing protocol-visible behaviour.
    pub worker_cwd: Option<PathBuf>,
    /// Per-request deadline.
    pub timeout: Duration,
    /// Optional response-frame budget; separate from the execution deadline.
    pub max_response_bytes: Option<usize>,
}

impl WorkerConfig {
    pub fn new(python: impl Into<PathBuf>, script: impl Into<PathBuf>, timeout: Duration) -> Self {
        Self {
            python: python.into(),
            launcher: None,
            launcher_args: Vec::new(),
            remove_env: Vec::new(),
            script: script.into(),
            extra_env: Vec::new(),
            worker_cwd: None,
            timeout,
            max_response_bytes: Some(crate::framing::MAX_LINE_BYTES),
        }
    }
}

/// A live (or not yet started) worker.
pub struct WorkerBridge {
    cfg: WorkerConfig,
    child: Option<Child>,
    framed: Option<Framed<BufReader<ChildStdout>, ChildStdin>>,
    /// The worker's pid, which is also its process-group id (`process_group(0)`), mirrored out
    /// here so `main` can tear the tree down **without taking the bridge mutex**. Tearing down
    /// cannot wait for that mutex: the request in flight when the client disappears is usually a
    /// long `execute_python`, and it is precisely that call which holds the lock.
    pgid: Arc<AtomicU32>,
}

impl Drop for WorkerBridge {
    fn drop(&mut self) {
        let group = self.pgid.swap(0, Ordering::Relaxed);
        if group > 1 && group <= i32::MAX as u32 {
            #[cfg(windows)]
            host_platform::kill_worker(group);
            // SAFETY: this is the process group created for this owned child.
            #[cfg(unix)]
            unsafe {
                libc::kill(-(group as i32), libc::SIGKILL);
            }
        }
    }
}

impl WorkerBridge {
    pub fn new(cfg: WorkerConfig) -> Self {
        Self {
            cfg,
            child: None,
            framed: None,
            pgid: Arc::new(AtomicU32::new(0)),
        }
    }

    /// Handle for the current worker's process group (0 when no worker is running).
    pub fn pgid_handle(&self) -> Arc<AtomicU32> {
        Arc::clone(&self.pgid)
    }

    pub fn is_running(&self) -> bool {
        self.framed.is_some()
    }

    pub fn pid(&self) -> Option<u32> {
        self.child.as_ref().and_then(|c| c.id())
    }

    pub fn config(&self) -> &WorkerConfig {
        &self.cfg
    }

    /// Make sure a worker exists and has sent its hello line.
    ///
    /// Waiting for the hello turns "the worker cannot import rpyc" into an
    /// immediate, explainable failure instead of a timeout on the first request.
    pub async fn ensure_running(&mut self) -> Result<(), Error> {
        if self.is_running() {
            return Ok(());
        }
        if !self.cfg.script.is_file() {
            return Err(Error::Protocol(format!(
                "worker script not found: {}",
                self.cfg.script.display()
            )));
        }

        tracing::info!(python = %self.cfg.python.display(), script = %self.cfg.script.display(), "Spawning Python worker");
        let mut cmd = if let Some(launcher) = &self.cfg.launcher {
            let mut command = Command::new(launcher);
            command.args(&self.cfg.launcher_args).arg(&self.cfg.python);
            command
        } else {
            Command::new(&self.cfg.python)
        };
        for key in &self.cfg.remove_env {
            cmd.env_remove(key);
        }
        #[cfg(unix)]
        cmd.arg(&self.cfg.script);
        #[cfg(windows)]
        cmd.args(["-c", "import sys,runpy; sys.stdin.buffer.read(1); p=sys.argv[1]; sys.path.insert(0,__import__('os').path.dirname(p)); sys.argv=sys.argv[1:]; runpy.run_path(p,run_name='__main__')"]).arg(&self.cfg.script);
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            // Inherit stderr: worker tracebacks belong in our log channel, and
            // stdout is reserved for the protocol.
            .stderr(Stdio::inherit())
            .kill_on_drop(true);
        // Own process group, so "kill the worker" can mean "kill the worker and everything it
        // started". In local mode `keysight.ads.de` spawns helpers, and neither `kill_on_drop` nor
        // `Child::start_kill` reaches them — they only ever signal the direct child — so a front-end
        // that was terminated left ADS helpers alive and holding a license seat.
        #[cfg(unix)]
        cmd.process_group(0);
        for (k, v) in &self.cfg.extra_env {
            cmd.env(k, v);
        }
        // An explicitly requested worker directory that does not exist is an error,
        // not a silent fallback: quietly inheriting our cwd is exactly the condition
        // the caller was trying to avoid, so it must be loud.
        if let Some(dir) = &self.cfg.worker_cwd {
            if !dir.is_dir() {
                return Err(Error::Protocol(format!(
                    "worker cwd is not a directory: {}",
                    dir.display()
                )));
            }
            cmd.current_dir(dir);
        }
        let mut child = cmd.spawn().map_err(|e| {
            Error::Protocol(format!("cannot spawn {}: {e}", self.cfg.python.display()))
        })?;
        #[cfg(windows)]
        if let Some(pid) = child.id() {
            if let Err(error) = host_platform::register_worker(pid) {
                let _ = child.kill().await;
                return Err(Error::Protocol(format!(
                    "Cannot isolate worker in a Windows job: {error}"
                )));
            }
        }
        #[allow(unused_mut)]
        let mut stdin = child
            .stdin
            .take()
            .ok_or_else(|| Error::Protocol("failed to open worker stdin".into()))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| Error::Protocol("failed to open worker stdout".into()))?;

        #[cfg(windows)]
        {
            use tokio::io::AsyncWriteExt;
            if let Err(error) = stdin.write_all(b"\n").await {
                if let Some(pid) = child.id() {
                    host_platform::kill_worker(pid);
                }
                let _ = child.kill().await;
                return Err(Error::Protocol(format!(
                    "Cannot release worker startup gate: {error}"
                )));
            }
        }
        let mut framed = Framed::new(BufReader::new(stdout), stdin)
            .with_max_line_bytes(self.cfg.max_response_bytes);
        if let Some(pid) = child.id() {
            self.pgid.store(pid, Ordering::Relaxed);
        }
        self.child = Some(child);
        let startup_timeout = if self.cfg.timeout.is_zero() {
            Duration::from_secs(60)
        } else {
            self.cfg.timeout
        };
        let hello = tokio::time::timeout(startup_timeout, framed.read_hello())
            .await
            .map_err(|_| Error::Timeout(startup_timeout))
            .and_then(|reply| {
                reply.map_err(|e| Error::Protocol(format!("worker hello failed: {e}")))
            });
        let hello = match hello {
            Ok(hello) => hello,
            Err(error) => {
                self.terminate().await;
                return Err(error);
            }
        };
        tracing::info!(?hello, "worker ready");

        self.framed = Some(framed);
        if let Some(pid) = self.child.as_ref().and_then(|c| c.id()) {
            self.pgid.store(pid, Ordering::Relaxed);
        }
        Ok(())
    }

    fn request_timeout(&self, req: &WorkerRequest) -> Duration {
        if matches!(req, WorkerRequest::StartLocal) && self.cfg.timeout.is_zero() {
            Duration::from_secs(60)
        } else {
            self.cfg.timeout
        }
    }

    /// Initialization is bounded even when long-running user execution is unlimited.
    pub async fn request(&mut self, req: &WorkerRequest) -> Result<WorkerResponse, Error> {
        self.ensure_running().await?;
        let deadline = self.request_timeout(req);
        let framed = self.framed.as_mut().ok_or(Error::NoWorker)?;
        let response = if deadline.is_zero() {
            Ok(framed.request(req).await)
        } else {
            tokio::time::timeout(deadline, framed.request(req)).await
        };
        match response {
            Ok(Ok(resp)) => Ok(resp),
            Ok(Err(e)) => {
                // Stream broken or worker died: do not reuse it.
                let status = self.terminate().await;
                Err(match e {
                    crate::framing::FramingError::Eof => Error::WorkerExited(status),
                    other => Error::Protocol(other.to_string()),
                })
            }
            Err(_) => {
                // A late reply for this request would be read as the answer to the
                // *next* one, so the worker is no longer trustworthy. REPL state is
                // lost with it — the caller must tell the model that.
                tracing::warn!(timeout = ?deadline, "worker did not answer; killing it");
                self.terminate().await;
                Err(Error::Timeout(deadline))
            }
        }
    }

    /// Ask the worker to disconnect and exit, then reap it.
    pub async fn shutdown(&mut self) {
        // Best effort: a wedged worker will not answer this.
        if let Some(framed) = self.framed.as_mut() {
            let _ = tokio::time::timeout(
                Duration::from_secs(5),
                framed.request(&WorkerRequest::Shutdown),
            )
            .await;
        }
        self.terminate().await;
    }

    /// Let a finite-job worker release native SDK resources through normal interpreter exit.
    /// Returns false if the worker did not acknowledge shutdown and exit cleanly.
    /// Remaining owned helpers are still reaped before this method returns.
    pub async fn finish(&mut self) -> bool {
        let acknowledged = if let Some(framed) = self.framed.as_mut() {
            matches!(tokio::time::timeout(Duration::from_secs(5), framed.request(&WorkerRequest::Shutdown)).await, Ok(Ok(reply)) if reply.success)
        } else {
            false
        };
        self.framed = None;
        let exited = if let Some(child) = self.child.as_mut() {
            matches!(tokio::time::timeout(Duration::from_secs(5), child.wait()).await, Ok(Ok(status)) if status.success())
        } else {
            false
        };
        if exited {
            self.child = None;
            let group = self.pgid.swap(0, Ordering::Relaxed);
            terminate_group(group).await;
        } else {
            self.terminate().await;
        }
        acknowledged && exited
    }

    /// Drop the worker without asking politely — used when the session died and
    /// we want a clean slate (counterpart of `recover_lost_worker`).
    pub async fn abandon(&mut self) {
        self.terminate().await;
    }

    /// Kill the child and forget the stream so the next call respawns.
    /// Returns the exit status when we managed to reap the process.
    async fn terminate(&mut self) -> Option<i32> {
        self.framed = None;
        let mut child = self.child.take()?;
        let pid = child.id();
        tracing::debug!(?pid, "terminating worker");
        // Polite first, to the whole group: the worker is usually blocked inside an ADS call, and
        // its helpers need the chance to shut down rather than being orphaned.
        if let Some(pid) = pid {
            if signal_worker_group(pid, "TERM").await {
                let status = tokio::time::timeout(Duration::from_secs(2), child.wait()).await;
                if !wait_for_group_exit(pid, Duration::from_millis(200)).await {
                    let _ = signal_worker_group(pid, "KILL").await;
                    let _ = wait_for_group_exit(pid, Duration::from_secs(1)).await;
                }
                if let Ok(Ok(status)) = status {
                    self.pgid.store(0, Ordering::Relaxed);
                    tracing::info!(?status, "worker exited after SIGTERM");
                    return status.code();
                }
                tracing::debug!("worker group ignored SIGTERM; escalating");
            }
        }
        let _ = child.start_kill();
        if let Some(pid) = pid {
            tracing::debug!(pid, "escalating to SIGKILL for the worker group");
            let _ = signal_worker_group(pid, "KILL").await;
        }
        self.pgid.store(0, Ordering::Relaxed);
        match tokio::time::timeout(Duration::from_secs(5), child.wait()).await {
            Ok(Ok(status)) => {
                tracing::info!(?status, "worker exited");
                status.code()
            }
            Ok(Err(e)) => {
                tracing::warn!(error = %e, "waiting for worker failed");
                None
            }
            Err(_) => {
                tracing::warn!("worker did not exit within 5 s of SIGKILL");
                None
            }
        }
    }
}

/// Which interpreter to use for a given ADS install.
///
/// `$ADS_MCP_PYTHON` is authoritative, including an invalid path. Otherwise prefer the
/// bundled `<root>/tools/python/bin/python3`, then `<root>/.tools/bin/python3`.
pub fn resolve_python(ads_root: Option<&Path>, env_python: Option<&str>) -> Option<PathBuf> {
    if let Some(p) = env_python {
        return Some(PathBuf::from(p));
    }
    if let Some(runtime) = std::env::var_os("ADS_MCP_RUNTIME") {
        return Some(PathBuf::from(runtime).join(if cfg!(windows) {
            "python/python.exe"
        } else {
            "python/bin/python3"
        }));
    }
    let root = ads_root?;
    let paths: &[&str] = if cfg!(windows) {
        &[
            "tools/python/python.exe",
            "tools/python/bin/python.exe",
            ".tools/python/python.exe",
            ".tools/bin/python.exe",
            "python/python.exe",
        ]
    } else {
        &["tools/python/bin/python3", ".tools/bin/python3"]
    };
    paths
        .iter()
        .map(|relative| root.join(relative))
        .into_iter()
        .find(|p| p.is_file())
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::io::Write;

    /// A fake worker as `python3 -c` source: hello, then echo-style replies.
    /// `__die__` exits without answering, `__hang__` sleeps past any timeout.
    const FAKE_WORKER: &str = r#"
import json, os, sys, time
out = sys.stdout
out.write(json.dumps({"id": 0, "ok": True, "pid": os.getpid()}) + "\n"); out.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    rid, m = req.get("id"), req.get("method")
    if m == "execute":
        code = req.get("code", "")
        if code == "__die__":
            os._exit(3)
        if code == "__hang__":
            time.sleep(30)
        resp = {"id": rid, "ok": True, "success": True, "stdout": "out:" + code, "stderr": ""}
    elif m == "connect":
        resp = {"id": rid, "ok": True} if req.get("port") else {"id": rid, "ok": False, "error": "'port' is required"}
    elif m == "disconnect":
        resp = {"id": rid, "ok": True}
    elif m == "start_local":
        resp = {"id": rid, "ok": True}
    elif m == "workspace_summary":
        resp = {"id": rid, "ok": True, "success": True, "result": {"libraries": []}, "stdout": "", "stderr": ""}
    elif m == "shutdown":
        out.write(json.dumps({"id": rid, "ok": True}) + "\n"); out.flush()
        break
    else:
        resp = {"id": rid, "ok": False, "error": "Unknown method: %s" % m}
    out.write(json.dumps(resp) + "\n"); out.flush()
"#;

    fn python3() -> PathBuf {
        for cand in ["/usr/bin/python3", "/usr/local/bin/python3", "/bin/python3"] {
            if Path::new(cand).is_file() {
                return PathBuf::from(cand);
            }
        }
        panic!("python3 is required for bridge tests")
    }

    struct Fixture {
        bridge: WorkerBridge,
        dir: PathBuf,
    }

    impl Fixture {
        fn with(timeout: Duration, source: &str) -> Self {
            Self::with_cwd(timeout, source, None)
        }
        fn with_cwd(timeout: Duration, source: &str, worker_cwd: Option<PathBuf>) -> Self {
            let dir = std::env::temp_dir().join(format!(
                "ads-mcp-worker-test-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.subsec_nanos())
                    .unwrap_or(1)
            ));
            std::fs::create_dir_all(&dir).unwrap();
            let script = dir.join("worker.py");
            let mut f = std::fs::File::create(&script).unwrap();
            f.write_all(source.as_bytes()).unwrap();
            drop(f);
            let mut cfg = WorkerConfig::new(python3(), script, timeout);
            cfg.worker_cwd = worker_cwd;
            Self {
                bridge: WorkerBridge::new(cfg),
                dir,
            }
        }
        async fn finish(mut self) {
            self.bridge.abandon().await;
            let _ = std::fs::remove_dir_all(&self.dir);
        }
    }

    #[tokio::test]
    async fn spawn_hello_and_requests_share_one_process() {
        let mut fx = Fixture::with(Duration::from_secs(10), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        assert!(fx.bridge.is_running());
        let pid = fx.bridge.pid().expect("child has a pid");
        let r = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "print(1)".into(),
            })
            .await
            .unwrap();
        assert!(r.success);
        assert_eq!(r.stdout, "out:print(1)");
        let r2 = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "print(2)".into(),
            })
            .await
            .unwrap();
        assert_eq!(r2.stdout, "out:print(2)");
        assert_eq!(
            fx.bridge.pid(),
            Some(pid),
            "same worker across calls — that is the whole point"
        );
        fx.finish().await;
    }

    #[tokio::test]
    async fn ensure_is_idempotent() {
        let mut fx = Fixture::with(Duration::from_secs(10), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        let pid = fx.bridge.pid();
        fx.bridge.ensure_running().await.unwrap();
        assert_eq!(fx.bridge.pid(), pid, "must not spawn a second worker");
        fx.finish().await;
    }

    #[tokio::test]
    async fn silent_worker_death_becomes_worker_exited() {
        let mut fx = Fixture::with(Duration::from_secs(10), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        let err = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "__die__".into(),
            })
            .await
            .unwrap_err();
        assert!(matches!(err, Error::WorkerExited(_)), "{err:?}");
        assert!(!fx.bridge.is_running(), "dead worker must not be reused");
        fx.finish().await;
    }

    #[tokio::test]
    async fn stalled_local_initialization_is_bounded_and_discards_worker() {
        let source = FAKE_WORKER.replace(
            "elif m == \"start_local\":",
            "elif m == \"start_local\":\n        time.sleep(30)",
        );
        let mut fx = Fixture::with(Duration::ZERO, &source);
        assert_eq!(
            fx.bridge.request_timeout(&WorkerRequest::StartLocal),
            Duration::from_secs(60)
        );
        assert_eq!(
            fx.bridge.request_timeout(&WorkerRequest::Execute {
                code: "long simulation".into()
            }),
            Duration::ZERO
        );
        fx.bridge.ensure_running().await.unwrap();
        fx.bridge.cfg.timeout = Duration::from_millis(100);
        let error = fx
            .bridge
            .request(&WorkerRequest::StartLocal)
            .await
            .unwrap_err();
        assert!(matches!(error, Error::Timeout(_)));
        assert!(!fx.bridge.is_running());
        fx.finish().await;
    }

    #[tokio::test]
    async fn timeout_kills_worker_and_reports_timeout() {
        let mut fx = Fixture::with(Duration::from_millis(400), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        let err = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "__hang__".into(),
            })
            .await
            .unwrap_err();
        assert!(matches!(err, Error::Timeout(_)), "{err:?}");
        assert!(
            !fx.bridge.is_running(),
            "a timed-out worker must be discarded, not reused"
        );
        fx.finish().await;
    }

    #[tokio::test]
    async fn cleanup_reaps_helpers_even_when_the_worker_exits_on_term() {
        let source = r#"
import json, os, subprocess, sys, time
helper = subprocess.Popen([sys.executable, '-c',
    "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)"],
    stdout=subprocess.PIPE)
helper.stdout.readline()
with open(os.environ['HELPER_PIDFILE'], 'w') as file:
    file.write(str(helper.pid))
print(json.dumps({'id': 0, 'ok': True, 'pid': os.getpid()}), flush=True)
for line in sys.stdin:
    time.sleep(30)
"#;
        for drop_only in [false, true] {
            let mut fixture = Fixture::with(Duration::from_millis(500), source);
            let pidfile = fixture.dir.join("helper.pid");
            fixture
                .bridge
                .cfg
                .extra_env
                .push(("HELPER_PIDFILE".into(), pidfile.display().to_string()));
            fixture.bridge.ensure_running().await.unwrap();
            let helper: u32 = std::fs::read_to_string(pidfile).unwrap().parse().unwrap();
            let group = fixture.bridge.pid().unwrap();
            if !drop_only {
                fixture.bridge.abandon().await;
            }
            drop(fixture.bridge);
            let _ = wait_for_group_exit(group, Duration::from_secs(1)).await;
            let running = std::fs::read_to_string(format!("/proc/{helper}/stat"))
                .ok()
                .and_then(|stat| {
                    stat.rsplit_once(") ")
                        .map(|(_, rest)| rest.starts_with('S') || rest.starts_with('R'))
                })
                .unwrap_or(false);
            if running {
                // Clean up our fixture even if the regression reappears.
                unsafe {
                    libc::kill(helper as i32, libc::SIGKILL);
                }
            }
            let _ = std::fs::remove_dir_all(&fixture.dir);
            assert!(!running, "worker exit must not leave a live helper");
        }
    }

    #[tokio::test]
    async fn unknown_method_is_an_application_error_not_a_crash() {
        let mut fx = Fixture::with(Duration::from_secs(10), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        // Shutdown then a fresh request proves respawn works after a clean exit.
        fx.bridge.shutdown().await;
        assert!(!fx.bridge.is_running());
        let r = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "again".into(),
            })
            .await
            .unwrap();
        assert_eq!(r.stdout, "out:again", "bridge must transparently respawn");
        fx.finish().await;
    }

    #[tokio::test]
    async fn missing_script_is_a_clear_error() {
        let mut b = WorkerBridge::new(WorkerConfig::new(
            python3(),
            "/nonexistent/worker.py",
            Duration::from_secs(2),
        ));
        let e = b.ensure_running().await.unwrap_err();
        assert!(e.to_string().contains("worker script not found"), "{e}");
    }

    #[tokio::test]
    async fn broken_python_binary_fails_fast() {
        let dir = std::env::temp_dir().join(format!("ads-mcp-nopy-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let script = dir.join("worker.py");
        std::fs::write(&script, "print(1)").unwrap();
        let mut b = WorkerBridge::new(WorkerConfig::new(
            "/nonexistent/python3",
            &script,
            Duration::from_secs(2),
        ));
        let e = b.ensure_running().await.unwrap_err();
        assert!(e.to_string().contains("cannot spawn"), "{e}");
        let _ = std::fs::remove_dir_all(dir);
    }

    /// Reports its own working directory so the caller can assert where we put it.
    const PWD_WORKER: &str = r#"
import json, os, sys
out = sys.stdout
out.write(json.dumps({"id": 0, "ok": True, "pid": os.getpid()}) + "\n"); out.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    rid, m = req.get("id"), req.get("method")
    if m == "execute":
        resp = {"id": rid, "ok": True, "success": True, "stdout": os.getcwd(), "stderr": ""}
    elif m == "shutdown":
        out.write(json.dumps({"id": rid, "ok": True}) + "\n"); out.flush()
        break
    else:
        resp = {"id": rid, "ok": True}
    out.write(json.dumps(resp) + "\n"); out.flush()
"#;

    fn scratch(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "ads-mcp-{}-{}-{}",
            tag,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.subsec_nanos())
                .unwrap_or(1)
        ));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    async fn cwd_of(fixture_worker: &str, cwd: Option<PathBuf>) -> String {
        let mut fx = Fixture::with_cwd(Duration::from_secs(5), fixture_worker, cwd);
        let r = fx
            .bridge
            .request(&WorkerRequest::Execute {
                code: "where am i".into(),
            })
            .await
            .unwrap();
        let got = r.stdout;
        fx.finish().await;
        got
    }

    #[tokio::test]
    async fn a_worker_can_be_parked_in_another_directory() {
        let target = scratch("cwd-target");
        let got = cwd_of(PWD_WORKER, Some(target.clone())).await;
        assert_eq!(
            std::fs::canonicalize(&got).unwrap(),
            std::fs::canonicalize(&target).unwrap(),
            "the worker must run in the directory the caller asked for"
        );
        let _ = std::fs::remove_dir_all(&target);
    }

    #[tokio::test]
    async fn with_nothing_requested_the_worker_inherits_our_cwd_like_stock() {
        // Stock ads-mcp never sets a child cwd. Default must stay that way, or we
        // invent behaviour the original never had.
        let got = cwd_of(PWD_WORKER, None).await;
        assert_eq!(
            std::fs::canonicalize(&got).unwrap(),
            std::fs::canonicalize(std::env::current_dir().unwrap()).unwrap(),
            "with worker_cwd unset the worker must inherit our cwd"
        );
    }

    #[tokio::test]
    async fn a_missing_worker_cwd_is_an_error_not_a_silent_fallback() {
        let dir = scratch("cwd-missing");
        let script = dir.join("worker.py");
        std::fs::write(&script, "print(1)").unwrap();
        let mut cfg = WorkerConfig::new(python3(), &script, Duration::from_secs(2));
        cfg.worker_cwd = Some(dir.join("does-not-exist"));
        let mut b = WorkerBridge::new(cfg);
        let e = b.ensure_running().await.unwrap_err();
        assert!(
            e.to_string().contains("worker cwd is not a directory"),
            "a bad cwd must fail loudly, not quietly inherit ours: {e}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn worker_that_cannot_import_fails_at_hello() {
        // Mirrors the real failure mode: rpyc missing in the chosen interpreter.
        let mut fx = Fixture::with(Duration::from_secs(10), "raise SystemExit('no rpyc here')");
        let e = fx.bridge.ensure_running().await.unwrap_err();
        assert!(e.to_string().contains("worker hello failed"), "{e}");
        fx.finish().await;
    }

    #[tokio::test]
    async fn dropping_bridge_kills_worker() {
        let mut fx = Fixture::with(Duration::from_secs(10), FAKE_WORKER);
        fx.bridge.ensure_running().await.unwrap();
        let pid = fx.bridge.pid().unwrap();
        drop(fx.bridge);
        for _ in 0..50 {
            if !std::path::Path::new(&format!("/proc/{pid}")).is_dir() {
                let _ = std::fs::remove_dir_all(&fx.dir);
                return;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        let _ = std::fs::remove_dir_all(&fx.dir);
        panic!("worker {pid} survived being dropped — kill_on_drop regressed");
    }

    #[test]
    fn python_resolution_prefers_env_then_bundled_layouts() {
        let dir = std::env::temp_dir().join(format!("ads-mcp-root-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("tools/python/bin")).unwrap();
        std::fs::create_dir_all(dir.join(".tools/bin")).unwrap();
        let bundled = dir.join("tools/python/bin/python3");
        std::fs::write(&bundled, b"").unwrap();
        assert_eq!(
            resolve_python(Some(&dir), None).as_deref(),
            Some(bundled.as_path())
        );

        let other = dir.join(".tools/bin/python3");
        std::fs::write(&other, b"").unwrap();
        assert_eq!(
            resolve_python(Some(&dir), None).as_deref(),
            Some(bundled.as_path()),
            "tools/python wins over .tools"
        );
        assert_eq!(
            resolve_python(Some(&dir), Some("/definitely/not/a/python")).as_deref(),
            Some(Path::new("/definitely/not/a/python")),
            "an explicit interpreter must not silently select another runtime"
        );
        assert_eq!(resolve_python(None, None), None);
        let _ = std::fs::remove_dir_all(dir);
    }
}

#[cfg(all(test, windows))]
mod windows_tests {
    use super::*;
    #[tokio::test]
    async fn a_windows_job_owns_the_worker_and_its_children() {
        let directory = std::env::temp_dir().join(format!("adsmcp-job-{}", std::process::id()));
        std::fs::create_dir_all(&directory).unwrap();
        let script = directory.join("worker.py");
        let helper_file = directory.join("helper.pid");
        std::fs::write(
            &script,
            r#"
import json, subprocess, sys, time
helper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
with open(__import__('os').environ['HELPER_PID'], 'w') as stream: stream.write(str(helper.pid))
print(json.dumps({'id':0,'ok':True}), flush=True)
for line in sys.stdin: time.sleep(120)
"#,
        )
        .unwrap();
        let mut config = WorkerConfig::new("python.exe", script, Duration::from_secs(15));
        config
            .extra_env
            .push(("HELPER_PID".into(), helper_file.display().to_string()));
        let mut bridge = WorkerBridge::new(config);
        bridge.ensure_running().await.unwrap();
        let worker = bridge.pid().unwrap();
        let helper: u32 = std::fs::read_to_string(helper_file)
            .unwrap()
            .parse()
            .unwrap();
        assert!(host_platform::process_alive(helper));
        bridge.abandon().await;
        tokio::time::sleep(Duration::from_millis(300)).await;
        assert!(!host_platform::process_alive(worker));
        assert!(!host_platform::process_alive(helper));
        std::fs::remove_dir_all(directory).unwrap();
    }
}

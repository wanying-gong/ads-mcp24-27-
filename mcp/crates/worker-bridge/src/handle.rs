//! Object-safe handle over a worker, so the server's state machine can be tested
//! without spawning Python.
//!
//! `async fn` in a trait is not dyn-compatible, so the methods return boxed
//! futures explicitly rather than pulling in `async_trait`.

use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::AtomicU32;
use std::sync::Arc;

use ads_protocol::errors::Error;
use ads_protocol::wire::{WorkerRequest, WorkerResponse};

use crate::bridge::WorkerBridge;

/// Boxed future alias kept local so this crate needs no `futures` dependency.
pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Everything the server needs from a worker.
pub trait WorkerHandle: Send {
    /// Send one request. Implementations own their lifecycle (spawn on demand).
    fn request<'a>(
        &'a mut self,
        req: &'a WorkerRequest,
    ) -> BoxFuture<'a, Result<WorkerResponse, Error>>;

    fn is_running(&self) -> bool;
    fn pid(&self) -> Option<u32>;

    /// Discard the worker without a polite shutdown (session died).
    fn abandon(&mut self) -> BoxFuture<'_, ()>;

    /// Handle to the worker's process-group id, for shutdown paths that cannot afford to take this
    /// handle's lock — see [`crate::bridge::terminate_group`]. `None` for doubles that spawn no
    /// process.
    fn pgid_handle(&self) -> Option<Arc<AtomicU32>> {
        None
    }

    /// For tests that want to inspect a double after the fact
    /// (`downcast_ref::<ScriptedWorker>()`); real workers return themselves.
    fn as_any(&self) -> &dyn std::any::Any;
}

impl WorkerHandle for WorkerBridge {
    fn request<'a>(
        &'a mut self,
        req: &'a WorkerRequest,
    ) -> BoxFuture<'a, Result<WorkerResponse, Error>> {
        Box::pin(WorkerBridge::request(self, req))
    }
    fn is_running(&self) -> bool {
        WorkerBridge::is_running(self)
    }
    fn pid(&self) -> Option<u32> {
        WorkerBridge::pid(self)
    }
    fn abandon(&mut self) -> BoxFuture<'_, ()> {
        Box::pin(WorkerBridge::abandon(self))
    }
    fn pgid_handle(&self) -> Option<Arc<AtomicU32>> {
        Some(WorkerBridge::pgid_handle(self))
    }
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// A worker that replays scripted replies — the state-machine test double.
///
/// `#[doc(hidden)]`: production code must never construct this.
#[doc(hidden)]
pub struct ScriptedWorker {
    /// `(method, canned response)` pairs, consumed in order.
    pub script: std::collections::VecDeque<(String, WorkerResponse)>,
    /// Requests we received, in order — asserted by tests.
    pub seen: Vec<WorkerRequest>,
    running: bool,
    pid: Option<u32>,
    /// Reply used when the script is exhausted.
    pub fallback: Option<WorkerResponse>,
}

#[doc(hidden)]
impl ScriptedWorker {
    pub fn new() -> Self {
        Self {
            script: Default::default(),
            seen: Vec::new(),
            running: true,
            pid: Some(4242),
            fallback: None,
        }
    }

    pub fn with_reply(mut self, method: &str, resp: WorkerResponse) -> Self {
        self.script.push_back((method.to_string(), resp));
        self
    }

    pub fn not_started(mut self) -> Self {
        self.running = false;
        self
    }

    pub fn requests(&self) -> &[WorkerRequest] {
        &self.seen
    }
}

impl Default for ScriptedWorker {
    fn default() -> Self {
        Self::new()
    }
}

impl WorkerHandle for ScriptedWorker {
    fn request<'a>(
        &'a mut self,
        req: &'a WorkerRequest,
    ) -> BoxFuture<'a, Result<WorkerResponse, Error>> {
        Box::pin(async move {
            self.seen.push(req.clone());
            let method = serde_json::to_string(req)
                .ok()
                .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
                .and_then(|v| v.get("method").and_then(|m| m.as_str()).map(str::to_string))
                .unwrap_or_default();
            if let Some(pos) = self.script.iter().position(|(m, _)| *m == method) {
                let (_, resp) = self.script.remove(pos).expect("position just found");
                return Ok(resp);
            }
            if let Some(resp) = self.fallback.clone() {
                return Ok(resp);
            }
            Err(Error::Protocol(format!(
                "ScriptedWorker has no scripted reply for '{method}'"
            )))
        })
    }

    fn is_running(&self) -> bool {
        self.running
    }

    fn pid(&self) -> Option<u32> {
        self.pid
    }

    fn abandon(&mut self) -> BoxFuture<'_, ()> {
        Box::pin(async {
            self.running = false;
            self.pid = None;
        })
    }
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

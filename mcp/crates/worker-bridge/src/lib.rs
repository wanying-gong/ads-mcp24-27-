//! Front-end ⇄ Python-worker bridge: process supervision plus the JSON-lines
//! protocol, with no ADS-specific knowledge in this crate.
//!
//! Layering: [`framing`] speaks the wire over arbitrary async streams;
//! [`bridge`] owns a child process and adds spawn/supervision/timeouts. Keeping
//! them separate is what lets the malformed-input tests run without Python.

pub mod bridge;
pub mod framing;
pub mod handle;

pub use bridge::{resolve_python, terminate_group, WorkerBridge, WorkerConfig};
pub use framing::{Framed, FramingError, MAX_LINE_BYTES};
pub use handle::{BoxFuture, WorkerHandle};

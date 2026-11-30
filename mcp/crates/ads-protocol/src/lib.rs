//! Protocol constants and types shared by the ADS MCP front-end and its Python worker.
//!
//! Rules for this crate (deliberate, see docs/DEVELOPMENT.md):
//! * **no side effects** — no I/O, no processes, no networking. Anything that
//!   touches the outside world belongs in `session-registry` / `worker-bridge` /
//!   `transport`. That keeps this crate trivially testable and lets both sides
//!   of the wire agree on one definition.
//! * Every constant here has a single source of truth shared with the Python
//!   implementation in `compat/ads_mcp_repl/`. If you change one, change both —
//!   `tests/golden/` exists to catch drift.

pub mod errors;
pub mod session;
pub mod wire;

pub use errors::{is_connection_lost, CONNECTION_LOST_MARKERS};
pub use session::{SessionRecord, PSK_IDENTITY, PSK_LENGTH, SCHEMA_VERSION};
pub use wire::{WorkerRequest, WorkerResponse};

/// Wire protocol version spoken by this front-end.
pub const PROTOCOL_VERSION: &str = "2025-06-18";

/// Server identity reported during `initialize`.
pub const SERVER_NAME: &str = "ads-mcp-classic";
pub const SERVER_VERSION: &str = env!("CARGO_PKG_VERSION");

//! Library half of the front-end.
//!
//! Split lib/bin on purpose, matching Keysight's `pydelegator_mcp` layout (one
//! lib crate with the real logic plus a thin `main.rs`): it is what lets the
//! integration tests drive the server in-process instead of spawning it.

mod arguments;
pub mod cli;
pub mod env;
pub mod native_docs;
pub mod server;
pub mod sessions;
pub mod stdio;

pub use env::Env;
pub use server::{AdsMcpServer, ServerState};

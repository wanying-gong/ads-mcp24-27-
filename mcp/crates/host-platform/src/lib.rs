//! Host operations kept separate from ADS API and MCP protocol behaviour.
use std::path::PathBuf;

#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::{kill_worker, process_alive, process_executable, register_worker};

#[cfg(not(windows))]
pub fn process_alive(pid: u32) -> bool {
    std::path::Path::new(&format!("/proc/{pid}")).is_dir()
}

#[cfg(not(windows))]
pub fn process_executable(pid: u32) -> Option<PathBuf> {
    std::fs::read_link(format!("/proc/{pid}/exe")).ok()
}

#[cfg(test)]
mod tests {
    #[test]
    fn current_process_is_identifiable_but_invalid_pid_is_not() {
        assert!(super::process_alive(std::process::id()));
        assert!(super::process_executable(std::process::id()).is_some());
        assert!(!super::process_alive(u32::MAX));
    }
}

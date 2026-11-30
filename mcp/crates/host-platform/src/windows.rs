//! A worker cannot execute ADS code until it belongs to our kill-on-close job.
//! Jobs are retained by owned handles, never recovered by an unverified numeric PID.
use std::collections::HashMap;
use std::io;
use std::os::windows::ffi::OsStringExt;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
    SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::Threading::{
    GetExitCodeProcess, OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION,
    PROCESS_SET_QUOTA, PROCESS_TERMINATE,
};

// Handles are process-wide values. Store their integer representation to make
// ownership across the shutdown thread explicit; only this type closes them.
struct OwnedHandle(usize);
impl OwnedHandle {
    fn raw(&self) -> HANDLE {
        self.0 as HANDLE
    }
}
impl Drop for OwnedHandle {
    fn drop(&mut self) {
        // SAFETY: every value comes from a successful API call and is owned once.
        unsafe {
            CloseHandle(self.raw());
        }
    }
}
fn jobs() -> &'static Mutex<HashMap<u32, OwnedHandle>> {
    static JOBS: OnceLock<Mutex<HashMap<u32, OwnedHandle>>> = OnceLock::new();
    JOBS.get_or_init(|| Mutex::new(HashMap::new()))
}
fn open(pid: u32, access: u32) -> Option<OwnedHandle> {
    // SAFETY: no pointers are supplied; the resulting handle is owned here.
    let handle = unsafe { OpenProcess(access, 0, pid) };
    (!handle.is_null()).then_some(OwnedHandle(handle as usize))
}
pub fn process_alive(pid: u32) -> bool {
    let Some(handle) = open(pid, PROCESS_QUERY_LIMITED_INFORMATION) else {
        return false;
    };
    let mut exit = 0;
    // SAFETY: live handle and writable DWORD.
    unsafe { GetExitCodeProcess(handle.raw(), &mut exit) != 0 && exit == 259 }
}
pub fn process_executable(pid: u32) -> Option<PathBuf> {
    let handle = open(pid, PROCESS_QUERY_LIMITED_INFORMATION)?;
    let mut buffer = vec![0u16; 32768];
    let mut size = buffer.len() as u32;
    // SAFETY: buffer capacity matches size, handle stays live for the call.
    if unsafe { QueryFullProcessImageNameW(handle.raw(), 0, buffer.as_mut_ptr(), &mut size) } == 0 {
        return None;
    }
    Some(std::ffi::OsString::from_wide(&buffer[..size as usize]).into())
}
pub fn register_worker(pid: u32) -> io::Result<()> {
    // SAFETY: unnamed job, default handle security, not inheritable.
    let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    let job = OwnedHandle(raw as usize);
    // SAFETY: the Windows structure is valid when zero-initialized.
    let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { std::mem::zeroed() };
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    // SAFETY: pointer and byte length describe the complete structure.
    if unsafe {
        SetInformationJobObject(
            job.raw(),
            JobObjectExtendedLimitInformation,
            &limits as *const _ as *const _,
            std::mem::size_of_val(&limits) as u32,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    let process =
        open(pid, PROCESS_SET_QUOTA | PROCESS_TERMINATE).ok_or_else(io::Error::last_os_error)?;
    // SAFETY: both handles are live. Python waits on stdin before importing ADS.
    if unsafe { AssignProcessToJobObject(job.raw(), process.raw()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    jobs()
        .lock()
        .unwrap_or_else(|poison| poison.into_inner())
        .insert(pid, job);
    Ok(())
}
pub fn kill_worker(pid: u32) -> bool {
    let job = jobs()
        .lock()
        .unwrap_or_else(|poison| poison.into_inner())
        .remove(&pid);
    if let Some(job) = job {
        // SAFETY: signal only the retained job we created for this worker.
        unsafe {
            TerminateJobObject(job.raw(), 1);
        }
        true // Closing the owned handle also enforces kill-on-close.
    } else {
        false
    }
}

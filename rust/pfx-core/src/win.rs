//! The few Win32 calls the executor needs, each in its own small `unsafe`
//! block with the invariant it relies on. This is the only module allowed
//! to use `unsafe` (workspace lint `unsafe_code = "deny"`, allowed here).
//!
//! * [`system_directory`] - GetSystemDirectoryW (`paths._system32_dir`):
//!   never %SystemRoot% / %WINDIR%, which a standard user can override.
//! * [`is_elevated`] - TokenElevation of this process.
//! * [`computer_name`] - what Python's `socket.gethostname()` returns on
//!   Windows (GetComputerNameExW, ComputerNamePhysicalDnsHostname).
//! * [`Job`] - a Job Object: the whole process tree ends with one call,
//!   also children whose parent already exited (`taskkill /T` misses those).
#![allow(unsafe_code)]

use std::os::windows::io::AsRawHandle;
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
use windows_sys::Win32::Security::{GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY};
use windows_sys::Win32::System::JobObjects::{AssignProcessToJobObject, CreateJobObjectW, TerminateJobObject};
use windows_sys::Win32::System::SystemInformation::{
    ComputerNamePhysicalDnsHostname, GetComputerNameExW, GetSystemDirectoryW,
};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

/// `paths._system32_dir()` without the environment fallback (the caller adds it).
pub fn system_directory() -> Option<String> {
    let mut buf = [0u16; 260];
    // SAFETY: buf is a valid, writable buffer of the length passed; the call
    // writes at most that many UTF-16 units and returns how many it wrote.
    let len = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
    (0 < len && len < buf.len()).then(|| String::from_utf16_lossy(&buf[..len]))
}

/// The DNS host name, as `socket.gethostname()` returns it on Windows.
pub fn computer_name() -> Option<String> {
    let mut buf = [0u16; 256];
    let mut size = buf.len() as u32;
    // SAFETY: size holds buf's length in UTF-16 units; on success the call
    // sets it to the number of units written, excluding the terminating NUL.
    let ok = unsafe { GetComputerNameExW(ComputerNamePhysicalDnsHostname, buf.as_mut_ptr(), &mut size) };
    (ok != 0 && (size as usize) < buf.len()).then(|| String::from_utf16_lossy(&buf[..size as usize]))
}

/// True when this process runs with an elevated (administrator) token.
/// Any failure counts as elevated: the callers refuse to act then.
pub fn is_elevated() -> bool {
    let mut token: HANDLE = std::ptr::null_mut();
    // SAFETY: GetCurrentProcess returns a pseudo-handle that needs no
    // closing; token receives a real handle we close below.
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
        return true;
    }
    let mut elevation = TOKEN_ELEVATION { TokenIsElevated: 0 };
    let mut returned = 0u32;
    // SAFETY: elevation is a TOKEN_ELEVATION and its exact size is passed;
    // token is the valid handle opened above.
    let ok = unsafe {
        GetTokenInformation(
            token,
            TokenElevation,
            (&mut elevation as *mut TOKEN_ELEVATION).cast(),
            std::mem::size_of::<TOKEN_ELEVATION>() as u32,
            &mut returned,
        )
    };
    // SAFETY: token is a handle this function opened and owns.
    unsafe { CloseHandle(token) };
    ok == 0 || elevation.TokenIsElevated != 0
}

/// An unnamed Job Object holding one started process and everything it starts.
pub struct Job(HANDLE);

impl Job {
    pub fn new() -> Option<Job> {
        // SAFETY: null attributes and a null name create a private, unnamed job.
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        (!handle.is_null()).then_some(Job(handle))
    }

    /// False when Windows refused (the caller then falls back to taskkill).
    pub fn assign(&self, child: &std::process::Child) -> bool {
        // SAFETY: both handles are valid for the duration of the call: the job
        // is owned by self and the process handle by `child`, borrowed here.
        unsafe { AssignProcessToJobObject(self.0, child.as_raw_handle() as HANDLE) != 0 }
    }

    /// Ends every process in the job with exit code 1 (what `taskkill /F` gives).
    pub fn terminate(&self) -> bool {
        // SAFETY: self.0 is the job handle this value owns.
        unsafe { TerminateJobObject(self.0, 1) != 0 }
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        // SAFETY: closed exactly once, here. Without KILL_ON_JOB_CLOSE this
        // does not end the processes: a program a command started on purpose
        // keeps running after a normal end, as with the Python executor.
        unsafe { CloseHandle(self.0) };
    }
}

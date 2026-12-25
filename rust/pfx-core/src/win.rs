//! The few Win32 calls the executor needs, each in its own small `unsafe`
//! block with the invariant it relies on. This is the only module allowed
//! to use `unsafe` (workspace lint `unsafe_code = "deny"`, allowed here).
//!
//! * [`system_directory`] - GetSystemDirectoryW (`paths._system32_dir`):
//!   never %SystemRoot% / %WINDIR%, which a standard user can override.
//! * [`is_elevated`] - TokenElevation of this process, or an enabled
//!   Administrators group in its token (UAC off, built-in Administrator).
//! * [`computer_name`] - what Python's `socket.gethostname()` returns on
//!   Windows (GetComputerNameExW, ComputerNamePhysicalDnsHostname).
//! * [`Job`] - a Job Object: the whole process tree ends with one call,
//!   also children whose parent already exited (`taskkill /T` misses those).
//! * [`start_suspended`] - CreateProcessW: the child gets exactly the three
//!   handles named (PROC_THREAD_ATTRIBUTE_HANDLE_LIST), whatever else pfx
//!   holds, and runs only once [`Process::resume`] is called, after the job
//!   holds it. Called by `exec.rs` only (a CI step checks).
//! * [`on_ctrl_c`] - SetConsoleCtrlHandler: Ctrl+C cancels the run (phase 2b).
//! * [`windows_directory`] - GetSystemWindowsDirectoryW (`paths._windows_dir`).
//! * [`Win32Api`] - the calls of `target_user.Win32Api` (phase 2b).
//! * [`registry_text`], [`set_registry_text`] - one text value (`install_registry.py`).
//! * [`registry_key_exists`], [`registry_multi_text`], [`power_status`], [`free_bytes`]
//!   - the pre-flight probes (`preflight.py`); None always means "cannot tell".
//! * [`process_images`] - `panel_safety.list_processes`.
//! * [`registry_raw`], [`set_registry_raw`] - any value, to put it back (`restore_point.py`).
//! * [`registry_values`], [`registry_subkeys`], [`disk_space`], [`local_drives`],
//!   [`physical_memory`], [`processor_count`] - the read-only probes of
//!   `snapshot.py` and `sysinfo.py`; None means "cannot tell".
//! * [`local_time`] - `time.localtime` (`visits.py`, `retention.py`).
//! * [`file_id`] - which file an open handle is (`os.lstat`'s st_dev and st_ino).
//! * [`final_path`], [`delete_open`] - where an open file really is, and deleting exactly it (the purge).
//! * [`create_registry_key`] - the key of the undo script hashes (`undo.py`).
//! * [`local_accounts`] - NetUserEnum on this PC (`redaction.local_account_names`).
//! * [`hold_mutex`] - `main._try_single_instance_lock`.
//! * [`create_private_dir`] - `tempfile.mkdtemp`: a folder no other account can open (`handoff.py`).
#![allow(unsafe_code)]

use std::ffi::{OsStr, OsString};
use std::io;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::os::windows::io::{AsRawHandle, BorrowedHandle, FromRawHandle, OwnedHandle};
use std::sync::OnceLock;
use windows_sys::core::{BOOL, PWSTR};
use windows_sys::Win32::Foundation::{
    CloseHandle, DuplicateHandle, GetLastError, LocalFree, DUPLICATE_SAME_ACCESS, ERROR_ACCESS_DENIED,
    ERROR_ALREADY_EXISTS, ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, ERROR_SUCCESS, FILETIME, HANDLE,
    INVALID_HANDLE_VALUE, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::NetworkManagement::NetManagement::{
    NetApiBufferFree, NetUserEnum, FILTER_NORMAL_ACCOUNT, MAX_PREFERRED_LENGTH, USER_INFO_0,
};
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW, ConvertStringSidToSidW,
    SDDL_REVISION_1,
};
use windows_sys::Win32::Security::{
    CheckTokenMembership, CreateWellKnownSid, GetTokenInformation, IsValidSid, LookupAccountNameW, LookupAccountSidW,
    TokenElevation, TokenUser, WinBuiltinAdministratorsSid, PSID, SECURITY_ATTRIBUTES, SID_NAME_USE, TOKEN_ELEVATION,
    TOKEN_QUERY, TOKEN_USER,
};
use windows_sys::Win32::Storage::FileSystem::{
    CreateDirectoryW, FileDispositionInfo, GetDiskFreeSpaceExW, GetDriveTypeW, GetFileInformationByHandle,
    GetFinalPathNameByHandleW, SetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, FILE_DISPOSITION_INFO,
};
use windows_sys::Win32::System::Console::{SetConsoleCtrlHandler, CTRL_BREAK_EVENT, CTRL_C_EVENT};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
    TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::Power::{
    GetSystemPowerStatus, SetThreadExecutionState, ES_CONTINUOUS, ES_SYSTEM_REQUIRED, SYSTEM_POWER_STATUS,
};
use windows_sys::Win32::System::Registry::{
    RegCloseKey, RegCreateKeyExW, RegDeleteValueW, RegEnumKeyExW, RegEnumValueW, RegGetValueW, RegOpenKeyExW,
    RegQueryInfoKeyW, RegSetValueExW, HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, HKEY_USERS, KEY_READ, KEY_SET_VALUE,
    REG_EXPAND_SZ, REG_OPTION_NON_VOLATILE, REG_SZ, RRF_NOEXPAND, RRF_RT_ANY, RRF_RT_REG_DWORD, RRF_RT_REG_SZ,
};
use windows_sys::Win32::System::RemoteDesktop::{
    ProcessIdToSessionId, WTSDomainName, WTSEnumerateProcessesW, WTSFreeMemory, WTSGetActiveConsoleSessionId,
    WTSQuerySessionInformationW, WTSUserName, WTS_CURRENT_SERVER_HANDLE, WTS_INFO_CLASS, WTS_PROCESS_INFOW,
};
use windows_sys::Win32::System::SystemInformation::{
    ComputerNamePhysicalDnsHostname, GetComputerNameExW, GetSystemDirectoryW, GetSystemWindowsDirectoryW,
    GlobalMemoryStatusEx, MEMORYSTATUSEX,
};
use windows_sys::Win32::System::Threading::{
    CreateMutexW, CreateProcessW, DeleteProcThreadAttributeList, GetActiveProcessorCount, GetCurrentProcess,
    GetCurrentProcessId, GetExitCodeProcess, InitializeProcThreadAttributeList, OpenMutexW, OpenProcess,
    OpenProcessToken, QueryFullProcessImageNameW, ResumeThread, TerminateProcess, UpdateProcThreadAttribute,
    WaitForSingleObject, CREATE_NO_WINDOW, CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT, EXTENDED_STARTUPINFO_PRESENT,
    INFINITE, PROCESS_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
    STARTF_USESTDHANDLES, STARTUPINFOEXW, SYNCHRONIZATION_SYNCHRONIZE,
};
use windows_sys::Win32::System::Time::{
    FileTimeToSystemTime, GetTimeZoneInformation, SystemTimeToFileTime, SystemTimeToTzSpecificLocalTime,
    TIME_ZONE_ID_INVALID,
};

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

/// `update_swap.mutex_present`: some process holds the named mutex. Opened,
/// never created, so a probe cannot be mistaken for a holder.
pub fn mutex_present(name: &str) -> bool {
    let name = wide(name);
    // SAFETY: name is NUL-terminated and outlives the call.
    let handle = unsafe { OpenMutexW(SYNCHRONIZATION_SYNCHRONIZE, 0, name.as_ptr()) };
    if handle.is_null() {
        // An elevated process's mutex can refuse this one: it exists all the same.
        // SAFETY: reads this thread's last error, set by the call above.
        return unsafe { GetLastError() } == ERROR_ACCESS_DENIED;
    }
    // SAFETY: the handle opened above, closed once.
    unsafe { CloseHandle(handle) };
    true
}

/// Creates the named mutex and holds it until this process ends; false when
/// another process has it.
pub fn hold_mutex(name: &str) -> bool {
    let name = wide(name);
    // SAFETY: name is NUL-terminated and outlives the call; no security attributes, not owned.
    let handle = unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) };
    // SAFETY: reads this thread's last error, set by the call above.
    let existed = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
    if existed && !handle.is_null() {
        // SAFETY: the handle opened above, closed once.
        unsafe { CloseHandle(handle) };
    }
    !handle.is_null() && !existed
}

/// Holds the named mutex until this process ends, beside whoever has it
/// already. False: Windows does not let this process have it.
pub fn share_mutex(name: &str) -> bool {
    let name = wide(name);
    // SAFETY: name is NUL-terminated and outlives the call; no security attributes, not owned.
    !unsafe { CreateMutexW(std::ptr::null(), 0, name.as_ptr()) }.is_null()
}

/// `batch_resume.KeepAwake`: holds off sleep for this thread, or lets go.
pub fn keep_awake(on: bool) {
    let required = if on { ES_SYSTEM_REQUIRED } else { 0 };
    // SAFETY: takes flags only. A refused call changes nothing and must not stop a batch.
    unsafe { SetThreadExecutionState(ES_CONTINUOUS | required) };
}

/// Volume serial number and file index of an open file or folder.
pub fn file_id(file: &std::fs::File) -> io::Result<(u32, u64)> {
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: file is an open handle for the whole call; info is writable.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok((info.dwVolumeSerialNumber, u64::from(info.nFileIndexHigh) << 32 | u64::from(info.nFileIndexLow)))
}

/// The real path of an open file or folder, in the form `std::fs::canonicalize` gives.
pub fn final_path(file: &std::fs::File) -> io::Result<std::path::PathBuf> {
    let mut buf = vec![0u16; 32_768]; // the longest path Windows has
                                      // SAFETY: file is an open handle; buf is writable for the length passed. 0: normalized, with a drive letter.
    let len = unsafe { GetFinalPathNameByHandleW(file.as_raw_handle(), buf.as_mut_ptr(), buf.len() as u32, 0) };
    match buf.get(..len as usize) {
        Some(path) if len > 0 => Ok(OsString::from_wide(path).into()),
        _ => Err(io::Error::last_os_error()),
    }
}

/// Deletes the open file, link or empty folder itself once its handles are
/// closed; `file` needs DELETE access. No path is looked up.
pub fn delete_open(file: &std::fs::File) -> io::Result<()> {
    let info = FILE_DISPOSITION_INFO { DeleteFile: 1 };
    // SAFETY: file is an open handle; info is a FILE_DISPOSITION_INFO of the size passed.
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle(),
            FileDispositionInfo,
            (&raw const info).cast(),
            std::mem::size_of_val(&info) as u32,
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// `time.localtime` as Python has it from the C runtime: Unix time to the
/// local wall clock, also counted in seconds from 1970. None outside the C
/// runtime's range (1970 to the start of 3001). This year's
/// summer-time rule applies to every year, as there.
pub fn local_time(unix: i64) -> Option<i64> {
    const EPOCH: i64 = 11_644_473_600; // 1601 to 1970
    if !(0..=0x7_9358_2aff).contains(&unix) {
        return None;
    }
    let ticks = ((unix + EPOCH) * 10_000_000) as u64;
    let time = FILETIME { dwLowDateTime: ticks as u32, dwHighDateTime: (ticks >> 32) as u32 };
    let (mut utc, mut local, mut out) = (Default::default(), Default::default(), FILETIME::default());
    let mut zone = Default::default();
    // SAFETY: every pointer is to a local of the type the call names; each is read only once it was written.
    let ok = unsafe {
        GetTimeZoneInformation(&mut zone) != TIME_ZONE_ID_INVALID
            && FileTimeToSystemTime(&time, &mut utc) != 0
            && SystemTimeToTzSpecificLocalTime(&zone, &utc, &mut local) != 0
            && SystemTimeToFileTime(&local, &mut out) != 0
    };
    let ticks = u64::from(out.dwHighDateTime) << 32 | u64::from(out.dwLowDateTime);
    ok.then(|| (ticks / 10_000_000) as i64 - EPOCH)
}

/// True when this process runs with an elevated (administrator) token.
/// Any failure counts as elevated: the callers refuse to act then.
pub fn is_elevated() -> bool {
    token_elevated() || is_admin().unwrap_or(true)
}

/// `elevation.is_admin`; None when it cannot be told.
/// Defence in depth (review M3): the Administrators group enabled in this
/// thread's token. A UAC-filtered token has it deny-only (false); UAC off,
/// the built-in Administrator and SYSTEM-like tokens have it enabled.
pub fn is_admin() -> Option<bool> {
    // SECURITY_MAX_SID_SIZE (68 bytes), DWORD-aligned as a SID is.
    let mut sid = [0u32; 17];
    let mut size = std::mem::size_of_val(&sid) as u32;
    // SAFETY: sid is a writable, aligned buffer of `size` bytes; no domain SID is needed for a builtin group.
    if unsafe {
        CreateWellKnownSid(WinBuiltinAdministratorsSid, std::ptr::null_mut(), sid.as_mut_ptr().cast(), &mut size)
    } == 0
    {
        return None;
    }
    let mut member: BOOL = 0;
    // SAFETY: a null token means this thread's (impersonation or primary) token; sid is the valid SID built above.
    if unsafe { CheckTokenMembership(std::ptr::null_mut(), sid.as_mut_ptr().cast(), &mut member) } == 0 {
        return None;
    }
    Some(member != 0)
}

fn token_elevated() -> bool {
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
    /// A job that ends its processes when its last handle closes without
    /// [`Drop`] (pfx killed, panic=abort): review M2. Drop clears that first.
    pub fn new() -> Option<Job> {
        // SAFETY: null attributes and a null name create a private, unnamed job.
        let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if handle.is_null() {
            return None;
        }
        let job = Job(handle);
        // Refused (rare): the job still ends the tree on a kill, as before.
        job.set_limits(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE);
        Some(job)
    }

    fn set_limits(&self, flags: u32) -> bool {
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = flags;
        // SAFETY: info is a JOBOBJECT_EXTENDED_LIMIT_INFORMATION and its exact size is passed; self.0 is our job.
        unsafe {
            SetInformationJobObject(
                self.0,
                JobObjectExtendedLimitInformation,
                (&info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            ) != 0
        }
    }

    /// Closes the handle the way a crash does: without clearing KILL_ON_JOB_CLOSE.
    #[cfg(test)]
    pub(crate) fn close_as_if_crashed(self) {
        // SAFETY: the job handle this value owns; forget() keeps Drop from closing it again.
        unsafe { CloseHandle(self.0) };
        std::mem::forget(self);
    }

    /// False when Windows refused (the caller then falls back to taskkill).
    pub fn assign(&self, child: &Process) -> bool {
        // SAFETY: both handles are valid for the duration of the call: the job
        // is owned by self and the process handle by `child`, borrowed here.
        unsafe { AssignProcessToJobObject(self.0, child.process.as_raw_handle()) != 0 }
    }

    /// Ends every process in the job with exit code 1 (what `taskkill /F` gives).
    pub fn terminate(&self) -> bool {
        // SAFETY: self.0 is the job handle this value owns.
        unsafe { TerminateJobObject(self.0, 1) != 0 }
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        // A normal end: a program a command started on purpose keeps running,
        // as with the Python executor. Only a dead pfx ends the tree.
        self.set_limits(0);
        // SAFETY: closed exactly once, here.
        unsafe { CloseHandle(self.0) };
    }
}

/// A process [`start_suspended`] started. Dropping it closes the handles;
/// the process itself goes on.
pub struct Process {
    process: OwnedHandle,
    thread: OwnedHandle,
    pid: u32,
}

impl Process {
    pub fn id(&self) -> u32 {
        self.pid
    }

    /// Lets the process run. False: it is still suspended, and must be killed.
    pub fn resume(&self) -> bool {
        // SAFETY: the main thread's handle, owned by self, with full access (from CreateProcessW).
        unsafe { ResumeThread(self.thread.as_raw_handle()) != u32::MAX }
    }

    /// The exit code, None while it runs.
    pub fn try_wait(&self) -> io::Result<Option<u32>> {
        self.wait_ms(0)
    }

    pub fn wait(&self) -> io::Result<u32> {
        self.wait_ms(INFINITE)?.ok_or_else(|| io::ErrorKind::TimedOut.into())
    }

    fn wait_ms(&self, ms: u32) -> io::Result<Option<u32>> {
        // SAFETY: the process handle self owns.
        match unsafe { WaitForSingleObject(self.process.as_raw_handle(), ms) } {
            WAIT_OBJECT_0 => {}
            WAIT_TIMEOUT => return Ok(None),
            _ => return Err(io::Error::last_os_error()),
        }
        let mut code = 0u32;
        // SAFETY: as above; code is a valid out pointer.
        match unsafe { GetExitCodeProcess(self.process.as_raw_handle(), &mut code) } {
            0 => Err(io::Error::last_os_error()),
            _ => Ok(Some(code)),
        }
    }

    pub fn kill(&self) -> io::Result<()> {
        // SAFETY: the process handle self owns.
        match unsafe { TerminateProcess(self.process.as_raw_handle(), 1) } {
            0 => Err(io::Error::last_os_error()),
            _ => Ok(()),
        }
    }
}

/// An inheritable copy of `handle`; None when there is no such handle (a
/// program without a console has no stdin).
fn inheritable_copy(handle: BorrowedHandle) -> io::Result<Option<OwnedHandle>> {
    let raw: HANDLE = handle.as_raw_handle();
    // INVALID_HANDLE_VALUE is also the pseudo-handle of this process: never copied.
    if raw.is_null() || raw == INVALID_HANDLE_VALUE {
        return Ok(None);
    }
    let mut copy: HANDLE = std::ptr::null_mut();
    // SAFETY: raw is open while `handle` is borrowed; copy receives a new handle of this process.
    let ok = unsafe {
        DuplicateHandle(GetCurrentProcess(), raw, GetCurrentProcess(), &mut copy, 0, 1, DUPLICATE_SAME_ACCESS)
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the handle just created, owned by nothing else.
    Ok(Some(unsafe { OwnedHandle::from_raw_handle(copy) }))
}

/// A Unicode environment block: `name=value` strings sorted by name (as
/// CreateProcessW asks), each NUL-terminated, and one more NUL.
fn environment_block(env: &[(OsString, OsString)]) -> io::Result<Vec<u16>> {
    let mut env: Vec<_> = env.iter().collect();
    env.sort_by_cached_key(|(name, _)| name.to_string_lossy().to_uppercase());
    let mut block = Vec::new();
    for (name, value) in env {
        let start = block.len();
        block.extend(name.encode_wide());
        block.push(u16::from(b'='));
        block.extend(value.encode_wide());
        if block[start..].contains(&0) {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        block.push(0);
    }
    block.push(0);
    Ok(block)
}

/// CreateProcessW: `program` (an absolute path, so nothing is searched)
/// with `command_line`, `env` and stdin/stdout/stderr, no console window,
/// suspended. The child inherits copies of those three handles and no other
/// handle of this process, also when another thread starts a process at the
/// same moment (review L1).
pub(crate) fn start_suspended(
    program: &str,
    command_line: &str,
    env: &[(OsString, OsString)],
    stdio: [BorrowedHandle; 3],
) -> io::Result<Process> {
    let nul_terminated = |s: &str| {
        let text: Vec<u16> = OsStr::new(s).encode_wide().chain(Some(0)).collect();
        (text.iter().position(|&u| u == 0) == Some(text.len() - 1)).then_some(text)
    };
    let invalid = || io::Error::from(io::ErrorKind::InvalidInput);
    if !std::path::Path::new(program).is_absolute() {
        return Err(invalid());
    }
    let program = nul_terminated(program).ok_or_else(invalid)?;
    let mut command_line = nul_terminated(command_line).ok_or_else(invalid)?;
    let env = environment_block(env)?;

    let [stdin, stdout, stderr] = stdio.map(inheritable_copy);
    let stdio = [stdin?, stdout?, stderr?];
    let raw = |h: &Option<OwnedHandle>| h.as_ref().map_or(std::ptr::null_mut(), |h| h.as_raw_handle());
    let inherited: Vec<HANDLE> = stdio.iter().map(raw).filter(|h| !h.is_null()).collect();

    let mut size = 0usize;
    // SAFETY: a size query: a null list, size receives the bytes one attribute needs.
    unsafe { InitializeProcThreadAttributeList(std::ptr::null_mut(), 1, 0, &mut size) };
    let mut buffer = vec![0u64; size.div_ceil(8)]; // u64: pointer-aligned
    let attributes = buffer.as_mut_ptr().cast();
    // SAFETY: attributes points to at least `size` writable, aligned bytes.
    if unsafe { InitializeProcThreadAttributeList(attributes, 1, 0, &mut size) } == 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: an initialised list with room for one attribute; `inherited`
    // (its exact size is passed) stays alive and unmoved until the list is deleted.
    let mut ok = unsafe {
        UpdateProcThreadAttribute(
            attributes,
            0,
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST as usize,
            inherited.as_ptr().cast(),
            std::mem::size_of_val(inherited.as_slice()),
            std::ptr::null_mut(),
            std::ptr::null(),
        )
    };
    let mut started = PROCESS_INFORMATION::default();
    if ok != 0 {
        let mut startup = STARTUPINFOEXW { lpAttributeList: attributes, ..Default::default() };
        startup.StartupInfo.cb = std::mem::size_of::<STARTUPINFOEXW>() as u32;
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        startup.StartupInfo.hStdInput = raw(&stdio[0]);
        startup.StartupInfo.hStdOutput = raw(&stdio[1]);
        startup.StartupInfo.hStdError = raw(&stdio[2]);
        // SAFETY: the texts are NUL-terminated and command_line is writable;
        // env is a sorted Unicode block with its final NUL
        // (CREATE_UNICODE_ENVIRONMENT); startup is a STARTUPINFOEXW with its
        // size in cb (EXTENDED_STARTUPINFO_PRESENT); inheritance is on, as a
        // handle list requires, and every listed handle is inheritable.
        ok = unsafe {
            CreateProcessW(
                program.as_ptr(),
                command_line.as_mut_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
                CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT,
                env.as_ptr().cast(),
                std::ptr::null(),
                (&startup as *const STARTUPINFOEXW).cast(),
                &mut started,
            )
        };
    }
    let error = io::Error::last_os_error();
    // SAFETY: the list initialised above, deleted once.
    unsafe { DeleteProcThreadAttributeList(attributes) };
    if ok == 0 {
        return Err(error);
    }
    // SAFETY: on success both are new handles that only this function holds.
    let (process, thread) =
        unsafe { (OwnedHandle::from_raw_handle(started.hProcess), OwnedHandle::from_raw_handle(started.hThread)) };
    Ok(Process { process, thread, pid: started.dwProcessId })
}

/// `paths._windows_dir()` without the environment fallback (the caller adds it).
pub fn windows_directory() -> Option<String> {
    let mut buf = [0u16; 260];
    // SAFETY: as in system_directory: a writable buffer of the length passed.
    let len = unsafe { GetSystemWindowsDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
    (0 < len && len < buf.len()).then(|| String::from_utf16_lossy(&buf[..len]))
}

static CTRL_C: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();

/// Runs on the thread Windows creates for a console event.
unsafe extern "system" fn ctrl_handler(ctrl_type: u32) -> BOOL {
    if ctrl_type != CTRL_C_EVENT && ctrl_type != CTRL_BREAK_EVENT {
        return 0; // close/logoff/shutdown: the default handling
    }
    if let Some(action) = CTRL_C.get() {
        action();
    }
    1 // handled: pfx keeps running to end the child tree and write its records
}

/// Calls `action` on Ctrl+C / Ctrl+Break instead of ending pfx (Python's
/// CLI cancels the child on KeyboardInterrupt). Once per process.
pub fn on_ctrl_c(action: impl Fn() + Send + Sync + 'static) -> bool {
    if CTRL_C.set(Box::new(action)).is_err() {
        return false;
    }
    // SAFETY: ctrl_handler is a 'static function with the PHANDLER_ROUTINE signature.
    unsafe { SetConsoleCtrlHandler(Some(ctrl_handler), 1) != 0 }
}

/// A NUL-terminated UTF-16 copy of `s`.
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// The text a PWSTR points to, up to its NUL.
///
/// SAFETY (caller): `p` is null or points to a NUL-terminated UTF-16 string
/// that stays valid for the call.
unsafe fn from_pwstr(p: PWSTR) -> String {
    if p.is_null() {
        return String::new();
    }
    let mut len = 0;
    // SAFETY: the caller guarantees a NUL-terminated string; we stop at the NUL.
    while unsafe { *p.add(len) } != 0 {
        len += 1;
    }
    // SAFETY: the len units before the NUL are part of the same string.
    String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(p, len) })
}

/// "S-1-5-..." for a SID pointer, None when invalid.
///
/// SAFETY (caller): `sid` is null or points to a SID valid for the call.
unsafe fn sid_to_string(sid: PSID) -> Option<String> {
    // SAFETY: IsValidSid only reads the SID the caller vouches for.
    if sid.is_null() || unsafe { IsValidSid(sid) } == 0 {
        return None;
    }
    let mut out: PWSTR = std::ptr::null_mut();
    // SAFETY: out receives a LocalAlloc'ed string, freed below.
    if unsafe { ConvertSidToStringSidW(sid, &mut out) } == 0 {
        return None;
    }
    // SAFETY: out is the NUL-terminated string ConvertSidToStringSidW returned.
    let text = unsafe { from_pwstr(out) };
    // SAFETY: freed exactly once, with the allocator that made it.
    unsafe { LocalFree(out.cast()) };
    Some(text)
}

/// RegGetValueW: the value's type and bytes (a text with its NUL); `flags`
/// restricts the type (RRF_RT_*). Err: the Windows error code.
fn registry_value(root: HKEY, subkey: &str, value: &str, flags: u32) -> Result<(u32, Vec<u8>), u32> {
    let (subkey, value) = (wide(subkey), wide(value));
    let mut size = 0u32;
    // SAFETY: a size query: null data pointer, size receives the byte count.
    let rc = unsafe {
        RegGetValueW(
            root,
            subkey.as_ptr(),
            value.as_ptr(),
            flags,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut size,
        )
    };
    if rc != 0 {
        return Err(rc);
    }
    let (mut data, mut kind) = (vec![0u8; size as usize], 0u32);
    // SAFETY: data has exactly `size` writable bytes; size is updated to what was written.
    let rc = unsafe {
        RegGetValueW(root, subkey.as_ptr(), value.as_ptr(), flags, &mut kind, data.as_mut_ptr().cast(), &mut size)
    };
    if rc != 0 {
        return Err(rc);
    }
    data.truncate(size as usize);
    Ok((kind, data))
}

/// The text of a registry string's bytes, up to its NUL.
fn registry_string(data: &[u8]) -> String {
    let units: Vec<u16> = data.as_chunks::<2>().0.iter().map(|c| u16::from_le_bytes(*c)).collect();
    let end = units.iter().position(|&u| u == 0).unwrap_or(units.len());
    String::from_utf16_lossy(&units[..end])
}

/// The registry roots `install_registry.py` uses.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hive {
    CurrentUser,
    LocalMachine,
    Users,
}

impl Hive {
    fn key(self) -> HKEY {
        match self {
            Hive::CurrentUser => HKEY_CURRENT_USER,
            Hive::LocalMachine => HKEY_LOCAL_MACHINE,
            Hive::Users => HKEY_USERS,
        }
    }
}

/// A value read as text, %VARIABLES% not expanded (`winreg.QueryValueEx`).
/// None: missing or refused; Some(None): there, but not text.
pub fn registry_text(hive: Hive, key: &str, name: &str) -> Option<Option<String>> {
    let (kind, data) = registry_value(hive.key(), key, name, RRF_RT_ANY | RRF_NOEXPAND).ok()?;
    Some((kind == REG_SZ || kind == REG_EXPAND_SZ).then(|| registry_string(&data)))
}

/// Whether a key is there. None: cannot tell (refused, ...).
pub fn registry_key_exists(hive: Hive, key: &str) -> Option<bool> {
    let key = wide(key);
    let mut handle: HKEY = std::ptr::null_mut();
    // SAFETY: key is NUL-terminated; handle receives a key handle, closed below.
    match unsafe { RegOpenKeyExW(hive.key(), key.as_ptr(), 0, KEY_READ, &mut handle) } {
        ERROR_SUCCESS => {
            // SAFETY: the key this function opened, closed once.
            unsafe { RegCloseKey(handle) };
            Some(true)
        }
        ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Some(false),
        _ => None,
    }
}

/// The non-empty texts of a REG_MULTI_SZ value (another type is read as
/// one, too), none when it is missing. None: cannot tell (refused, ...).
pub fn registry_multi_text(hive: Hive, key: &str, name: &str) -> Option<Vec<String>> {
    let Some((_, data)) = registry_raw(hive, key, name)? else { return Some(Vec::new()) };
    let units: Vec<u16> = data.as_chunks::<2>().0.iter().map(|c| u16::from_le_bytes(*c)).collect();
    Some(units.split(|&u| u == 0).filter(|t| !t.is_empty()).map(String::from_utf16_lossy).collect())
}

/// A value's type and bytes. None: refused; Some(None): no such value (or key).
pub fn registry_raw(hive: Hive, key: &str, name: &str) -> Option<Option<(u32, Vec<u8>)>> {
    match registry_value(hive.key(), key, name, RRF_RT_ANY | RRF_NOEXPAND) {
        Ok(value) => Some(Some(value)),
        Err(ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND) => Some(None),
        Err(_) => None,
    }
}

/// Creates a folder that only its owner, administrators and the system can
/// open - the descriptor Python gives a folder of mode 0o700, which is what
/// `tempfile.mkdtemp` makes. An existing folder is an error.
pub fn create_private_dir(path: &std::path::Path) -> io::Result<()> {
    let sddl: Vec<u16> = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)".encode_utf16().chain(Some(0)).collect();
    let path: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    if path[..path.len() - 1].contains(&0) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut descriptor = std::ptr::null_mut();
    // SAFETY: sddl is NUL-terminated; descriptor receives memory freed below.
    let ok = unsafe {
        ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            SDDL_REVISION_1,
            &mut descriptor,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    let attributes = SECURITY_ATTRIBUTES {
        nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor,
        bInheritHandle: 0,
    };
    // SAFETY: path is NUL-terminated; attributes and its descriptor are valid during the call.
    let created = match unsafe { CreateDirectoryW(path.as_ptr(), &attributes) } {
        0 => Err(io::Error::last_os_error()),
        _ => Ok(()),
    };
    // SAFETY: LocalAlloc'ed by the conversion, freed once.
    unsafe { LocalFree(descriptor) };
    created
}

/// GetSystemPowerStatus: ACLineStatus, BatteryFlag, BatteryLifePercent.
pub fn power_status() -> Option<(u8, u8, u8)> {
    let mut status = SYSTEM_POWER_STATUS::default();
    // SAFETY: status is a writable SYSTEM_POWER_STATUS.
    let ok = unsafe { GetSystemPowerStatus(&mut status) } != 0;
    ok.then_some((status.ACLineStatus, status.BatteryFlag, status.BatteryLifePercent))
}

/// One value of a key; its bytes as they are stored.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RegistryValue {
    pub name: String,
    pub kind: u32,
    pub data: Vec<u8>,
}

/// A key opened for reading, closed when dropped.
struct ReadKey(HKEY);

impl ReadKey {
    /// None: refused; Some(None): no such key.
    fn open(hive: Hive, key: &str) -> Option<Option<ReadKey>> {
        let key = wide(key);
        let mut handle: HKEY = std::ptr::null_mut();
        // SAFETY: key is NUL-terminated; handle receives a key handle, which the value returned owns.
        match unsafe { RegOpenKeyExW(hive.key(), key.as_ptr(), 0, KEY_READ, &mut handle) } {
            0 => Some(Some(ReadKey(handle))),
            ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Some(None),
            _ => None,
        }
    }
}

impl Drop for ReadKey {
    fn drop(&mut self) {
        // SAFETY: the handle this value owns, closed once.
        unsafe { RegCloseKey(self.0) };
    }
}

/// Every value of a key, none when the key is missing. None: refused.
pub fn registry_values(hive: Hive, key: &str) -> Option<Vec<RegistryValue>> {
    let Some(key) = ReadKey::open(hive, key)? else { return Some(Vec::new()) };
    let (mut count, mut longest) = (0u32, 0u32);
    let null = std::ptr::null_mut();
    // SAFETY: key.0 is open; the two out pointers are valid, every other one is optional.
    let rc = unsafe {
        RegQueryInfoKeyW(
            key.0,
            std::ptr::null_mut(),
            null,
            std::ptr::null(),
            null,
            null,
            null,
            &mut count,
            null,
            &mut longest,
            null,
            std::ptr::null_mut(),
        )
    };
    if rc != 0 {
        return None;
    }
    // A value name has at most 16,383 characters.
    let mut name = vec![0u16; 16384];
    let mut values = Vec::new();
    for index in 0..count {
        let (mut name_len, mut kind) = (name.len() as u32, 0u32);
        let mut data = vec![0u8; longest as usize];
        let mut size = longest;
        // SAFETY: name and data are writable for the lengths passed, which receive what was written.
        let rc = unsafe {
            RegEnumValueW(
                key.0,
                index,
                name.as_mut_ptr(),
                &mut name_len,
                std::ptr::null(),
                &mut kind,
                data.as_mut_ptr(),
                &mut size,
            )
        };
        if rc != 0 {
            return None;
        }
        data.truncate(size as usize);
        values.push(RegistryValue { name: String::from_utf16_lossy(&name[..name_len as usize]), kind, data });
    }
    Some(values)
}

/// The names of a key's subkeys. None: missing or refused.
pub fn registry_subkeys(hive: Hive, key: &str) -> Option<Vec<String>> {
    let key = ReadKey::open(hive, key)??;
    let mut names = Vec::new();
    loop {
        // A key name has at most 255 characters.
        let mut name = [0u16; 256];
        let mut len = name.len() as u32;
        // SAFETY: name is writable for len units, which receives the length without the NUL; the rest is optional.
        let rc = unsafe {
            RegEnumKeyExW(
                key.0,
                names.len() as u32,
                name.as_mut_ptr(),
                &mut len,
                std::ptr::null(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        };
        if rc != 0 {
            return Some(names); // no more; as in Python, any error ends the list
        }
        names.push(String::from_utf16_lossy(&name[..len as usize]));
    }
}

/// `shutil.disk_usage(folder)`: free and total bytes.
pub fn disk_space(folder: &str) -> Option<(u64, u64)> {
    let folder = wide(folder);
    let (mut total, mut free) = (0u64, 0u64);
    // SAFETY: folder is NUL-terminated; two out pointers are valid, the first is optional.
    let ok = unsafe { GetDiskFreeSpaceExW(folder.as_ptr(), std::ptr::null_mut(), &mut total, &mut free) };
    (ok != 0).then_some((free, total))
}

/// `C:\` and every other fixed or removable drive.
pub fn local_drives() -> Vec<String> {
    let drives = (b'A'..=b'Z').map(|letter| format!("{}:\\", letter as char));
    // SAFETY: the path is NUL-terminated and outlives the call. 2 = DRIVE_REMOVABLE, 3 = DRIVE_FIXED.
    drives.filter(|drive| matches!(unsafe { GetDriveTypeW(wide(drive).as_ptr()) }, 2 | 3)).collect()
}

/// GlobalMemoryStatusEx: available and total physical memory in bytes.
pub fn physical_memory() -> Option<(u64, u64)> {
    let mut status = MEMORYSTATUSEX { dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32, ..Default::default() };
    // SAFETY: status is a writable MEMORYSTATUSEX whose dwLength is set.
    let ok = unsafe { GlobalMemoryStatusEx(&mut status) };
    (ok != 0).then_some((status.ullAvailPhys, status.ullTotalPhys))
}

/// `os.cpu_count()`: every logical processor, also beyond one group of 64.
pub fn processor_count() -> u32 {
    // SAFETY: no pointers; 0xFFFF = ALL_PROCESSOR_GROUPS.
    unsafe { GetActiveProcessorCount(0xFFFF) }
}

/// `shutil.disk_usage(folder).free`.
pub fn free_bytes(folder: &str) -> Option<u64> {
    disk_space(folder).map(|(free, _)| free)
}

/// Id and image path of every process this one may query; None when
/// Windows gives no process list.
pub fn process_images() -> Option<Vec<(u32, String)>> {
    // SAFETY: a process snapshot of the whole system; the handle is closed below.
    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if snapshot == INVALID_HANDLE_VALUE || snapshot.is_null() {
        return None;
    }
    let mut entry = PROCESSENTRY32W { dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32, ..Default::default() };
    let mut pids = Vec::new();
    // SAFETY: entry is a PROCESSENTRY32W whose dwSize is set, as both calls require.
    let mut more = unsafe { Process32FirstW(snapshot, &mut entry) } != 0;
    while more {
        pids.push(entry.th32ProcessID);
        // SAFETY: as for Process32FirstW.
        more = unsafe { Process32NextW(snapshot, &mut entry) } != 0;
    }
    // SAFETY: the snapshot handle this function opened.
    unsafe { CloseHandle(snapshot) };
    if pids.is_empty() {
        return None;
    }
    let mut buf = vec![0u16; 32768];
    let mut images = Vec::new();
    for pid in pids {
        // SAFETY: OpenProcess returns a handle we own (or null: pid 0, a protected process).
        let process = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if process.is_null() {
            continue;
        }
        let mut size = buf.len() as u32;
        // SAFETY: size holds buf's length in UTF-16 units and receives the number written, without the NUL.
        if unsafe { QueryFullProcessImageNameW(process, 0, buf.as_mut_ptr(), &mut size) } != 0 {
            images.push((pid, String::from_utf16_lossy(&buf[..size as usize])));
        }
        // SAFETY: closed exactly once.
        unsafe { CloseHandle(process) };
    }
    Some(images)
}

/// The names of the local user accounts. None: Windows did not give (all of) them.
pub fn local_accounts() -> Option<Vec<String>> {
    let (mut buffer, mut read, mut total) = (std::ptr::null_mut(), 0u32, 0u32);
    // SAFETY: a null server is this PC; buffer receives an array NetApi allocates, freed below;
    // both counts are valid out pointers and the resume handle is optional.
    let status = unsafe {
        NetUserEnum(
            std::ptr::null(),
            0,
            FILTER_NORMAL_ACCOUNT,
            &mut buffer,
            MAX_PREFERRED_LENGTH,
            &mut read,
            &mut total,
            std::ptr::null_mut(),
        )
    };
    let mut names = Vec::new();
    if !buffer.is_null() {
        for i in 0..read as usize {
            // SAFETY: at level 0 buffer holds `read` USER_INFO_0, each with a NUL-terminated
            // name in the same allocation.
            names.push(unsafe { from_pwstr((*buffer.cast::<USER_INFO_0>().add(i)).usri0_name) });
        }
        // SAFETY: allocated by NetUserEnum, freed once, after the last use.
        unsafe { NetApiBufferFree(buffer.cast()) };
    }
    (status == ERROR_SUCCESS).then_some(names)
}

/// Makes sure a key is there (and its parents); false when Windows refused.
pub fn create_registry_key(hive: Hive, key: &str) -> bool {
    let key = wide(key);
    let mut handle: HKEY = std::ptr::null_mut();
    // SAFETY: key is NUL-terminated; handle receives a key handle, closed below; the rest is optional.
    let rc = unsafe {
        RegCreateKeyExW(
            hive.key(),
            key.as_ptr(),
            0,
            std::ptr::null(),
            REG_OPTION_NON_VOLATILE,
            KEY_SET_VALUE,
            std::ptr::null(),
            &mut handle,
            std::ptr::null_mut(),
        )
    };
    if rc != ERROR_SUCCESS {
        return false;
    }
    // SAFETY: the key this function opened, closed once.
    unsafe { RegCloseKey(handle) };
    true
}

/// Writes a REG_SZ value into an existing key; false when Windows refused.
pub fn set_registry_text(hive: Hive, key: &str, name: &str, text: &str) -> bool {
    let data: Vec<u8> = wide(text).iter().flat_map(|unit| unit.to_le_bytes()).collect();
    set_registry_raw(hive, key, name, Some((REG_SZ, &data)))
}

/// Writes a value (type and bytes) into an existing key, or deletes it (None);
/// false when Windows refused.
pub fn set_registry_raw(hive: Hive, key: &str, name: &str, value: Option<(u32, &[u8])>) -> bool {
    let (key, name) = (wide(key), wide(name));
    let mut handle: HKEY = std::ptr::null_mut();
    // SAFETY: key is NUL-terminated; handle receives a key handle, closed below.
    if unsafe { RegOpenKeyExW(hive.key(), key.as_ptr(), 0, KEY_SET_VALUE, &mut handle) } != 0 {
        return false;
    }
    let rc = match value {
        // SAFETY: handle is the open key, name is NUL-terminated; data is passed with its exact size in bytes.
        Some((kind, data)) => unsafe {
            RegSetValueExW(handle, name.as_ptr(), 0, kind, data.as_ptr(), data.len() as u32)
        },
        // SAFETY: handle is the open key, name is NUL-terminated.
        None => unsafe { RegDeleteValueW(handle, name.as_ptr()) },
    };
    // SAFETY: the key this function opened, closed once.
    unsafe { RegCloseKey(handle) };
    rc == 0
}

/// `target_user.Win32Api`: the real calls behind [`crate::target::detect`].
pub struct Win32Api;

impl Win32Api {
    fn session_string(session_id: u32, class: WTS_INFO_CLASS) -> String {
        let mut buf: PWSTR = std::ptr::null_mut();
        let mut size = 0u32;
        // SAFETY: buf receives memory WTS allocates; it is freed with WTSFreeMemory below.
        let ok =
            unsafe { WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, session_id, class, &mut buf, &mut size) };
        if ok == 0 {
            return String::new();
        }
        // SAFETY: for these string classes buf is a NUL-terminated UTF-16 string.
        let text = unsafe { from_pwstr(buf) };
        // SAFETY: freed exactly once.
        unsafe { WTSFreeMemory(buf.cast()) };
        text
    }
}

impl crate::target::Api for Win32Api {
    fn process_sid(&self) -> Option<String> {
        let mut token: HANDLE = std::ptr::null_mut();
        // SAFETY: as in is_elevated; the token handle is closed below.
        if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
            return None;
        }
        let mut needed = 0u32;
        // SAFETY: a size query (null buffer, length 0).
        unsafe { GetTokenInformation(token, TokenUser, std::ptr::null_mut(), 0, &mut needed) };
        // u64 elements: TOKEN_USER holds a pointer, so the buffer must be pointer-aligned.
        let mut buf = vec![0u64; (needed as usize).div_ceil(8)];
        // SAFETY: buf holds at least `needed` writable, 8-byte-aligned bytes.
        let ok = needed > 0
            && unsafe { GetTokenInformation(token, TokenUser, buf.as_mut_ptr().cast(), needed, &mut needed) } != 0;
        let sid = if ok {
            // SAFETY: on success buf starts with a TOKEN_USER whose Sid points into buf.
            unsafe { sid_to_string((*buf.as_ptr().cast::<TOKEN_USER>()).User.Sid) }
        } else {
            None
        };
        // SAFETY: the token this function opened.
        unsafe { CloseHandle(token) };
        sid
    }

    fn process_session_id(&self) -> Option<u32> {
        let mut session = 0u32;
        // SAFETY: session is a valid out pointer.
        (unsafe { ProcessIdToSessionId(GetCurrentProcessId(), &mut session) } != 0).then_some(session)
    }

    fn console_session_id(&self) -> Option<u32> {
        // SAFETY: no arguments.
        Some(unsafe { WTSGetActiveConsoleSessionId() })
    }

    fn processes(&self) -> Vec<crate::target::ProcessOwner> {
        let mut info: *mut WTS_PROCESS_INFOW = std::ptr::null_mut();
        let mut count = 0u32;
        // SAFETY: info receives an array of `count` entries WTS allocates; freed below.
        if unsafe { WTSEnumerateProcessesW(WTS_CURRENT_SERVER_HANDLE, 0, 1, &mut info, &mut count) } == 0 {
            return Vec::new();
        }
        // SAFETY: on success info points to `count` initialised entries.
        let entries = unsafe { std::slice::from_raw_parts(info, count as usize) };
        let result = entries
            .iter()
            .map(|e| crate::target::ProcessOwner {
                session_id: e.SessionId,
                // SAFETY: both point into the WTS array, valid until WTSFreeMemory.
                name: unsafe { from_pwstr(e.pProcessName) },
                sid: unsafe { sid_to_string(e.pUserSid) },
            })
            .collect();
        // SAFETY: freed exactly once, after the last use of entries.
        unsafe { WTSFreeMemory(info.cast()) };
        result
    }

    fn session_user(&self, session_id: u32) -> String {
        let user = Self::session_string(session_id, WTSUserName);
        if user.is_empty() {
            return user;
        }
        let domain = Self::session_string(session_id, WTSDomainName);
        if domain.is_empty() {
            user
        } else {
            format!("{domain}\\{user}")
        }
    }

    fn account_name(&self, sid: &str) -> String {
        let mut psid: PSID = std::ptr::null_mut();
        // SAFETY: psid receives a LocalAlloc'ed SID, freed below.
        if unsafe { ConvertStringSidToSidW(wide(sid).as_ptr(), &mut psid) } == 0 {
            return String::new();
        }
        let (mut name_len, mut domain_len, mut use_) = (0u32, 0u32, SID_NAME_USE::default());
        // SAFETY: a size query: null buffers, the lengths receive the sizes.
        unsafe {
            LookupAccountSidW(
                std::ptr::null(),
                psid,
                std::ptr::null_mut(),
                &mut name_len,
                std::ptr::null_mut(),
                &mut domain_len,
                &mut use_,
            )
        };
        let mut result = String::new();
        if name_len > 0 {
            let mut name = vec![0u16; name_len as usize];
            let mut domain = vec![0u16; domain_len.max(1) as usize];
            // SAFETY: both buffers have the lengths passed, in UTF-16 units.
            let ok = unsafe {
                LookupAccountSidW(
                    std::ptr::null(),
                    psid,
                    name.as_mut_ptr(),
                    &mut name_len,
                    domain.as_mut_ptr(),
                    &mut domain_len,
                    &mut use_,
                )
            };
            if ok != 0 {
                let (name, domain) = (
                    String::from_utf16_lossy(&name[..name_len as usize]),
                    String::from_utf16_lossy(&domain[..domain_len as usize]),
                );
                result = if domain.is_empty() { name } else { format!("{domain}\\{name}") };
            }
        }
        // SAFETY: the SID ConvertStringSidToSidW allocated, freed once.
        unsafe { LocalFree(psid.cast()) };
        result
    }

    fn account_sid(&self, account: &str) -> Option<String> {
        let account: Vec<u16> = wide(account);
        let (mut sid_len, mut domain_len, mut use_) = (0u32, 0u32, SID_NAME_USE::default());
        // SAFETY: a size query: null buffers, the lengths receive the sizes.
        unsafe {
            LookupAccountNameW(
                std::ptr::null(),
                account.as_ptr(),
                std::ptr::null_mut(),
                &mut sid_len,
                std::ptr::null_mut(),
                &mut domain_len,
                &mut use_,
            )
        };
        if sid_len == 0 {
            return None;
        }
        let mut sid = vec![0u64; (sid_len as usize).div_ceil(8)];
        let mut domain = vec![0u16; domain_len.max(1) as usize];
        // SAFETY: sid has at least sid_len aligned bytes, domain domain_len units.
        let ok = unsafe {
            LookupAccountNameW(
                std::ptr::null(),
                account.as_ptr(),
                sid.as_mut_ptr().cast(),
                &mut sid_len,
                domain.as_mut_ptr(),
                &mut domain_len,
                &mut use_,
            )
        };
        // SAFETY: on success sid holds a valid SID.
        (ok != 0).then(|| unsafe { sid_to_string(sid.as_mut_ptr().cast()) }).flatten()
    }

    fn admin_approval_type(&self) -> Option<u32> {
        let data = registry_value(
            HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
            "TypeOfAdminApprovalMode",
            RRF_RT_REG_DWORD,
        )
        .ok()?
        .1;
        Some(u32::from_le_bytes(data.get(..4)?.try_into().ok()?))
    }

    fn profile_path(&self, sid: &str) -> String {
        let subkey = format!(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\{sid}");
        // RRF_RT_REG_SZ also returns a REG_EXPAND_SZ value, expanded (ExpandEnvironmentStrings).
        registry_value(HKEY_LOCAL_MACHINE, &subkey, "ProfileImagePath", RRF_RT_REG_SZ)
            .map_or_else(|_| String::new(), |(_, data)| registry_string(&data))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    #[test]
    fn ctrl_c_runs_the_action_and_is_handled() {
        static HITS: AtomicU32 = AtomicU32::new(0);
        assert!(on_ctrl_c(|| {
            HITS.fetch_add(1, Ordering::SeqCst);
        }));
        assert!(!on_ctrl_c(|| {}), "a second handler is refused");
        // SAFETY: calling the handler the way Windows does, on this thread.
        assert_eq!(unsafe { ctrl_handler(CTRL_C_EVENT) }, 1);
        // SAFETY: as above.
        assert_eq!(unsafe { ctrl_handler(CTRL_BREAK_EVENT) }, 1);
        // SAFETY: as above; 2 = CTRL_CLOSE_EVENT keeps the default handling.
        assert_eq!(unsafe { ctrl_handler(2) }, 0);
        assert_eq!(HITS.load(Ordering::SeqCst), 2);
    }

    /// An inheritable handle pfx holds must not reach a child that does not
    /// list it: the pipe's write end would stay open in the child, and the
    /// reader would never see the end of the pipe.
    #[test]
    fn only_the_listed_handles_reach_the_child() {
        use std::io::Read;
        use std::os::windows::io::AsHandle;
        let ping = format!(r"{}\PING.EXE", system_directory().unwrap());
        let env: Vec<_> = std::env::vars_os().collect();
        let nul = std::fs::File::options().read(true).write(true).open(r"\\.\NUL").unwrap();
        let ended = |listed: bool| {
            let (mut reader, writer) = std::io::pipe().unwrap();
            let held = inheritable_copy(writer.as_handle()).unwrap().unwrap();
            let stdout = if listed { writer.as_handle() } else { nul.as_handle() };
            let line = "ping -n 60 127.0.0.1";
            let child = start_suspended(&ping, line, &env, [nul.as_handle(), stdout, nul.as_handle()]).unwrap();
            assert!(child.resume());
            drop((held, writer));
            let (tx, rx) = std::sync::mpsc::channel();
            std::thread::spawn(move || tx.send(reader.read_to_end(&mut Vec::new()).is_ok()));
            let ended = rx.recv_timeout(std::time::Duration::from_secs(5)).is_ok();
            assert_eq!(child.try_wait().unwrap(), None, "the child is still there");
            child.kill().unwrap();
            assert_eq!(child.wait().unwrap(), 1);
            ended
        };
        assert!(ended(false), "a handle that was not listed reached the child");
        assert!(!ended(true), "the listed pipe did not reach the child");
    }

    #[test]
    fn a_relative_program_or_a_nul_is_refused() {
        use std::os::windows::io::AsHandle;
        let nul = std::fs::File::open(r"\\.\NUL").unwrap();
        let start = |program: &str, line: &str, env: &[(OsString, OsString)]| {
            start_suspended(program, line, env, [nul.as_handle(); 3]).err().map(|e| e.kind())
        };
        let cmd = format!(r"{}\cmd.exe", system_directory().unwrap());
        let refused = Some(io::ErrorKind::InvalidInput);
        assert_eq!(start("cmd.exe", "cmd", &[]), refused);
        assert_eq!(start(&cmd, "cmd /c echo a\0b", &[]), refused);
        assert_eq!(start(&cmd, "cmd", &[("A".into(), "1\0B=2".into())]), refused);
    }

    #[test]
    fn the_environment_block_is_sorted_and_ends_with_two_nuls() {
        let env = [("b", "2"), ("A", "1"), ("=C:", r"C:\x")].map(|(k, v)| (OsString::from(k), OsString::from(v)));
        assert_eq!(String::from_utf16(&environment_block(&env).unwrap()).unwrap(), "=C:=C:\\x\0A=1\0b=2\0\0");
    }

    #[test]
    fn registry_text_is_written_and_read_back() {
        use windows_sys::Win32::System::Registry::{RegDeleteKeyW, REG_MULTI_SZ};
        let key = format!(r"Software\pfx-core-test-{}", std::process::id());
        assert!(!set_registry_text(Hive::CurrentUser, &key, "V", "x"), "a missing key is not created");
        assert!(create_registry_key(Hive::CurrentUser, &key));
        let missing = registry_text(Hive::CurrentUser, &key, "V");
        let written = set_registry_text(Hive::CurrentUser, &key, "V", "%TEMP% \u{17e}");
        let read = registry_text(Hive::CurrentUser, &key, "V");
        let number = Some((4, vec![0xa0, 5, 0, 0])); // REG_DWORD 1440
        let as_slice = number.as_ref().map(|(kind, data)| (*kind, data.as_slice()));
        let set = set_registry_raw(Hive::CurrentUser, &key, "V", as_slice);
        let raw = registry_raw(Hive::CurrentUser, &key, "V");
        let deleted = set_registry_raw(Hive::CurrentUser, &key, "V", None);
        let after = registry_raw(Hive::CurrentUser, &key, "V");
        let exists = registry_key_exists(Hive::CurrentUser, &key);
        let units: Vec<u8> = wide("a\0\0b\0").iter().flat_map(|unit| unit.to_le_bytes()).collect();
        assert!(set_registry_raw(Hive::CurrentUser, &key, "M", Some((REG_MULTI_SZ, &units))));
        let texts = ["M", "V"].map(|name| registry_multi_text(Hive::CurrentUser, &key, name));
        // SAFETY: the key this test made, without subkeys.
        assert_eq!(unsafe { RegDeleteKeyW(HKEY_CURRENT_USER, wide(&key).as_ptr()) }, 0);
        assert_eq!((missing, written, read), (None, true, Some(Some("%TEMP% \u{17e}".into()))));
        assert_eq!((set, raw, deleted, after), (true, Some(number), true, Some(None)));
        assert_eq!((exists, registry_key_exists(Hive::CurrentUser, &key)), (Some(true), Some(false)));
        assert_eq!(texts, [Some(vec!["a".to_owned(), "b".to_owned()]), Some(vec![])]);
        assert_eq!(registry_multi_text(Hive::CurrentUser, &key, "M"), Some(vec![]), "a missing key");
        let number = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion";
        assert_eq!(registry_text(Hive::LocalMachine, number, "CurrentMajorVersionNumber"), Some(None));
    }

    #[test]
    fn the_process_sid_is_a_sid() {
        use crate::target::Api;
        let sid = Win32Api.process_sid().expect("this process has a user SID");
        assert!(crate::plan::is_valid_sid(&sid), "{sid}");
        assert!(!Win32Api.account_name(&sid).is_empty());
        assert_eq!(Win32Api.account_sid(&Win32Api.account_name(&sid)).as_deref(), Some(sid.as_str()));
    }
}

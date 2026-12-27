//! Running a plan (`executor.PlanRun`, `ProcessCanceller`,
//! `paths.powershell_executable`, `paths.run_bounded`): one PowerShell
//! process, its output read as it arrives, a watchdog for hangs, Cancel,
//! the cleanup command after a kill, and the state check before and after.
//!
//! The same rules as Python, in the same order:
//! * stdout and stderr share one pipe; stdin is empty (of `pfx engine` it holds
//!   the requests, and nobody answers a question here); no console window (CREATE_NO_WINDOW);
//! * output is decoded and split by [`crate::output::Segmenter`]; progress
//!   redraws are shown but not kept; `PFJSON:` lines are parsed, never shown;
//! * no new line for `inactivity` or a run longer than `hard_cap` = timeout
//!   (-2); Cancel = -3; PowerShell missing = -4; an internal error = -1;
//! * the run ends when the PROCESS has ended and the pipe has had
//!   [`PIPE_DRAIN`] to reach EOF: a grandchild holding the inherited pipe
//!   cannot keep it alive (research K5, C2-5); `pipe_held` then says so;
//! * killing ends the whole tree: a Job Object on Windows (`taskkill /T`
//!   as the fallback when Windows refuses to assign the job); the child is
//!   started suspended and resumed only once the job holds it (phase 2b).
//!   On Windows every process starts in [`crate::win::start_suspended`].
//!
//! The executable and its arguments come from [`crate::plan`]; nothing here
//! builds command text.
//!
//! Hardening (review M3, M4, L1, L2), enforced here so no caller of the
//! library can skip it:
//! * [`run`] refuses ([`REFUSED_EXIT_CODE`], see [`refusal`]): in an elevated
//!   process, a plan that does not come from a verified catalog; in any
//!   process, a plan above the risk its caller accepted
//!   ([`crate::plan::ExecutionPlan::accept_risk`], none given: SAFE only).
//!   The only way past the first is the `elevated-tests` feature, which only
//!   this crate's own tests enable;
//! * output is bounded: a back-pressured channel, at most [`MAX_CAPTURED_BYTES`]
//!   kept, at most [`MAX_PFJSON_RECORDS`] records, lines cut at
//!   [`crate::output::MAX_LINE_BYTES`];
//! * the child gets System32's powershell.exe or nothing (no bare-name
//!   search), no code-loading CLR/compat variables, PowerShell modules and
//!   (elevated) programs from folders only an administrator can write, and
//!   no handle of pfx but its output pipe.
// The one module that starts processes; std's Command only off Windows (the tests on Linux).
#![cfg_attr(not(windows), allow(clippy::disallowed_types, clippy::disallowed_methods))]

use crate::output::{clean_line, is_pfjson, parse_check_state, parse_pfjson, Segmenter, READ_CHUNK_SIZE};
use crate::plan::ExecutionPlan;
use crate::value::Value;
use std::ffi::OsString;
use std::io::{PipeWriter, Read};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

pub const TIMEOUT_EXIT_CODE: i64 = -2;
pub const CANCELLED_EXIT_CODE: i64 = -3;
pub const POWERSHELL_NOT_FOUND_EXIT_CODE: i64 = -4;
/// [`run`] refused the plan ([`refusal`]).
pub const REFUSED_EXIT_CODE: i64 = -5;
/// Output kept for the audit log; what comes after is shown, not kept.
pub const MAX_CAPTURED_BYTES: usize = 1 << 20;
pub const MAX_PFJSON_RECORDS: usize = 2000;
/// Chunks in flight between the reader thread and the watchdog: the pipe
/// blocks the child when the console (or redaction) is slower.
const QUEUED_CHUNKS: usize = 64;
pub const INACTIVITY_TIMEOUT: Duration = Duration::from_secs(300);
pub const HARD_CAP: Duration = Duration::from_secs(7200);
pub const CHECK_INACTIVITY: Duration = Duration::from_secs(60);
pub const CHECK_HARD_CAP: Duration = Duration::from_secs(120);
pub const CLEANUP_TIMEOUT: Duration = Duration::from_secs(120);
/// `paths.PIPE_DRAIN_SEC`.
pub const PIPE_DRAIN: Duration = Duration::from_secs(5);
const POLL: Duration = Duration::from_millis(250);

/// `paths.powershell_executable()`, stricter: System32's Windows PowerShell
/// 5.1 (GetSystemDirectoryW) or None. Python falls back to %SystemRoot% and
/// then the bare name, which Windows searches in pfx.exe's own folder first
/// (review L2): a `powershell.exe` next to pfx on the stick would win.
pub fn powershell_executable() -> Option<String> {
    #[cfg(windows)]
    let system32 = crate::win::system_directory();
    #[cfg(not(windows))]
    let system32: Option<String> = None;
    let candidate = crate::plan::win_join(&system32?, &["WindowsPowerShell", "v1.0", "powershell.exe"]);
    std::path::Path::new(&candidate).is_file().then_some(candidate)
}

#[cfg(feature = "elevated-tests")]
static ALLOW_ELEVATED: AtomicBool = AtomicBool::new(false);

/// Test-only opt-out of the elevation refusal: hosted CI runners are
/// elevated, and the tests that run stub plans must still run there. Exists only with
/// the `elevated-tests` feature, which pfx-core's own dev-dependency on
/// itself turns on; `pfx` (release or debug) never enables it.
#[cfg(feature = "elevated-tests")]
pub fn allow_elevated_for_tests() {
    ALLOW_ELEVATED.store(true, Ordering::SeqCst);
}

fn elevated() -> bool {
    #[cfg(feature = "elevated-tests")]
    if ALLOW_ELEVATED.load(Ordering::SeqCst) {
        return false;
    }
    #[cfg(windows)]
    return crate::win::is_elevated();
    #[cfg(not(windows))]
    false
}

/// Why [`run`] must not start `plan` at all (review M3), here at the one
/// place every run passes: the state check, the item listing and a preview
/// are code as well, so an elevated process runs none of them from a
/// catalog that nobody verified.
pub fn refusal(plan: &ExecutionPlan, elevated: bool) -> Option<String> {
    if elevated && !plan.provenance.may_run_elevated() {
        return Some("this process is elevated and the command does not come from a verified catalog".into());
    }
    let risk = plan.risk()?;
    let accepted = plan.accepted_risk.map_or(0, crate::model::RiskLevel::rank);
    (risk.rank() > accepted).then(|| format!("the action is {} and that risk was not accepted", risk.as_str()))
}

/// Variables that make powershell.exe (.NET Framework) or Windows load
/// other code, or change how a bare command name resolves (review L1);
/// `paths.loads_code` is the same list. Any non-ASCII name too: Windows
/// matches some to ASCII ones (U+0131 is an I to it).
fn dropped_variable(name: &str) -> bool {
    let upper = name.to_ascii_uppercase();
    if !name.is_ascii() {
        return true;
    }
    // Qt's scaling and platform choice load nothing.
    let kept = [
        "QT_QPA_PLATFORM",
        "QT_SCALE_FACTOR",
        "QT_SCALE_FACTOR_ROUNDING_POLICY",
        "QT_SCREEN_SCALE_FACTORS",
        "QT_AUTO_SCREEN_SCALE_FACTOR",
        "QT_ENABLE_HIGHDPI_SCALING",
        "QT_FONT_DPI",
    ];
    let prefixes = [
        "COR_",
        "COMPLUS_",
        "DOTNET_",
        "CORECLR_",
        "APPDOMAIN_MANAGER_",
        "PYTHONNET_",
        "OPENSSL_",
        "QT_",
        "QML",
        "QSG_",
    ];
    let names = ["__COMPAT_LAYER", "PSEXECUTIONPOLICYPREFERENCE", "PSMODULEANALYSISCACHEPATH", "PSMODULEPATH"];
    !kept.contains(&upper.as_str())
        && (prefixes.iter().any(|p| upper.starts_with(p)) || names.contains(&upper.as_str()))
}

const CURRENT_VERSION_KEY: &str = r"SOFTWARE\Microsoft\Windows\CurrentVersion";
const PROFILE_LIST_KEY: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList";
/// `paths.MACHINE_FOLDERS`: variable, HKLM key and value, default below the system drive.
#[rustfmt::skip]
const MACHINE_FOLDERS: [(&str, &str, &str, &str); 9] = [
    ("ProgramFiles", CURRENT_VERSION_KEY, "ProgramFilesDir", r"\Program Files"),
    ("ProgramFiles(x86)", CURRENT_VERSION_KEY, "ProgramFilesDir (x86)", r"\Program Files (x86)"),
    ("ProgramW6432", CURRENT_VERSION_KEY, "ProgramW6432Dir", r"\Program Files"),
    ("CommonProgramFiles", CURRENT_VERSION_KEY, "CommonFilesDir", r"\Program Files\Common Files"),
    ("CommonProgramFiles(x86)", CURRENT_VERSION_KEY, "CommonFilesDir (x86)", r"\Program Files (x86)\Common Files"),
    ("CommonProgramW6432", CURRENT_VERSION_KEY, "CommonW6432Dir", r"\Program Files\Common Files"),
    ("ProgramData", PROFILE_LIST_KEY, "ProgramData", r"\ProgramData"),
    ("ALLUSERSPROFILE", PROFILE_LIST_KEY, "ProgramData", r"\ProgramData"),
    ("PUBLIC", PROFILE_LIST_KEY, "Public", r"\Users\Public"),
];

/// `paths.machine_folder`: %SystemDrive% is not expanded from the environment.
fn machine_folder(text: &str, drive: &str, default: &str) -> String {
    const VARIABLE: &str = "%SystemDrive%";
    let text = match text.get(..VARIABLE.len()) {
        Some(start) if start.eq_ignore_ascii_case(VARIABLE) => format!("{drive}{}", &text[VARIABLE.len()..]),
        _ => text.to_owned(),
    };
    if text.is_empty() || text.contains('%') {
        format!("{drive}{default}")
    } else {
        text
    }
}

fn hklm_text(key: &str, name: &str) -> Option<String> {
    #[cfg(windows)]
    return crate::win::registry_text(crate::win::Hive::LocalMachine, key, name)?;
    #[cfg(not(windows))]
    {
        let _ = (key, name);
        None
    }
}

/// The folders [`child_environment`] gets: what HKLM says, and SystemDrive
/// from the Windows folder.
pub fn machine_folders(windows: &str) -> Vec<(&'static str, String)> {
    let drive = windows.get(..2).unwrap_or("C:");
    let mut folders = vec![("SystemDrive", drive.to_owned())];
    folders.extend(MACHINE_FOLDERS.iter().map(|&(variable, key, name, default)| {
        (variable, machine_folder(&hklm_text(key, name).unwrap_or_default(), drive, default))
    }));
    folders
}

/// The child's environment: pfx's own, minus [`dropped_variable`], with the
/// values of `paths.elevated_environment` for SystemRoot, windir, ComSpec,
/// PATHEXT, PSModulePath and PATH, made from GetSystemDirectoryW,
/// GetSystemWindowsDirectoryW and HKLM (`folders`, [`machine_folders`]), not
/// from the environment. An elevated child also gets `folders` themselves (the
/// catalog starts Office's scripts from %ProgramFiles%; TEMP stays the user's,
/// `user_temp` cleans it) and the Windows folders alone as PATH
/// (`Get-PfWinget` finds winget by its checked package path); another one also
/// the inherited PATH after them, where the user's own winget alias is.
pub fn child_environment(
    current: impl Iterator<Item = (OsString, OsString)>,
    system32: &str,
    windows: &str,
    folders: &[(&'static str, String)],
    elevated: bool,
) -> Vec<(OsString, OsString)> {
    const FIXED: [&str; 5] = ["SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH"];
    let mut old_path = OsString::new();
    let mut env: Vec<(OsString, OsString)> = current
        .filter(|(k, v)| {
            let name = k.to_string_lossy();
            if name.eq_ignore_ascii_case("PATH") {
                old_path = v.clone();
            }
            !dropped_variable(&name)
                && !FIXED.contains(&name.to_ascii_uppercase().as_str())
                && !(elevated && folders.iter().any(|(folder, _)| name.eq_ignore_ascii_case(folder)))
        })
        .collect();
    let powershell_dir = format!("{system32}\\WindowsPowerShell\\v1.0");
    let mut path =
        OsString::from(format!("{system32};{windows};{system32}\\Wbem;{powershell_dir};{system32}\\OpenSSH"));
    // Windows' own folder leads, since PowerShell 5.1 puts the user's Documents
    // folder back when the value equals the machine-wide default.
    let mut modules = format!("{powershell_dir}\\Modules");
    if let Some((_, root)) = folders.iter().find(|(name, _)| *name == "ProgramFiles") {
        modules += &format!(";{}", crate::plan::win_join(root, &["WindowsPowerShell", "Modules"]));
    }
    if !elevated && !old_path.is_empty() {
        path.push(";");
        path.push(&old_path);
    }
    if elevated {
        env.extend(folders.iter().map(|(name, folder)| ((*name).into(), folder.into())));
    }
    for (k, v) in [
        ("SystemRoot", windows.to_owned()),
        ("windir", windows.to_owned()),
        ("ComSpec", format!("{system32}\\cmd.exe")),
        ("PATHEXT", ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC".to_owned()),
        ("PSModulePath", modules),
    ] {
        env.push((k.into(), v.into()));
    }
    env.push(("Path".into(), path));
    env
}

/// Lets another thread end the run (`ProcessCanceller`): a cancel before the
/// process starts is remembered, so a click can never be lost to that race.
#[derive(Clone, Default)]
pub struct CancelHandle {
    cancels: Arc<AtomicU32>,
    stopped: Arc<AtomicBool>,
}

impl CancelHandle {
    /// A person's Cancel. One more during the cleanup command ends that too.
    pub fn cancel(&self) {
        self.cancels.fetch_add(1, Ordering::SeqCst);
    }
    /// Nobody waits for the run any more: ends the action, never its cleanup.
    pub fn stop(&self) {
        self.stopped.store(true, Ordering::SeqCst);
    }
    pub fn is_cancelled(&self) -> bool {
        self.count() > 0 || self.stopped.load(Ordering::SeqCst)
    }
    /// Only of [`CancelHandle::cancel`].
    fn count(&self) -> u32 {
        self.cancels.load(Ordering::SeqCst)
    }
}

/// Shows a line to the user (the redaction hook applies to these only; the
/// audit log keeps the full record, like Python).
pub type Redact<'a> = &'a (dyn Fn(&str) -> String + Sync);

#[derive(Default)]
pub struct RunOptions<'a> {
    /// None = [`INACTIVITY_TIMEOUT`] / [`HARD_CAP`] (`action.inactivity_timeout_sec`...).
    pub inactivity: Option<Duration>,
    pub hard_cap: Option<Duration>,
    /// The "already applied?" check (G09), only for mode "run".
    pub check: Option<ExecutionPlan>,
    pub redact: Option<Redact<'a>>,
    /// The executable; None = [`powershell_executable`]. Tests pass a stub;
    /// refused in an elevated process.
    pub program: Option<String>,
}

#[derive(Debug, Default, Clone)]
pub struct RunOutcome {
    pub exit_code: i64,
    /// Persistent lines: no progress redraws, no PFJSON lines.
    pub captured_output: Vec<String>,
    pub pfjson: Vec<Value>,
    pub check_state: Option<&'static str>,
    pub skipped_applied: bool,
    /// The pipe had not reached EOF [`PIPE_DRAIN`] after the process ended.
    pub pipe_held: bool,
}

struct Killer {
    #[cfg(windows)]
    job: Option<crate::win::Job>,
}

impl Killer {
    /// Puts the just-started (suspended) child into a new Job Object and only
    /// then lets it run, so nothing it starts can be outside the job. None
    /// when it could not be resumed: the child is killed, the run failed.
    fn attach(child: &mut Child) -> Option<Killer> {
        #[cfg(windows)]
        {
            // A job Windows refuses (rare: a parent job forbidding nesting) leaves
            // the taskkill fallback, as before; the child must run either way.
            let killer = Killer { job: crate::win::Job::new().filter(|j| j.assign(child)) };
            if child.resume() {
                return Some(killer);
            }
            killer.kill(child);
            let _ = child.wait();
            None
        }
        #[cfg(not(windows))]
        {
            let _ = child;
            Some(Killer {})
        }
    }

    /// `paths.kill_process_tree`.
    fn kill(&self, child: &mut Child) {
        #[cfg(windows)]
        {
            let done = self.job.as_ref().is_some_and(crate::win::Job::terminate);
            if !done {
                let taskkill = crate::win::system_directory()
                    .map(|d| crate::plan::win_join(&d, &["taskkill.exe"]))
                    .unwrap_or_else(|| r"C:\Windows\System32\taskkill.exe".into());
                let args = ["/F", "/T", "/PID", &child.id().to_string()].map(String::from);
                if let Ok(taskkill) = start(&taskkill, &args, Output::Nowhere) {
                    let _ = if taskkill.resume() { taskkill.wait().map(drop) } else { taskkill.kill() };
                }
            }
        }
        let _ = child.kill();
    }
}

/// `subprocess.list2cmdline`, which Python starts every plan with (= the
/// MSVC rules, and std's), with the program always quoted.
pub fn command_line(program: &str, args: &[String]) -> String {
    let mut line = format!("\"{program}\"");
    for arg in args {
        line.push(' ');
        let quoted = arg.is_empty() || arg.contains([' ', '\t']);
        if quoted {
            line.push('"');
        }
        let mut backslashes = 0;
        for c in arg.chars() {
            if c == '"' {
                // The backslashes before a quote are doubled, the quote itself is escaped.
                line.extend(std::iter::repeat_n('\\', backslashes + 1));
            }
            backslashes = if c == '\\' { backslashes + 1 } else { 0 };
            line.push(c);
        }
        if quoted {
            line.extend(std::iter::repeat_n('\\', backslashes));
            line.push('"');
        }
    }
    line
}

#[cfg(windows)]
use crate::win::Process as Child;
#[cfg(not(windows))]
use std::process::Child;

/// Where a child's stdout and stderr go.
enum Output {
    Nowhere,
    /// Both into one pipe.
    Joined(PipeWriter),
    /// stdout, stderr.
    Separate(PipeWriter, PipeWriter),
}

/// Starts `program`, on Windows suspended ([`Killer::attach`] resumes it).
/// stdin is empty. Our copies of the pipes'
/// write ends close here, or EOF would never come.
#[cfg(windows)]
fn start(program: &str, args: &[String], output: Output) -> std::io::Result<Child> {
    use std::os::windows::io::AsHandle;
    let (Some(system32), Some(windows)) = (crate::win::system_directory(), crate::win::windows_directory()) else {
        return Err(std::io::ErrorKind::NotFound.into());
    };
    // The real token, also where a test opted out of the refusal.
    let elevated = crate::win::is_elevated();
    let env = child_environment(std::env::vars_os(), &system32, &windows, &machine_folders(&windows), elevated);
    let line = command_line(program, args);
    let nul = std::fs::File::options().read(true).write(true).open(r"\\.\NUL")?;
    let stdio = match &output {
        Output::Nowhere => [nul.as_handle(); 3],
        Output::Joined(both) => [nul.as_handle(), both.as_handle(), both.as_handle()],
        Output::Separate(out, err) => [nul.as_handle(), out.as_handle(), err.as_handle()],
    };
    crate::win::start_suspended(program, &line, &env, stdio)
}

#[cfg(not(windows))]
fn start(program: &str, args: &[String], output: Output) -> std::io::Result<Child> {
    use std::process::{Command, Stdio};
    let mut cmd = Command::new(program);
    cmd.args(args).stdin(Stdio::null());
    match output {
        Output::Joined(both) => cmd.stdout(both.try_clone()?).stderr(both),
        Output::Separate(out, err) => cmd.stdout(out).stderr(err),
        Output::Nowhere => cmd.stdout(Stdio::null()).stderr(Stdio::null()),
    };
    cmd.spawn()
}

/// The exit code as Python sees it: Windows' DWORD, unsigned (`exit -1` = 4294967295).
#[cfg(windows)]
fn exit_code(code: u32) -> i64 {
    i64::from(code)
}

#[cfg(not(windows))]
fn exit_code(status: std::process::ExitStatus) -> i64 {
    use std::os::unix::process::ExitStatusExt;
    status.code().map_or_else(|| -i64::from(status.signal().unwrap_or(1)), i64::from)
}

enum Piece {
    Data(Vec<u8>),
    End,
    Failed,
}

struct Sink<'a, 'b> {
    out: RunOutcome,
    emit: &'b mut dyn FnMut(&str),
    redact: Option<Redact<'a>>,
    kept_bytes: usize,
}

/// The line that replaces everything past [`MAX_CAPTURED_BYTES`] in the audit text.
pub const TRUNCATED_MARKER: &str = "[PortableFix] Further output not kept in the audit log (over 1 MiB).";

impl Sink<'_, '_> {
    fn say(&mut self, line: &str, keep: bool) {
        if keep && self.kept_bytes <= MAX_CAPTURED_BYTES {
            self.kept_bytes += line.len() + 1;
            let fits = self.kept_bytes <= MAX_CAPTURED_BYTES;
            self.out.captured_output.push(if fits { line.to_owned() } else { TRUNCATED_MARKER.to_owned() });
        }
        match self.redact {
            Some(redact) => (self.emit)(&redact(line)),
            None => (self.emit)(line),
        }
    }

    /// One cleaned, non-empty output segment (`PlanRun.run`'s loop body).
    fn line(&mut self, line: &str, real: bool) {
        if real && is_pfjson(line) {
            // Machine-readable records (G02/G05): kept out of the console and the audit text.
            if self.out.pfjson.len() < MAX_PFJSON_RECORDS {
                self.out.pfjson.extend(parse_pfjson(line));
            }
            return;
        }
        self.say(line, real);
    }
}

/// Runs `plan` to completion on this thread, passing every live line to `emit`.
pub fn run(plan: &ExecutionPlan, opts: &RunOptions, cancel: &CancelHandle, emit: &mut dyn FnMut(&str)) -> RunOutcome {
    let mut sink = Sink { out: RunOutcome::default(), emit, redact: opts.redact, kept_bytes: 0 };
    let Some(args) = plan.args.as_ref() else {
        sink.say(&format!("[DRY-RUN] {}", plan.display_command), true);
        return sink.out;
    };
    let elevated = elevated();
    let stub = || (elevated && opts.program.is_some()).then(|| "an elevated process starts only PowerShell".into());
    if let Some(why) = refusal(plan, elevated).or_else(stub) {
        sink.say(&format!("[PortableFix] Refused: {why}."), false);
        sink.out.exit_code = REFUSED_EXIT_CODE;
        return sink.out;
    }
    let Some(program) = opts.program.clone().or_else(powershell_executable) else {
        sink.say("[PortableFix] PowerShell was not found on this system.", false);
        sink.out.exit_code = POWERSHELL_NOT_FOUND_EXIT_CODE;
        return sink.out;
    };
    if let (Some(check), "run") = (&opts.check, plan.mode) {
        if run_check(check, opts, cancel, &mut sink.out) == "APPLIED" {
            sink.out.skipped_applied = true;
            sink.say("[PortableFix] Already applied - nothing to do (state check: APPLIED). Skipped.", true);
            return sink.out;
        }
    }
    if cancel.is_cancelled() {
        sink.say("[PortableFix] Action cancelled by user.", false);
        sink.out.exit_code = CANCELLED_EXIT_CODE;
        return sink.out;
    }
    let inactivity = opts.inactivity.unwrap_or(INACTIVITY_TIMEOUT);
    let hard_cap = opts.hard_cap.unwrap_or(HARD_CAP);
    let result = run_process(&program, args, inactivity, hard_cap, cancel, &mut |line, real| sink.line(line, real));
    sink.out.pipe_held = result.pipe_held;
    let code = match result.end {
        End::NotStarted => {
            sink.say("[PortableFix] PowerShell was not found on this system.", false);
            POWERSHELL_NOT_FOUND_EXIT_CODE
        }
        End::Failed => -1,
        End::TimedOut => {
            sink.say("[PortableFix] Action timed out and was terminated.", false);
            cleanup(plan, &program, cancel, &mut |l| sink.say(l, false));
            TIMEOUT_EXIT_CODE
        }
        End::Exited(_) if cancel.is_cancelled() => {
            sink.say("[PortableFix] Action cancelled by user.", false);
            cleanup(plan, &program, cancel, &mut |l| sink.say(l, false));
            CANCELLED_EXIT_CODE
        }
        End::Exited(code) => {
            if code == 0 {
                if let (Some(check), "run") = (&opts.check, plan.mode) {
                    // Asked again after the change: check_state is what is in place now (G09 drift).
                    run_check(check, opts, cancel, &mut sink.out);
                }
            }
            code
        }
    };
    sink.out.exit_code = code;
    sink.out
}

/// `PlanRun._check`: APPLIED / NOT_APPLIED / UNKNOWN (UNKNOWN on any failure).
fn run_check(check: &ExecutionPlan, opts: &RunOptions, cancel: &CancelHandle, out: &mut RunOutcome) -> &'static str {
    let opts = RunOptions {
        inactivity: Some(CHECK_INACTIVITY),
        hard_cap: Some(CHECK_HARD_CAP),
        program: opts.program.clone(),
        ..Default::default()
    };
    let result = run(check, &opts, cancel, &mut |_| {});
    let state = if result.exit_code == 0 { parse_check_state(&result.captured_output) } else { "UNKNOWN" };
    out.check_state = Some(state);
    state
}

enum End {
    NotStarted,
    Failed,
    TimedOut,
    Exited(i64),
}

struct ProcessResult {
    end: End,
    pipe_held: bool,
}

/// One process: output read on a helper thread, watched from this one.
fn run_process(
    program: &str,
    args: &[String],
    inactivity: Duration,
    hard_cap: Duration,
    cancel: &CancelHandle,
    on_line: &mut dyn FnMut(&str, bool),
) -> ProcessResult {
    let not_started = ProcessResult { end: End::NotStarted, pipe_held: false };
    let Ok((mut reader, writer)) = std::io::pipe() else { return not_started };
    let Ok(mut child) = start(program, args, Output::Joined(writer)) else { return not_started };
    let Some(killer) = Killer::attach(&mut child) else { return ProcessResult { end: End::Failed, pipe_held: false } };
    let (tx, rx) = mpsc::sync_channel(QUEUED_CHUNKS);
    // shortcut: a reader blocked on a pipe an orphan holds stays behind as a
    // detached thread until the orphan ends - one per such run, as in Python.
    std::thread::spawn(move || {
        let mut buf = vec![0u8; READ_CHUNK_SIZE];
        loop {
            let piece = match reader.read(&mut buf) {
                Ok(0) => Piece::End,
                Ok(n) => Piece::Data(buf[..n].to_vec()),
                Err(e) if e.kind() == std::io::ErrorKind::BrokenPipe => Piece::End,
                Err(_) => Piece::Failed,
            };
            let last = !matches!(piece, Piece::Data(_));
            if tx.send(piece).is_err() || last {
                return;
            }
        }
    });
    let started = Instant::now();
    let mut last_activity = started;
    let mut segmenter = Some(Segmenter::default());
    let (mut killed, mut timed_out, mut eof) = (false, false, false);
    let mut exited_at: Option<Instant> = None;
    let mut status = None;
    loop {
        if !eof {
            match rx.recv_timeout(POLL) {
                Ok(Piece::Data(chunk)) => {
                    let segments = segmenter.as_mut().expect("until EOF").feed(&chunk);
                    if !segments.is_empty() {
                        last_activity = Instant::now();
                    }
                    for (segment, real) in segments {
                        let line = clean_line(&segment);
                        if !line.is_empty() {
                            on_line(&line, real);
                        }
                    }
                }
                Ok(Piece::End) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                    eof = true;
                    if let Some(rest) = segmenter.take().and_then(Segmenter::finish) {
                        last_activity = Instant::now();
                        let line = clean_line(&rest);
                        if !line.is_empty() {
                            on_line(&line, true);
                        }
                    }
                }
                Ok(Piece::Failed) => {
                    killer.kill(&mut child);
                    let _ = child.wait();
                    return ProcessResult { end: End::Failed, pipe_held: false };
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
        } else {
            std::thread::sleep(POLL);
        }
        let now = Instant::now();
        if !killed && cancel.is_cancelled() {
            killer.kill(&mut child);
            killed = true;
        }
        if !killed && (now - last_activity > inactivity || now - started > hard_cap) {
            timed_out = true;
            killer.kill(&mut child);
            killed = true;
        }
        if status.is_none() {
            match child.try_wait() {
                Ok(Some(s)) => status = Some(s),
                Ok(None) => {}
                Err(_) => {
                    killer.kill(&mut child);
                    let _ = child.wait();
                    return ProcessResult { end: End::Failed, pipe_held: false };
                }
            }
        }
        if let Some(s) = status {
            let exited = *exited_at.get_or_insert(now);
            let pipe_held = !eof && now - exited >= PIPE_DRAIN;
            if eof || pipe_held {
                let end = if timed_out { End::TimedOut } else { End::Exited(exit_code(s)) };
                return ProcessResult { end, pipe_held };
            }
        }
    }
}

/// How a [`run_bounded`] process ended.
#[derive(Debug, Clone, Default)]
pub struct Finished {
    pub exit_code: i64,
    /// At most [`MAX_CAPTURED_BYTES`] of each; the rest is read and dropped.
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
    /// Cancel was asked for (the process may still have ended by itself).
    pub cancelled: bool,
}

#[derive(Debug, Clone)]
pub enum RunError {
    /// The time was over and the whole process tree was ended; with the
    /// stdout it gave until then.
    TimedOut(Vec<u8>),
    NotStarted(String),
}

pub type RunResult = Result<Finished, RunError>;

/// [`run_bounded`] starts Windows' own tools only: PowerShell, or a file
/// directly in System32 (some of its subfolders are writable by a user).
fn is_system_tool(program: &str) -> bool {
    #[cfg(windows)]
    return powershell_executable().is_some_and(|p| p.eq_ignore_ascii_case(program))
        || crate::win::system_directory().is_some_and(|dir| {
            let path = std::path::Path::new(program);
            path.file_name().and_then(|n| n.to_str()).is_some_and(|name| {
                crate::plan::win_join(&dir, &[name]).eq_ignore_ascii_case(program) && !name.contains(':')
            })
        });
    #[cfg(not(windows))]
    std::path::Path::new(program).is_absolute()
}

/// `paths.run_bounded(capture_output=True)`: a system tool the app itself
/// starts (the restore point, `reg save`), stdin empty, stdout and stderr
/// apart. A timeout or a Cancel ends the whole tree.
///
/// Not behind [`refusal`]: these commands need administrator rights and have
/// no catalog. `argv` must be text built into the program - never anything
/// from the catalog, which belongs in [`run`].
pub fn run_bounded(argv: &[String], timeout: Duration, cancel: &CancelHandle) -> RunResult {
    let not_started = |e: std::io::Error| RunError::NotStarted(e.to_string());
    let Some((program, args)) = argv.split_first().filter(|(program, _)| is_system_tool(program)) else {
        return Err(RunError::NotStarted(format!("{:?} is not a Windows tool in System32", argv.first())));
    };
    let (stdout, out_writer) = std::io::pipe().map_err(not_started)?;
    let (stderr, err_writer) = std::io::pipe().map_err(not_started)?;
    let mut child = start(program, args, Output::Separate(out_writer, err_writer)).map_err(not_started)?;
    let Some(killer) = Killer::attach(&mut child) else {
        return Err(RunError::NotStarted("the process could not be resumed".into()));
    };
    let (stdout, stderr) = (Captured::read(stdout), Captured::read(stderr));
    let started = Instant::now();
    let mut killed = false;
    let exit_code = loop {
        match child.try_wait() {
            Ok(Some(status)) => break exit_code(status),
            Ok(None) => {}
            Err(_) => {
                killer.kill(&mut child);
                break -1;
            }
        }
        if !killed && cancel.is_cancelled() {
            killer.kill(&mut child);
            killed = true;
        }
        if started.elapsed() > timeout {
            killer.kill(&mut child);
            return Err(RunError::TimedOut(stdout.take(Instant::now() + PIPE_DRAIN)));
        }
        std::thread::sleep(Duration::from_millis(50));
    };
    // One PIPE_DRAIN for both: a grandchild may hold them open.
    let until = Instant::now() + PIPE_DRAIN;
    let (stdout, stderr) = (stdout.take(until), stderr.take(until));
    Ok(Finished { exit_code, stdout, stderr, cancelled: cancel.is_cancelled() })
}

/// A pipe read on its own thread, as the output arrives.
struct Captured {
    data: Arc<Mutex<Vec<u8>>>,
    /// Disconnects at EOF.
    ended: mpsc::Receiver<()>,
}

impl Captured {
    fn read(mut pipe: std::io::PipeReader) -> Captured {
        let data = Arc::new(Mutex::new(Vec::new()));
        let (open, ended) = mpsc::channel::<()>();
        let kept = data.clone();
        // shortcut: as in run_process, a pipe an orphan holds keeps this thread until the orphan ends.
        std::thread::spawn(move || {
            let _open = open;
            let mut buf = vec![0u8; READ_CHUNK_SIZE];
            while let Ok(n @ 1..) = pipe.read(&mut buf) {
                let mut kept = kept.lock().expect("no panic while held");
                let room = MAX_CAPTURED_BYTES - kept.len();
                kept.extend_from_slice(&buf[..n.min(room)]);
            }
        });
        Captured { data, ended }
    }

    /// What came until EOF, or until `until` when a grandchild holds the pipe.
    fn take(self, until: Instant) -> Vec<u8> {
        let _ = self.ended.recv_timeout(until.saturating_duration_since(Instant::now()));
        std::mem::take(&mut *self.data.lock().expect("no panic while held"))
    }
}

/// `PlanRun._cleanup`: the cleanup_command after a kill, at most
/// [`CLEANUP_TIMEOUT`], ended early by a further Cancel.
fn cleanup(plan: &ExecutionPlan, program: &str, cancel: &CancelHandle, say: &mut dyn FnMut(&str)) {
    let Some(args) = plan.cleanup_args.as_ref() else { return };
    say(&format!("[PortableFix] Cleaning up after termination (at most {} s)...", CLEANUP_TIMEOUT.as_secs()));
    let cancels_before = cancel.count();
    let Ok(mut child) = start(program, args, Output::Nowhere) else {
        say("[PortableFix] Cleanup after termination did not finish.");
        return;
    };
    let Some(killer) = Killer::attach(&mut child) else {
        say("[PortableFix] Cleanup after termination did not finish.");
        return;
    };
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                say(&format!("[PortableFix] Cleanup after termination finished (exit {}).", exit_code(status)));
                return;
            }
            Ok(None) if started.elapsed() > CLEANUP_TIMEOUT => break,
            Ok(None) => {}
            Err(_) => break,
        }
        if cancel.count() > cancels_before {
            // run_bounded's canceller: the tree ends, the exit code is reported.
            killer.kill(&mut child);
            let code = child.wait().map(exit_code).unwrap_or(-1);
            say(&format!("[PortableFix] Cleanup after termination finished (exit {code})."));
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    killer.kill(&mut child);
    let _ = child.wait();
    say("[PortableFix] Cleanup after termination did not finish.");
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Provenance, RiskLevel};

    fn plan(risk: Option<RiskLevel>, provenance: Provenance) -> ExecutionPlan {
        ExecutionPlan { mode: "run", args: Some(vec![]), risk, provenance, ..Default::default() }
    }

    #[test]
    fn an_elevated_process_runs_only_a_verified_catalog() {
        for risk in [None, Some(RiskLevel::Safe), Some(RiskLevel::Destructive)] {
            // Accepting the risk does not replace the verification.
            let unverified = plan(risk, Provenance::default()).accept_risk(RiskLevel::Destructive);
            assert!(refusal(&unverified, true).unwrap().contains("elevated"), "{risk:?}");
            assert_eq!(refusal(&unverified, false), None, "{risk:?}");
        }
        for trusted in [Provenance::SIGNED, Provenance::PROTECTED_INSTALL] {
            assert_eq!(refusal(&plan(None, trusted), true), None, "check, items, preview");
            assert_eq!(refusal(&plan(Some(RiskLevel::Safe), trusted), true), None);
        }
    }

    #[test]
    fn above_safe_needs_the_risk_accepted() {
        use RiskLevel::{Destructive, Moderate, RequiresReboot, Safe};
        // `cli._RISK_RANK`: REQUIRES_REBOOT counts as MODERATE.
        for (risk, accepted, runs) in [
            (Safe, None, true),
            (Moderate, None, false),
            (RequiresReboot, None, false),
            (Destructive, None, false),
            (Moderate, Some(Safe), false),
            (Moderate, Some(Moderate), true),
            (RequiresReboot, Some(Moderate), true),
            (Destructive, Some(Moderate), false),
            (Destructive, Some(RequiresReboot), false),
            (Destructive, Some(Destructive), true),
        ] {
            for elevated in [false, true] {
                let plan = plan(Some(risk), Provenance::SIGNED);
                let plan = ExecutionPlan { accepted_risk: accepted, ..plan };
                let why = refusal(&plan, elevated);
                assert_eq!(why.is_none(), runs, "{risk:?} accepted {accepted:?}: {why:?}");
                assert!(why.is_none_or(|w| w.contains(risk.as_str())));
            }
        }
    }

    #[test]
    fn the_command_line_is_quoted_like_list2cmdline() {
        for (arg, want) in [
            ("-Command", "-Command"),
            ("", "\"\""),
            ("a b", "\"a b\""),
            ("a\tb", "\"a\tb\""),
            (r"C:\x\", r"C:\x\"),
            (r"C:\x y\", "\"C:\\x y\\\\\""),
            (r#"a"b"#, r#"a\"b"#),
            (r#"a\"b c\\"#, "\"a\\\\\\\"b c\\\\\\\\\""),
        ] {
            assert_eq!(command_line("p", &[arg.into()]), format!("\"p\" {want}"), "{arg:?}");
        }
    }

    #[test]
    fn the_child_environment_is_sanitized() {
        let current = [
            ("Path", r"C:\evil;C:\Users\u\AppData\Local\Microsoft\WindowsApps"),
            ("SystemRoot", r"C:\evil"),
            ("PATHEXT", ".PS1;.EXE"),
            ("PSModulePath", r"C:\evil\Modules"),
            ("COR_ENABLE_PROFILING", "1"),
            ("cor_profiler_path", r"C:\evil\x.dll"),
            ("COMPlus_ETWEnabled", "0"),
            ("APPDOMAIN_MANAGER_ASM", "evil"),
            ("__COMPAT_LAYER", "RunAsInvoker"),
            ("COR_PROF\u{131}LER_PATH", r"C:\evil\x.dll"),
            ("P\u{17f}ModulePath", r"C:\evil\Modules"),
            ("TEMP", r"C:\Users\u\AppData\Local\Temp"),
            ("USERNAME", "u"),
            ("PROGRAMFILES", r"C:\evil"),
            ("programdata", r"C:\evil"),
            ("SystemDrive", "E:"),
        ]
        .map(|(k, v)| (OsString::from(k), OsString::from(v)));
        let build = |elevated| {
            let folders =
                [("ProgramFiles", r"C:\Program Files"), ("ProgramData", r"C:\ProgramData"), ("SystemDrive", "C:")]
                    .map(|(name, folder)| (name, folder.to_owned()));
            child_environment(current.clone().into_iter(), r"C:\Windows\system32", r"C:\Windows", &folders, elevated)
        };
        let path_of = |env: &[(OsString, OsString)]| {
            env.iter().find(|(k, _)| k == "Path").unwrap().1.to_string_lossy().into_owned()
        };
        let env = build(true);
        let windows_only = r"C:\Windows\system32;C:\Windows;C:\Windows\system32\Wbem;C:\Windows\system32\WindowsPowerShell\v1.0;C:\Windows\system32\OpenSSH";
        assert_eq!(path_of(&env), windows_only);
        assert_eq!(
            path_of(&build(false)),
            format!(r"{windows_only};C:\evil;C:\Users\u\AppData\Local\Microsoft\WindowsApps")
        );
        assert!(env.iter().all(|(k, _)| k.to_str().unwrap().is_ascii()));
        let get = |name: &str| {
            let found: Vec<_> = env.iter().filter(|(k, _)| k.eq_ignore_ascii_case(name)).collect();
            assert!(found.len() <= 1, "{name} twice");
            found.first().map(|(_, v)| v.to_string_lossy().into_owned())
        };
        for gone in ["COR_ENABLE_PROFILING", "cor_profiler_path", "COMPlus_ETWEnabled"] {
            assert_eq!(get(gone), None, "{gone}");
        }
        assert_eq!(get("APPDOMAIN_MANAGER_ASM"), None);
        assert_eq!(get("__COMPAT_LAYER"), None);
        assert_eq!(get("SystemRoot").as_deref(), Some(r"C:\Windows"));
        assert_eq!(get("windir").as_deref(), Some(r"C:\Windows"));
        assert_eq!(get("ComSpec").as_deref(), Some(r"C:\Windows\system32\cmd.exe"));
        assert!(get("PATHEXT").unwrap().starts_with(".COM;.EXE"));
        assert_eq!(
            get("PSModulePath").as_deref(),
            Some(r"C:\Windows\system32\WindowsPowerShell\v1.0\Modules;C:\Program Files\WindowsPowerShell\Modules")
        );
        assert_eq!(get("TEMP").as_deref(), Some(r"C:\Users\u\AppData\Local\Temp"));
        assert_eq!(get("USERNAME").as_deref(), Some("u"));
        assert_eq!(get("ProgramFiles").as_deref(), Some(r"C:\Program Files"));
        assert_eq!(get("ProgramData").as_deref(), Some(r"C:\ProgramData"));
        assert_eq!(get("SystemDrive").as_deref(), Some("C:"));
        assert!(build(false).contains(&("programdata".into(), r"C:\evil".into())), "only an elevated child");
    }

    #[test]
    fn a_machine_folder_never_comes_from_the_environment() {
        for (text, want) in [
            (r"%systemdrive%\ProgramData", r"D:\ProgramData"),
            (r"E:\Data", r"E:\Data"),
            ("", r"D:\Default"),
            (r"%TEMP%\x", r"D:\Default"),
        ] {
            assert_eq!(machine_folder(text, "D:", r"\Default"), want, "{text}");
        }
    }

    #[test]
    fn captured_output_and_pfjson_are_bounded() {
        let mut emitted = 0usize;
        let mut emit = |_: &str| emitted += 1;
        let mut sink = Sink { out: RunOutcome::default(), emit: &mut emit, redact: None, kept_bytes: 0 };
        let line = "x".repeat(1000);
        for _ in 0..2000 {
            sink.line(&line, true);
        }
        for _ in 0..(MAX_PFJSON_RECORDS + 10) {
            sink.line("PFJSON:{\"a\":1}", true);
        }
        let kept: usize = sink.out.captured_output.iter().map(|l| l.len() + 1).sum();
        assert!(kept <= MAX_CAPTURED_BYTES + TRUNCATED_MARKER.len() + 1, "{kept}");
        assert_eq!(sink.out.captured_output.last().map(String::as_str), Some(TRUNCATED_MARKER));
        assert_eq!(sink.out.captured_output.iter().filter(|l| *l == TRUNCATED_MARKER).count(), 1);
        assert_eq!(sink.out.pfjson.len(), MAX_PFJSON_RECORDS);
        drop(sink);
        assert_eq!(emitted, 2000, "every line is still shown");
    }

    #[test]
    fn powershell_is_system32_or_nothing() {
        // Never a bare name a PATH (or pfx.exe's folder) search could resolve.
        if let Some(exe) = powershell_executable() {
            assert!(std::path::Path::new(&exe).is_absolute(), "{exe}");
            assert!(exe.to_lowercase().ends_with(r"\system32\windowspowershell\v1.0\powershell.exe"), "{exe}");
        } else if cfg!(windows) {
            panic!("Windows PowerShell 5.1 is on every supported Windows");
        }
    }

    /// Review M2: if pfx dies mid-run (panic=abort, a killed console), the job
    /// handle closes without Drop and KILL_ON_JOB_CLOSE ends the whole tree;
    /// a normal end lets a deliberately started program live on.
    #[cfg(windows)]
    #[test]
    fn a_dead_pfx_takes_the_tree_with_it() {
        let ping = |n: &str| {
            let system32 = crate::win::system_directory().unwrap();
            let args = ["-n", n, "127.0.0.1"].map(String::from);
            let mut child = start(&format!("{system32}\\PING.EXE"), &args, Output::Nowhere).expect("ping starts");
            let killer = Killer::attach(&mut child).expect("resumed");
            (child, killer)
        };
        let gone_within = |child: &mut Child, secs: u64| {
            let until = Instant::now() + Duration::from_secs(secs);
            while Instant::now() < until {
                if child.try_wait().unwrap().is_some() {
                    return true;
                }
                std::thread::sleep(Duration::from_millis(100));
            }
            false
        };
        let (mut crashed, killer) = ping("60");
        killer.job.expect("a job").close_as_if_crashed();
        assert!(gone_within(&mut crashed, 5), "the child outlived its dead parent's job");

        let (mut normal, killer) = ping("60");
        drop(killer);
        assert!(!gone_within(&mut normal, 2), "a normal end must not kill the child");
        let _ = normal.kill();
        let _ = normal.wait();
    }
}

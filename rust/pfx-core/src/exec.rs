//! Running a plan (`executor.PlanRun`, `ProcessCanceller`,
//! `paths.powershell_executable`, `paths.run_bounded`): one PowerShell
//! process, its output read as it arrives, a watchdog for hangs, Cancel,
//! the cleanup command after a kill, and the state check before and after.
//!
//! The same rules as Python, in the same order:
//! * stdout and stderr share one pipe; stdin is inherited (the cleanup gets
//!   none); no console window (CREATE_NO_WINDOW);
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
//!
//! The executable and its arguments come from [`crate::plan`]; nothing here
//! builds command text.
#![allow(clippy::disallowed_types, clippy::disallowed_methods)] // the one module that starts processes

use crate::output::{clean_line, is_pfjson, parse_check_state, parse_pfjson, Segmenter, READ_CHUNK_SIZE};
use crate::plan::ExecutionPlan;
use crate::value::Value;
use std::io::Read;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant};

pub const TIMEOUT_EXIT_CODE: i64 = -2;
pub const CANCELLED_EXIT_CODE: i64 = -3;
pub const POWERSHELL_NOT_FOUND_EXIT_CODE: i64 = -4;
pub const INACTIVITY_TIMEOUT: Duration = Duration::from_secs(300);
pub const HARD_CAP: Duration = Duration::from_secs(7200);
pub const CHECK_INACTIVITY: Duration = Duration::from_secs(60);
pub const CHECK_HARD_CAP: Duration = Duration::from_secs(120);
pub const CLEANUP_TIMEOUT: Duration = Duration::from_secs(120);
/// `paths.PIPE_DRAIN_SEC`.
pub const PIPE_DRAIN: Duration = Duration::from_secs(5);
const POLL: Duration = Duration::from_millis(250);

/// `paths.powershell_executable()`: System32's Windows PowerShell 5.1 when it
/// is there, else the bare name (a PATH lookup) - never %PATH% first.
pub fn powershell_executable() -> String {
    #[cfg(windows)]
    let system32 = crate::win::system_directory().or_else(|| {
        std::env::var("SystemRoot").or_else(|_| std::env::var("WINDIR")).ok().map(|r| format!("{r}\\System32"))
    });
    #[cfg(not(windows))]
    let system32: Option<String> = None;
    if let Some(dir) = system32 {
        let candidate = crate::plan::win_join(&dir, &["WindowsPowerShell", "v1.0", "powershell.exe"]);
        if std::path::Path::new(&candidate).is_file() {
            return candidate;
        }
    }
    "powershell".into()
}

/// Lets another thread end the run (`ProcessCanceller`): a cancel before the
/// process starts is remembered, so a click can never be lost to that race.
#[derive(Clone, Default)]
pub struct CancelHandle(Arc<AtomicU32>);

impl CancelHandle {
    pub fn cancel(&self) {
        self.0.fetch_add(1, Ordering::SeqCst);
    }
    fn count(&self) -> u32 {
        self.0.load(Ordering::SeqCst)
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
    /// The executable; None = [`powershell_executable`]. Tests pass a stub.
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
            if crate::win::resume_process(child.id()) {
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
                let _ = Command::new(taskkill)
                    .args(["/F", "/T", "/PID", &child.id().to_string()])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .creation_flags(CREATE_NO_WINDOW)
                    .status();
            }
        }
        let _ = child.kill();
    }
}

#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
/// Started suspended: [`Killer::attach`] resumes it once the job holds it.
#[cfg(windows)]
const CREATE_SUSPENDED: u32 = 0x0000_0004;

fn command(program: &str, args: &[String]) -> Command {
    let mut cmd = Command::new(program);
    cmd.args(args);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
    cmd
}

/// The exit code as Python sees it: Windows' DWORD, unsigned (`exit -1` = 4294967295).
fn exit_code(status: std::process::ExitStatus) -> i64 {
    #[cfg(windows)]
    return status.code().map_or(-1, |c| i64::from(c as u32));
    #[cfg(not(windows))]
    {
        use std::os::unix::process::ExitStatusExt;
        status.code().map_or_else(|| -i64::from(status.signal().unwrap_or(1)), i64::from)
    }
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
}

impl Sink<'_, '_> {
    fn say(&mut self, line: &str, keep: bool) {
        if keep {
            self.out.captured_output.push(line.to_owned());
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
            if let Some(payload) = parse_pfjson(line) {
                self.out.pfjson.push(payload);
            }
            return;
        }
        self.say(line, real);
    }
}

/// Runs `plan` to completion on this thread, passing every live line to `emit`.
pub fn run(plan: &ExecutionPlan, opts: &RunOptions, cancel: &CancelHandle, emit: &mut dyn FnMut(&str)) -> RunOutcome {
    let mut sink = Sink { out: RunOutcome::default(), emit, redact: opts.redact };
    let Some(args) = plan.args.as_ref() else {
        sink.say(&format!("[DRY-RUN] {}", plan.display_command), true);
        return sink.out;
    };
    let program = opts.program.clone().unwrap_or_else(powershell_executable);
    if let (Some(check), "run") = (&opts.check, plan.mode) {
        if run_check(check, &program, cancel, &mut sink.out) == "APPLIED" {
            sink.out.skipped_applied = true;
            sink.say("[PortableFix] Already applied - nothing to do (state check: APPLIED). Skipped.", true);
            return sink.out;
        }
        if cancel.count() > 0 {
            sink.say("[PortableFix] Action cancelled by user.", false);
            sink.out.exit_code = CANCELLED_EXIT_CODE;
            return sink.out;
        }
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
        End::Exited(_) if cancel.count() > 0 => {
            sink.say("[PortableFix] Action cancelled by user.", false);
            cleanup(plan, &program, cancel, &mut |l| sink.say(l, false));
            CANCELLED_EXIT_CODE
        }
        End::Exited(code) => {
            if code == 0 {
                if let (Some(check), "run") = (&opts.check, plan.mode) {
                    // Asked again after the change: check_state is what is in place now (G09 drift).
                    run_check(check, &program, cancel, &mut sink.out);
                }
            }
            code
        }
    };
    sink.out.exit_code = code;
    sink.out
}

/// `PlanRun._check`: APPLIED / NOT_APPLIED / UNKNOWN (UNKNOWN on any failure).
fn run_check(check: &ExecutionPlan, program: &str, cancel: &CancelHandle, out: &mut RunOutcome) -> &'static str {
    let opts = RunOptions {
        inactivity: Some(CHECK_INACTIVITY),
        hard_cap: Some(CHECK_HARD_CAP),
        program: Some(program.to_owned()),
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
    let Ok(writer_err) = writer.try_clone() else { return not_started };
    let mut cmd = command(program, args);
    cmd.stdout(writer).stderr(writer_err);
    let spawned = cmd.spawn();
    // Our copies of the pipe's write end must close now, or EOF never comes.
    drop(cmd);
    let Ok(mut child) = spawned else { return not_started };
    let Some(killer) = Killer::attach(&mut child) else { return ProcessResult { end: End::Failed, pipe_held: false } };
    let (tx, rx) = mpsc::channel();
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
        if !killed && cancel.count() > 0 {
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

/// `PlanRun._cleanup`: the cleanup_command after a kill, at most
/// [`CLEANUP_TIMEOUT`], ended early by a further Cancel.
fn cleanup(plan: &ExecutionPlan, program: &str, cancel: &CancelHandle, say: &mut dyn FnMut(&str)) {
    let Some(args) = plan.cleanup_args.as_ref() else { return };
    say(&format!("[PortableFix] Cleaning up after termination (at most {} s)...", CLEANUP_TIMEOUT.as_secs()));
    let cancels_before = cancel.count();
    let mut cmd = command(program, args);
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let Ok(mut child) = cmd.spawn() else {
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

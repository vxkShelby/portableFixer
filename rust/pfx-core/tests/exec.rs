//! The executor against stub children (cmd.exe on Windows, sh elsewhere):
//! output, exit codes, the held pipe, timeouts that end the whole tree,
//! Cancel before and during a run, the cleanup command and the state check.
//! The tree-kill tests are Windows-only: there the Job Object is what ends
//! a grandchild that holds the pipe.

use pfx_core::exec::{
    self, CancelHandle, RunOptions, CANCELLED_EXIT_CODE, POWERSHELL_NOT_FOUND_EXIT_CODE, REFUSED_EXIT_CODE,
    TIMEOUT_EXIT_CODE,
};
use pfx_core::model::RiskLevel;
use pfx_core::plan::{build_execution_plan, ExecutionPlan, PlanInputs};
use std::time::{Duration, Instant};

/// (program, args) running `script` in the platform shell. cmd.exe takes the
/// rest of its command line verbatim, so the words go as separate arguments
/// (none has a space, so none gets quoted).
fn shell(script: &str) -> (String, Vec<String>) {
    if cfg!(windows) {
        let mut args = vec!["/d".to_owned(), "/c".to_owned()];
        args.extend(script.split_whitespace().map(String::from));
        (std::env::var("ComSpec").unwrap_or_else(|_| r"C:\Windows\System32\cmd.exe".into()), args)
    } else {
        ("/bin/sh".into(), vec!["-c".into(), script.into()])
    }
}

fn plan(script: &str) -> (ExecutionPlan, String) {
    let (program, args) = shell(script);
    (ExecutionPlan::stub(script, args, None), program)
}

fn run_with(script: &str, opts: RunOptions, cancel: &CancelHandle) -> (exec::RunOutcome, Vec<String>, Duration) {
    // Hosted runners are elevated; exec::run refuses there unless a test opts out.
    exec::allow_elevated_for_tests();
    let (plan, program) = plan(script);
    let opts = RunOptions { program: Some(program), ..opts };
    let mut shown = Vec::new();
    let started = Instant::now();
    let out = exec::run(&plan, &opts, cancel, &mut |l| shown.push(l.to_owned()));
    (out, shown, started.elapsed())
}

fn run(script: &str) -> (exec::RunOutcome, Vec<String>, Duration) {
    run_with(script, RunOptions::default(), &CancelHandle::default())
}

/// A command that prints `text` and nothing else.
fn echo(text: &str) -> String {
    if cfg!(windows) {
        format!("echo {text}")
    } else {
        format!("echo '{text}'")
    }
}

#[test]
fn output_pfjson_and_exit_code() {
    // Windows: through PowerShell itself, quoting as a real plan is quoted.
    let lines = "echo one; echo 'PFJSON:{\"undo\":{\"id\":\"A\"}}'; echo PFJSON:not-json; echo two; exit 3";
    let (plan, program) = if cfg!(windows) {
        let args = ["-NoProfile", "-NonInteractive", "-Command", lines].map(String::from).to_vec();
        (ExecutionPlan::stub(lines, args, None), exec::powershell_executable().expect("System32 PowerShell"))
    } else {
        plan(lines)
    };
    let opts = RunOptions { program: Some(program), ..Default::default() };
    let mut shown = Vec::new();
    exec::allow_elevated_for_tests();
    let out = exec::run(&plan, &opts, &CancelHandle::default(), &mut |l| shown.push(l.to_owned()));
    assert_eq!(out.exit_code, 3);
    assert_eq!(out.captured_output, ["one", "two"]);
    assert_eq!(shown, ["one", "two"]);
    assert_eq!(out.pfjson.len(), 1);
    assert!(!out.pipe_held);
}

#[test]
fn dry_run_runs_nothing() {
    let plan = build_execution_plan("Remove-Item x", true, &PlanInputs::default()).unwrap();
    let mut shown = Vec::new();
    let out = exec::run(&plan, &RunOptions::default(), &CancelHandle::default(), &mut |l| shown.push(l.to_owned()));
    assert_eq!((out.exit_code, shown), (0, vec!["[DRY-RUN] Remove-Item x".to_owned()]));
}

#[test]
fn run_itself_refuses_an_action_above_safe() {
    // Review M3: the gate is in exec::run, not only in the CLI.
    let marker = std::env::temp_dir().join(format!("pfx-refused-{}.txt", std::process::id()));
    let (plan, program) = plan(&format!("echo ran> {}", marker.display()));
    let plan = plan.stub_risk(RiskLevel::Moderate);
    let opts = RunOptions { program: Some(program), ..Default::default() };
    let mut shown = Vec::new();
    exec::allow_elevated_for_tests();
    let out = exec::run(&plan, &opts, &CancelHandle::default(), &mut |l| shown.push(l.to_owned()));
    assert_eq!(out.exit_code, REFUSED_EXIT_CODE);
    assert!(shown[0].starts_with("[PortableFix] Refused: the action is MODERATE"), "{shown:?}");
    assert!(!marker.exists(), "the refused plan ran");
    // With the risk accepted the same (stub) plan runs.
    let out = exec::run(&plan.accept_risk(RiskLevel::Moderate), &opts, &CancelHandle::default(), &mut |_| {});
    assert_eq!(out.exit_code, 0);
    assert!(marker.exists());
    let _ = std::fs::remove_file(&marker);
}

#[test]
fn a_missing_program_is_powershell_not_found() {
    let (plan, _) = plan("x");
    let opts = RunOptions { program: Some("/nonexistent/pfx-no-such-program".into()), ..Default::default() };
    let mut shown = Vec::new();
    exec::allow_elevated_for_tests();
    let out = exec::run(&plan, &opts, &CancelHandle::default(), &mut |l| shown.push(l.to_owned()));
    assert_eq!(out.exit_code, POWERSHELL_NOT_FOUND_EXIT_CODE);
    assert_eq!(shown, ["[PortableFix] PowerShell was not found on this system."]);
    assert!(out.captured_output.is_empty());
}

#[test]
fn a_grandchild_holding_the_pipe_does_not_hold_the_run() {
    // The grandchild keeps the inherited pipe ~12 s; the run must end about
    // PIPE_DRAIN after the shell exits, with what came before kept.
    let script = if cfg!(windows) {
        "echo before& start /b ping -n 13 127.0.0.1 >nul& echo after".to_owned()
    } else {
        "echo before; (sleep 12 &); echo after".to_owned()
    };
    let (out, _, took) = run(&script);
    assert_eq!(out.exit_code, 0);
    assert_eq!(out.captured_output, ["before", "after"]);
    assert!(out.pipe_held, "the pipe was still open");
    assert!(took < Duration::from_secs(10), "ended {took:?} after start");
}

/// The window checks one action while it runs another: runs that start at the
/// same moment must not take each other's output pipe away. (A process-wide
/// sweep of HANDLE_FLAG_INHERIT did: the child then had no stdout, and cmd's
/// `echo` failed with exit code 1.)
#[test]
fn runs_started_together_keep_their_output() {
    let lost: Vec<String> = std::thread::scope(|scope| {
        let threads: Vec<_> = (0..8)
            .map(|n| {
                scope.spawn(move || {
                    (0..25)
                        .map(|i| (format!("t{n}-{i}"), run(&echo(&format!("t{n}-{i}"))).0))
                        .filter(|(text, out)| out.exit_code != 0 || out.captured_output != [text.clone()])
                        .map(|(text, out)| format!("{text}: exit {} {:?}", out.exit_code, out.captured_output))
                        .collect::<Vec<_>>()
                })
            })
            .collect();
        threads.into_iter().flat_map(|t| t.join().unwrap()).collect()
    });
    assert!(lost.is_empty(), "{} of 200 runs lost their output: {lost:?}", lost.len());
}

#[test]
fn cancel_before_the_start_is_not_lost() {
    let cancel = CancelHandle::default();
    cancel.cancel();
    let stopped = CancelHandle::default();
    stopped.stop();
    let marker = std::env::temp_dir().join(format!("pfx-never-{}.txt", std::process::id()));
    for cancel in [cancel, stopped] {
        let (out, shown, _) = run_with(&format!("echo x> {}", marker.display()), RunOptions::default(), &cancel);
        assert_eq!(out.exit_code, CANCELLED_EXIT_CODE);
        assert_eq!(shown, ["[PortableFix] Action cancelled by user."]);
        assert!(!marker.exists(), "the action was started");
    }
}

#[test]
fn inactivity_times_out() {
    let script = if cfg!(windows) { "ping -n 30 127.0.0.1 >nul" } else { "sleep 30" };
    let opts = RunOptions { inactivity: Some(Duration::from_secs(1)), ..Default::default() };
    let (out, shown, took) = run_with(script, opts, &CancelHandle::default());
    assert_eq!(out.exit_code, TIMEOUT_EXIT_CODE);
    assert_eq!(shown, ["[PortableFix] Action timed out and was terminated."]);
    assert!(took < Duration::from_secs(10), "{took:?}");
}

#[test]
fn the_check_skips_an_applied_change() {
    let (check, program) = plan(&echo("APPLIED"));
    let opts = RunOptions { check: Some(check), program: Some(program), ..Default::default() };
    let (out, shown, _) = run_with(&echo("must not run"), opts, &CancelHandle::default());
    assert_eq!(out.exit_code, 0);
    assert!(out.skipped_applied);
    assert_eq!(out.check_state, Some("APPLIED"));
    assert_eq!(shown, ["[PortableFix] Already applied - nothing to do (state check: APPLIED). Skipped."]);
}

#[test]
fn the_check_runs_again_after_a_change() {
    let (check, program) = plan(&echo("not_applied"));
    let opts = RunOptions { check: Some(check), program: Some(program), ..Default::default() };
    let (out, _, _) = run_with(&echo("changed"), opts, &CancelHandle::default());
    assert_eq!((out.exit_code, out.skipped_applied, out.check_state), (0, false, Some("NOT_APPLIED")));
    assert_eq!(out.captured_output, ["changed"]);
}

#[test]
fn the_redaction_hook_masks_what_is_shown_only() {
    let redact = |l: &str| l.replace("secret", "<x>");
    let opts = RunOptions { redact: Some(&redact), ..Default::default() };
    let (out, shown, _) = run_with(&echo("a secret"), opts, &CancelHandle::default());
    assert_eq!(shown, ["a <x>"]);
    assert_eq!(out.captured_output, ["a secret"], "the audit text keeps the full record");
}

#[cfg(windows)]
mod windows {
    use super::*;
    use pfx_core::plan::ItemsFile;

    #[test]
    fn exit_codes_are_unsigned_like_python() {
        assert_eq!(run("exit -1").0.exit_code, 4294967295);
    }

    #[test]
    fn utf16_output_is_decoded() {
        let (out, _, _) = run("cmd /u /d /c echo Prípad č. 5");
        assert_eq!(out.captured_output, ["Prípad č. 5"]);
    }

    #[test]
    fn a_timeout_ends_the_whole_tree() {
        // The grandchild writes into the pipe every second; if only cmd.exe
        // were killed it would hold the pipe for ~60 s (pipe_held).
        let opts = RunOptions { hard_cap: Some(Duration::from_secs(2)), ..Default::default() };
        let (out, _, took) =
            run_with("start /b ping -n 60 127.0.0.1& ping -n 60 127.0.0.1", opts, &CancelHandle::default());
        assert_eq!(out.exit_code, TIMEOUT_EXIT_CODE);
        assert!(!out.pipe_held, "a grandchild survived the kill");
        assert!(took < Duration::from_secs(10), "{took:?}");
    }

    #[test]
    fn cancel_ends_the_tree_and_runs_the_cleanup() {
        let marker = std::env::temp_dir().join(format!("pfx-cleanup-{}.txt", std::process::id()));
        let _ = std::fs::remove_file(&marker);
        let script = "start /b ping -n 60 127.0.0.1& ping -n 60 127.0.0.1";
        let (program, args) = shell(script);
        let cleanup = shell(&format!("echo cleaned> {}", marker.display())).1;
        let plan = ExecutionPlan::stub(script, args, Some(cleanup));
        let cancel = CancelHandle::default();
        let canceller = cancel.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(2));
            canceller.cancel();
        });
        let mut shown = Vec::new();
        let started = Instant::now();
        let opts = RunOptions { program: Some(program), ..Default::default() };
        exec::allow_elevated_for_tests();
        let out = exec::run(&plan, &opts, &cancel, &mut |l| shown.push(l.to_owned()));
        assert_eq!(out.exit_code, CANCELLED_EXIT_CODE);
        assert!(!out.pipe_held, "a grandchild survived the cancel");
        assert!(started.elapsed() < Duration::from_secs(15));
        let tail: Vec<&str> = shown.iter().rev().take(3).rev().map(String::as_str).collect();
        assert_eq!(
            tail,
            [
                "[PortableFix] Action cancelled by user.",
                "[PortableFix] Cleaning up after termination (at most 120 s)...",
                "[PortableFix] Cleanup after termination finished (exit 0).",
            ]
        );
        assert!(marker.is_file(), "the cleanup command ran");
        let _ = std::fs::remove_file(&marker);
    }

    /// What comes while the cleanup command runs, after a Cancel or a timeout:
    /// the parent going away leaves it alone, one more Cancel ends it.
    #[test]
    fn only_a_further_cancel_ends_the_cleanup() {
        exec::allow_elevated_for_tests();
        for (timeout, again) in [(false, false), (true, false), (false, true), (true, true)] {
            let (program, args) = shell("ping -n 60 127.0.0.1");
            let plan = ExecutionPlan::stub("x", args, Some(shell("ping -n 4 127.0.0.1").1));
            let cancel = CancelHandle::default();
            let hard_cap = Duration::from_secs(if timeout { 1 } else { 60 });
            let opts = RunOptions { program: Some(program), hard_cap: Some(hard_cap), ..Default::default() };
            let (canceller, mut last) = (cancel.clone(), String::new());
            let out = exec::run(&plan, &opts, &cancel, &mut |line| {
                last = line.to_owned();
                let later = canceller.clone();
                if line.contains("Cleaning up") {
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_secs(1));
                        if again {
                            later.cancel()
                        } else {
                            later.stop()
                        }
                    });
                } else if !timeout && !line.starts_with("[PortableFix]") && !canceller.is_cancelled() {
                    canceller.cancel();
                }
            });
            assert_eq!(out.exit_code, if timeout { TIMEOUT_EXIT_CODE } else { CANCELLED_EXIT_CODE });
            let whole = last == "[PortableFix] Cleanup after termination finished (exit 0).";
            assert_eq!(whole, !again, "timeout {timeout}, another Cancel {again}: {last}");
        }
    }

    #[test]
    fn a_grandchild_started_at_once_is_in_the_job_too() {
        // The child starts suspended and runs only once the job holds it: a
        // grandchild it starts in its very first instant must die with it.
        let opts = RunOptions { hard_cap: Some(Duration::ZERO), ..Default::default() };
        let (out, _, took) =
            run_with("start /b ping -n 60 127.0.0.1& ping -n 60 127.0.0.1", opts, &CancelHandle::default());
        assert_eq!(out.exit_code, TIMEOUT_EXIT_CODE);
        assert!(!out.pipe_held, "a grandchild escaped the job");
        assert!(took < Duration::from_secs(10), "{took:?}");
    }

    /// Review L12 (was Suspected): PowerShell refuses a hashtable literal with
    /// keys that differ only in case at PARSE time, so one such step would
    /// stop the whole undo.ps1. `undo::clean_prior` now refuses those keys.
    #[test]
    fn powershell_rejects_case_duplicate_hashtable_keys() {
        let exe = exec::powershell_executable().unwrap();
        let script = "$h = @{ Name = 1; name = 2 }; Write-Output reached";
        let args = ["-NoProfile", "-NonInteractive", "-Command", script].map(String::from).to_vec();
        let plan = ExecutionPlan::stub(script, args, None);
        let opts = RunOptions { program: Some(exe), ..Default::default() };
        exec::allow_elevated_for_tests();
        let out = exec::run(&plan, &opts, &CancelHandle::default(), &mut |_| {});
        assert_ne!(out.exit_code, 0);
        assert!(!out.captured_output.iter().any(|l| l == "reached"), "{:?}", out.captured_output);
        assert!(out.captured_output.iter().any(|l| l.contains("Duplicate keys")), "{:?}", out.captured_output);
    }

    fn run_items(command: &str, path: &std::path::Path) -> exec::RunOutcome {
        let items = ItemsFile { path: path.display().to_string(), ids: vec!["a b".into(), "{G}".into()] };
        let inputs = PlanInputs { items: Some(&items), ..Default::default() };
        let plan = build_execution_plan(command, false, &inputs).unwrap();
        exec::allow_elevated_for_tests();
        exec::run(&plan, &RunOptions::default(), &CancelHandle::default(), &mut |_| {})
    }

    #[test]
    fn a_swapped_items_file_stops_the_command() {
        let path = std::env::temp_dir().join(format!("pfx-items-\u{17e}\u{161}-{}.txt", std::process::id()));
        let command = "Write-Output ('RAN ' + ($__pfItems -join '|'))";
        std::fs::write(&path, "a b\n{G}\n").unwrap();
        let out = run_items(command, &path);
        assert_eq!((out.exit_code, out.captured_output), (0, vec!["RAN a b|{G}".to_owned()]));
        std::fs::write(&path, "a b\nother\n").unwrap();
        let swapped = run_items(command, &path);
        std::fs::remove_file(&path).unwrap();
        // The refusal names the file, whatever letters the folder has.
        let shown = path.display().to_string();
        for out in [swapped, run_items(command, &path)] {
            assert_eq!(out.exit_code, 1);
            assert!(
                matches!(&out.captured_output[..], [line] if line.contains("the action was not run") && line.contains(&*shown)),
                "{:?}",
                out.captured_output
            );
        }
    }

    fn tool(name: &str, args: &[&str]) -> Vec<String> {
        let dir = pfx_core::win::system_directory().unwrap();
        std::iter::once(format!("{dir}\\{name}")).chain(args.iter().map(|a| a.to_string())).collect()
    }

    #[test]
    fn a_bounded_run_keeps_stdout_and_stderr_apart() {
        let argv = tool("cmd.exe", &["/d", "/c", "echo", "out&", "echo", "err>&2&", "exit", "3"]);
        let out = exec::run_bounded(&argv, Duration::from_secs(30), &CancelHandle::default()).unwrap();
        let text = |b: &[u8]| String::from_utf8_lossy(b).trim().to_owned();
        assert_eq!((out.exit_code, text(&out.stdout), text(&out.stderr)), (3, "out".into(), "err".into()));
        assert!(!out.cancelled);
    }

    /// The child echoes only when it could not be ended: a marker file shows
    /// whether anything of the tree went on after the timeout or the cancel.
    #[test]
    fn a_bounded_run_ends_the_whole_tree_on_timeout_and_cancel() {
        for cancelled in [false, true] {
            let marker = std::env::temp_dir().join(format!("pfx-bounded-{cancelled}-{}.txt", std::process::id()));
            let inner = format!("ping -n 6 127.0.0.1 >nul& echo alive> {}", marker.display());
            let mut argv = tool("cmd.exe", &["/d", "/c", "echo", "begun&", "start", "/b", "cmd", "/d", "/c"]);
            argv.push(inner);
            argv.extend(["&", "ping", "-n", "60", "127.0.0.1"].map(String::from));
            let cancel = CancelHandle::default();
            let canceller = cancel.clone();
            if cancelled {
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(1));
                    canceller.cancel();
                });
            }
            let started = Instant::now();
            let result = exec::run_bounded(&argv, Duration::from_secs(if cancelled { 60 } else { 1 }), &cancel);
            assert!(started.elapsed() < Duration::from_secs(5), "{result:?}");
            match result {
                Ok(out) => assert!(cancelled && out.cancelled && out.exit_code != 0, "{out:?}"),
                Err(exec::RunError::TimedOut(stdout)) => {
                    assert!(!cancelled && stdout.starts_with(b"begun"), "{stdout:?}")
                }
                Err(e) => panic!("{e:?}"),
            }
            std::thread::sleep(Duration::from_secs(8));
            assert!(!marker.exists(), "a grandchild outlived the run (cancelled: {cancelled})");
        }
    }

    #[test]
    fn a_bounded_run_starts_only_windows_tools() {
        let dir = pfx_core::win::system_directory().unwrap();
        let exe = std::env::current_exe().unwrap().display().to_string();
        for program in [
            "cmd.exe".to_owned(),
            exe,
            format!("{dir}\\spool\\drivers\\color\\x.exe"),
            format!("{dir}\\..\\explorer.exe"),
            format!("{dir}\\cmd.exe:x.exe"),
        ] {
            let result =
                exec::run_bounded(std::slice::from_ref(&program), Duration::from_secs(5), &CancelHandle::default());
            assert!(matches!(&result, Err(exec::RunError::NotStarted(why)) if why.contains("System32")), "{program}");
        }
    }

    #[test]
    fn powershell_is_found_in_system32() {
        let exe = exec::powershell_executable().unwrap().to_lowercase();
        assert!(exe.ends_with(r"\system32\windowspowershell\v1.0\powershell.exe"), "{exe}");
    }
}

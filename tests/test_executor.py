import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

from portablefix.executor import POWERSHELL_PREFIX, ActionRunner, _clean_line, build_execution_plan
from portablefix import executor as executor_module
from portablefix.paths import system_tool


def test_clean_line_strips_embedded_null_bytes():
    assert _clean_line("Y\x00o\x00u\x00 \x00m\x00u\x00s\x00t\x00\n") == "You must"


def test_clean_line_passes_through_normal_text_unchanged():
    assert _clean_line("normal output line\n") == "normal output line"


def test_build_execution_plan_dry_run():
    plan = build_execution_plan("Write-Output 'hi'", dry_run=True)
    assert plan.mode == "dry_run"
    assert plan.display_command == "Write-Output 'hi'"
    assert plan.argv is None


def test_build_execution_plan_real_run():
    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    assert plan.mode == "run"
    assert plan.argv == POWERSHELL_PREFIX + [
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output 'hi'"
    ]


def test_build_execution_plan_real_run_forces_utf8_but_keeps_display_command_clean():
    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    assert plan.argv[-1] == "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output 'hi'"
    assert plan.display_command == "Write-Output 'hi'"


def test_build_execution_plan_without_temp_protect_is_byte_identical_to_before():
    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    plan_explicit_none = build_execution_plan("Write-Output 'hi'", dry_run=False, temp_protect=None)
    assert plan.argv == POWERSHELL_PREFIX + [
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output 'hi'"
    ]
    assert plan_explicit_none.argv == plan.argv


def test_build_execution_plan_with_temp_protect_prepends_escaped_variable_assignment():
    plan = build_execution_plan(
        "Write-Output 'hi'", dry_run=False, temp_protect=Path("C:/Users/O'Brien/PortableFix")
    )
    assert plan.argv == POWERSHELL_PREFIX + [
        "$__pfProtect = 'C:\\Users\\O''Brien\\PortableFix'; "
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output 'hi'"
    ]
    assert plan.display_command == "Write-Output 'hi'"


def test_action_runner_dry_run_emits_without_subprocess(qtbot):
    plan = build_execution_plan("Write-Output 'hi'", dry_run=True)
    runner = ActionRunner(plan)
    with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
        runner.start()
    assert blocker.args == [0]
    assert runner.captured_output == ["[DRY-RUN] Write-Output 'hi'"]


def test_action_runner_real_run_executes_powershell(qtbot):
    plan = build_execution_plan("Write-Output 'hello-from-test'", dry_run=False)
    runner = ActionRunner(plan)
    with qtbot.waitSignal(runner.finished_with_code, timeout=10000) as blocker:
        runner.start()
    assert blocker.args == [0]
    assert any("hello-from-test" in line for line in runner.captured_output)


def test_action_runner_emits_sentinel_code_on_read_error(qtbot):
    class FakeStdout:
        def fileno(self):
            return 99

    class FakeProcess:
        stdout = FakeStdout()
        returncode = 0

        def wait(self):
            return self.returncode

        def kill(self):
            pass

    reads = [b"first line\n", None]

    def fake_read(fd, size):
        assert fd == 99
        chunk = reads.pop(0)
        if chunk is None:
            raise OSError("boom")
        return chunk

    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    runner = ActionRunner(plan)
    killed = []
    with patch("portablefix.executor.subprocess.Popen", return_value=FakeProcess()):
        with patch("portablefix.executor.os.read", side_effect=fake_read),              patch("portablefix.executor.kill_process_tree", side_effect=killed.append):
            with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
                runner.start()
    assert blocker.args == [-1]
    assert runner.captured_output == ["first line"]
    # Research C5: the whole tree, not just powershell.exe.
    assert len(killed) == 1


def test_action_runner_splits_progress_on_bare_carriage_return(qtbot):
    class FakeStdout:
        def fileno(self):
            return 7

    class FakeProcess:
        stdout = FakeStdout()
        returncode = 0

        def wait(self):
            return self.returncode

        def kill(self):
            pass

    reads = [b"10%\r20%\r30%\n", b""]

    def fake_read(fd, size):
        return reads.pop(0)

    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    runner = ActionRunner(plan)
    lines = []
    runner.output_line.connect(lines.append)
    with patch("portablefix.executor.subprocess.Popen", return_value=FakeProcess()):
        with patch("portablefix.executor.os.read", side_effect=fake_read):
            with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
                runner.start()
    assert blocker.args == [0]
    # Every tick is shown live (so DISM/chkdsk-style progress stays visible)...
    assert lines == ["10%", "20%", "30%"]
    # ...but only the newline-terminated line is a real, persistent line of
    # output - the bare-\r progress redraws don't bloat the audit log/report.
    assert runner.captured_output == ["30%"]


def test_action_runner_keeps_real_line_when_crlf_splits_across_chunks(qtbot):
    class FakeStdout:
        def fileno(self):
            return 7

    class FakeProcess:
        stdout = FakeStdout()
        returncode = 0

        def wait(self):
            return self.returncode

        def kill(self):
            pass

    # "Progress: 50%\r\nDone\n" arriving split so the \r and \n land in
    # separate os.read() chunks - the \r must not be misread as a bare
    # progress redraw just because its \n hadn't arrived yet.
    reads = [b"Progress: 50%\r", b"\nDone\n", b""]

    def fake_read(fd, size):
        return reads.pop(0)

    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    runner = ActionRunner(plan)
    lines = []
    runner.output_line.connect(lines.append)
    with patch("portablefix.executor.subprocess.Popen", return_value=FakeProcess()):
        with patch("portablefix.executor.os.read", side_effect=fake_read):
            with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
                runner.start()
    assert blocker.args == [0]
    assert lines == ["Progress: 50%", "Done"]
    assert runner.captured_output == ["Progress: 50%", "Done"]


def test_action_runner_cancel_kills_process_and_reports_cancelled_code(qtbot):
    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan)
    results = []
    runner.finished_with_code.connect(results.append)
    runner.start()
    qtbot.waitUntil(lambda: runner._process is not None, timeout=5000)
    runner.cancel()
    qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.CANCELLED_EXIT_CODE


def test_action_runner_reports_sentinel_code_when_powershell_not_found(qtbot):
    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    runner = ActionRunner(plan)
    lines = []
    runner.output_line.connect(lines.append)
    with patch("portablefix.executor.subprocess.Popen", side_effect=FileNotFoundError("no powershell")):
        with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
            runner.start()
    assert blocker.args == [ActionRunner.POWERSHELL_NOT_FOUND_EXIT_CODE]
    assert any("PowerShell was not found" in line for line in lines)


def test_action_runner_watchdog_kills_process_after_inactivity_timeout(qtbot):
    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan)
    results = []
    runner.finished_with_code.connect(results.append)
    with patch.object(executor_module, "INACTIVITY_TIMEOUT_SEC", 0.2):
        with patch.object(executor_module, "WATCHDOG_POLL_SEC", 0.1):
            runner.start()
            qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.TIMEOUT_EXIT_CODE


def test_action_runner_uses_per_action_inactivity_timeout_override(qtbot):
    # A per-action override must win even though the module-level default
    # (300s) is left untouched - this is what lets a long-running action
    # (e.g. Office Online Repair) get a longer watchdog than everything else.
    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan, inactivity_timeout_sec=0.2)
    results = []
    runner.finished_with_code.connect(results.append)
    with patch.object(executor_module, "WATCHDOG_POLL_SEC", 0.1):
        runner.start()
        qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.TIMEOUT_EXIT_CODE


def test_action_runner_honors_an_explicit_zero_second_inactivity_override(qtbot):
    # `0 or DEFAULT` would silently discard an explicit 0-second override -
    # this asserts it actually times out fast instead of falling back to the
    # real 300s default (which would make this test hang for 5 minutes).
    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan, inactivity_timeout_sec=0)
    results = []
    runner.finished_with_code.connect(results.append)
    with patch.object(executor_module, "WATCHDOG_POLL_SEC", 0.1):
        runner.start()
        qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.TIMEOUT_EXIT_CODE


def test_action_runner_honors_an_explicit_hard_cap_override(qtbot):
    # A per-action hard_cap_sec override must trip even while the command
    # stays "active" (keeps producing output, so the inactivity timeout
    # never fires) - this is what an action like a long-running disk wipe
    # needs: a higher ceiling than the global default, not a bypass of it.
    plan = build_execution_plan(
        "for ($i = 0; $i -lt 100; $i++) { Write-Output $i; Start-Sleep -Milliseconds 50 }",
        dry_run=False,
    )
    runner = ActionRunner(plan, inactivity_timeout_sec=300, hard_cap_sec=0)
    results = []
    runner.finished_with_code.connect(results.append)
    with patch.object(executor_module, "WATCHDOG_POLL_SEC", 0.1):
        runner.start()
        qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.TIMEOUT_EXIT_CODE


def test_powershell_executable_prefers_the_absolute_system_path(tmp_path, monkeypatch):
    # A corrupted PATH on a broken machine made every action (and the
    # updater) report "PowerShell not found" while powershell.exe sat in
    # its standard location the whole time.
    from portablefix.executor import powershell_executable

    exe = tmp_path / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setenv("SystemRoot", str(tmp_path))

    assert powershell_executable() == str(exe)


def test_powershell_executable_falls_back_to_path_lookup(tmp_path, monkeypatch):
    from portablefix.executor import powershell_executable

    monkeypatch.setenv("SystemRoot", str(tmp_path))  # no powershell.exe under it
    monkeypatch.delenv("WINDIR", raising=False)

    assert powershell_executable() == "powershell"


# --- Cancel / timeout end the whole process tree (research F1) --------------


class _FakeProcess:
    pid = 4242

    def __init__(self):
        self.killed = False

    def kill(self):
        self.killed = True


def _taskkill_calls(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)

    monkeypatch.setattr(executor_module.subprocess, "run", fake_run)
    return calls


def test_cancel_kills_the_whole_process_tree(monkeypatch):
    calls = _taskkill_calls(monkeypatch)
    run = executor_module.PlanRun(build_execution_plan("x", dry_run=False))
    run.process = _FakeProcess()
    run.cancel()
    assert calls == [[system_tool("taskkill"), "/F", "/T", "/PID", "4242"]]
    assert run.process.killed  # the plain kill stays as the fallback
    assert run.cancel_requested


def test_watchdog_timeout_kills_the_whole_process_tree(monkeypatch):
    calls = _taskkill_calls(monkeypatch)
    monkeypatch.setattr(executor_module, "WATCHDOG_POLL_SEC", 0.01)
    run = executor_module.PlanRun(build_execution_plan("x", dry_run=False), inactivity_timeout_sec=0)
    run.process = _FakeProcess()
    run._watchdog()
    assert calls == [[system_tool("taskkill"), "/F", "/T", "/PID", "4242"]]
    assert run.process.killed
    assert run._timed_out


def test_kill_process_tree_still_kills_when_taskkill_is_unavailable(monkeypatch):
    def broken(argv, **kwargs):
        raise FileNotFoundError("taskkill")

    monkeypatch.setattr(executor_module.subprocess, "run", broken)
    process = _FakeProcess()
    executor_module.kill_process_tree(process)
    assert process.killed


def _sleeper_plan(code: str = "import time; time.sleep(60)"):
    import sys

    return executor_module.ExecutionPlan("run", "sleeper", [sys.executable, "-c", code])


def test_cancel_that_lands_before_the_process_is_stored_still_kills_it(monkeypatch):
    # Research C5: cancel() between the state check and `self.process = ...`
    # sees no process and kills nothing - the run itself must catch it.
    run = executor_module.PlanRun(_sleeper_plan())
    real_popen = subprocess.Popen
    killed = []
    real_kill = executor_module.kill_process_tree

    def popen_then_cancel(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        if not run.cancel_requested:  # taskkill's own Popen comes through here too
            run.cancel()  # self.process is still None here
        return process

    monkeypatch.setattr(executor_module.subprocess, "Popen", popen_then_cancel)
    monkeypatch.setattr(executor_module, "kill_process_tree", lambda p, **kw: (killed.append(p.pid), real_kill(p)))
    started = time.monotonic()
    assert run.run() == executor_module.CANCELLED_EXIT_CODE
    assert time.monotonic() - started < 30
    assert killed == [run.process.pid]


def test_a_crash_while_reading_output_kills_the_whole_tree(monkeypatch):
    run = executor_module.PlanRun(_sleeper_plan("print('x', flush=True); import time; time.sleep(60)"))
    killed = []
    real_kill = executor_module.kill_process_tree
    monkeypatch.setattr(executor_module, "kill_process_tree", lambda p, **kw: (killed.append(p.pid), real_kill(p)))

    def emit(line):
        raise RuntimeError("boom")

    assert run.run(emit) == -1
    assert killed == [run.process.pid]


def _pid_alive(pid: int) -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).stdout
    return str(pid) in out


def test_cancel_ends_a_child_started_by_the_command():
    # The tool a fix runs (DISM, sfc, a scanner) is a child of powershell.exe;
    # Popen.kill() used to leave it running after "Cancel".
    command = (
        "$c = Start-Process -PassThru -WindowStyle Hidden powershell.exe "
        "-ArgumentList '-NoProfile','-Command','Start-Sleep -Seconds 60'; "
        "Write-Output ('CHILD:' + $c.Id); Start-Sleep -Seconds 60"
    )
    run = executor_module.PlanRun(build_execution_plan(command, dry_run=False))
    done = threading.Thread(target=run.run, daemon=True)
    done.start()
    child = None
    try:
        deadline = time.monotonic() + 30
        while child is None and time.monotonic() < deadline:
            child = next((int(l[6:]) for l in list(run.captured_output) if l.startswith("CHILD:")), None)
            time.sleep(0.1)
        assert child is not None, run.captured_output
        assert _pid_alive(child)
        run.cancel()
        done.join(timeout=30)
        assert not done.is_alive()
        deadline = time.monotonic() + 10
        while _pid_alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _pid_alive(child)
    finally:
        run.cancel()
        if child is not None and _pid_alive(child):
            subprocess.run(["taskkill", "/F", "/PID", str(child)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)

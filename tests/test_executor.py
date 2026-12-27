import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

from portablefix.executor import POWERSHELL_PREFIX, ActionRunner, _clean_line, build_execution_plan
from portablefix import executor as executor_module
from portablefix import paths as paths_module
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
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "$__pfProtect = 'C:\\Users\\O''Brien\\PortableFix'; Write-Output 'hi'"
    ]
    assert plan.display_command == "Write-Output 'hi'"


def test_action_runner_dry_run_emits_without_subprocess(qtbot, action_runner):
    runner = action_runner("Write-Output 'hi'", dry_run=True)
    with qtbot.waitSignal(runner.finished_with_code, timeout=2000) as blocker:
        runner.start()
    assert blocker.args == [0]
    assert runner.captured_output == ["[DRY-RUN] Write-Output 'hi'"]


def test_action_runner_real_run_executes_powershell(qtbot, action_runner):
    runner = action_runner("Write-Output 'hello-from-test'")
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

        def poll(self):
            return None  # the output's EOF ends the run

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

        def poll(self):
            return None  # the output's EOF ends the run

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

        def poll(self):
            return None  # the output's EOF ends the run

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


def test_action_runner_cancel_kills_process_and_reports_cancelled_code(qtbot, action_runner):
    runner = action_runner("Write-Output 'going'; Start-Sleep -Seconds 30; Write-Output 'done'")
    results, lines = [], []
    runner.finished_with_code.connect(results.append)
    runner.output_line.connect(lines.append)
    runner.start()
    qtbot.waitUntil(lambda: "going" in lines, timeout=15000)
    runner.cancel()
    qtbot.waitUntil(lambda: len(results) == 1, timeout=10000)
    assert results[0] == ActionRunner.CANCELLED_EXIT_CODE
    assert "done" not in lines


def test_action_runner_ends_a_silent_and_an_endless_command_at_its_own_limits(qtbot, action_runner, monkeypatch):
    monkeypatch.setattr(executor_module, "WATCHDOG_POLL_SEC", 0.1)
    for command, limits in (
        ("Start-Sleep -Seconds 60", {"inactivity_timeout_sec": 1}),
        ("while ($true) { Write-Output 'tick'; Start-Sleep -Milliseconds 100 }", {"hard_cap_sec": 3}),
    ):
        runner = action_runner(command, **limits)
        with qtbot.waitSignal(runner.finished_with_code, timeout=20000) as blocker:
            runner.start()
        assert blocker.args == [ActionRunner.TIMEOUT_EXIT_CODE]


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
    monkeypatch.setattr(paths_module, "_system32_dir", lambda: str(tmp_path / "System32"))

    assert powershell_executable() == str(exe)


def test_powershell_executable_falls_back_to_path_lookup(tmp_path, monkeypatch):
    from portablefix.executor import powershell_executable

    monkeypatch.setattr(paths_module, "_system32_dir", lambda: str(tmp_path))  # no powershell.exe under it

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


def test_temp_protect_with_a_typographic_apostrophe_reaches_the_command_intact():
    # Research K8: PowerShell also ends a '...' string at ’ - a profile like
    # C:\Users\D’Arcy made the whole command a parse error.
    path = Path("C:/Users/D’Arcy/PortableFix")
    run = executor_module.PlanRun(build_execution_plan("Write-Output $__pfProtect", dry_run=False, temp_protect=path))
    assert run.run() == 0
    assert run.captured_output == [str(path)]


def test_utf16_output_from_sfc_is_decoded_and_its_verdict_kept(monkeypatch):
    # Research M3: sfc.exe writes UTF-16LE with "\r\r\n" line ends; all of it
    # used to count as progress redraws and never reached the report.
    reads = [
        "Prefix line\n".encode("utf-8"),
        "Overenie 5 % dokončené.\r".encode("utf-16-le"),
        "Overenie 100 % dokončené.\r\r\n".encode("utf-16-le"),
        "Ochrana prostriedkov nenašla porušenia.\r\r\n".encode("utf-16-le"),
        "Защита ресурсов Windows не обнаружила нарушений.\r\r\n".encode("utf-16-le"),
        "After\n".encode("utf-8"),
        b"",
    ]
    monkeypatch.setattr(executor_module.os, "read", lambda fd, size: reads.pop(0))
    segments = list(executor_module._iter_output_segments(0))
    assert segments == [
        ("Prefix line", True),
        ("Overenie 5 % dokončené.", False),
        ("Overenie 100 % dokončené.", True),
        ("Ochrana prostriedkov nenašla porušenia.", True),
        ("Защита ресурсов Windows не обнаружила нарушений.", True),
        ("After", True),
    ]


def test_run_ends_when_the_process_ends_although_a_child_keeps_the_pipe(tmp_path):
    # Research K5: a process the command started outlives it holding the
    # inherited stdout - reading to EOF hung the batch for good.
    import sys

    pid_file = tmp_path / "orphan.pid"
    code = (
        "import subprocess, sys; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], stdout=sys.stdout); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid)); print('done', flush=True)"
    )
    run = executor_module.PlanRun(executor_module.ExecutionPlan("run", "orphan", [sys.executable, "-c", code]))
    started = time.monotonic()
    try:
        assert run.run() == 0
        # Well short of the orphan's 120 s (slack for a loaded machine).
        assert time.monotonic() - started < 60
        assert run.captured_output == ["done"]
    finally:
        if pid_file.exists():
            subprocess.run(["taskkill", "/F", "/PID", pid_file.read_text()], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)


def test_a_killed_command_gets_its_cleanup_command(tmp_path, monkeypatch):
    # Research M2: taskkill /F skips the command's own finally, so a killed
    # cipher /w left C:\EFSTMPWP filling the drive.
    import sys

    marker = tmp_path / "cleaned"
    plan = executor_module.ExecutionPlan(
        "run", "sleeper", [sys.executable, "-c", "import time; time.sleep(60)"],
        cleanup_argv=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
    )
    monkeypatch.setattr(executor_module, "WATCHDOG_POLL_SEC", 0.1)
    lines = []
    assert executor_module.PlanRun(plan, inactivity_timeout_sec=0).run(lines.append) == executor_module.TIMEOUT_EXIT_CODE
    assert marker.exists()
    assert any("Cleanup after termination finished" in line for line in lines)


def test_build_execution_plan_carries_the_cleanup_command():
    plan = build_execution_plan("x", dry_run=False, cleanup_command="Remove-Item y")
    assert plan.cleanup_argv == POWERSHELL_PREFIX + ["[Console]::OutputEncoding=[Text.Encoding]::UTF8; Remove-Item y"]
    assert build_execution_plan("x", dry_run=True, cleanup_command="Remove-Item y").cleanup_argv is None


def test_cleanup_command_gets_the_same_prelude_as_its_command():
    # C2-12: a cleanup using $__pfProtect or a variable saw $null.
    plan = build_execution_plan(
        "x", dry_run=False, temp_protect=Path("C:/PF"), variables={"pfFolder": "C:/F"}, cleanup_command="Remove-Item y",
    )
    prelude = plan.argv[-1].removesuffix("x")
    assert "$pfFolder = " in prelude and "$__pfProtect = " in prelude
    assert plan.cleanup_argv[-1] == prelude + "Remove-Item y"


def test_a_command_gets_the_shared_helpers_it_calls_and_shows_without_them():
    # Review A1: one copy of each helper (portablefix/ps_helpers.py), put in
    # front of the commands that call it - display and DRY-RUN stay the
    # catalog text.
    from portablefix.ps_helpers import HELPERS

    command = "$v = Get-PfVal 'HKLM:\\X' 'Y'"
    plan = build_execution_plan(command, dry_run=False, temp_protect=Path("C:/PF"))
    assert plan.argv[-1] == (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $__pfProtect = 'C:\\PF'; " + HELPERS["Get-PfVal"] + "; " + command
    )
    assert plan.display_command == command
    assert build_execution_plan(command, dry_run=True).display_command == command
    cleanup = build_execution_plan("x", dry_run=False, cleanup_command="$null = Remove-PfSafe $p")
    assert HELPERS["Remove-PfSafe"] in cleanup.cleanup_argv[-1]


def test_a_second_cancel_ends_a_running_cleanup(monkeypatch):
    # C2-12: the cleanup ran for up to 120 s with no way to stop it.
    import sys
    import threading

    plan = executor_module.ExecutionPlan(
        "run", "sleeper", [sys.executable, "-c", "import time; time.sleep(60)"],
        cleanup_argv=[sys.executable, "-c", "import time; time.sleep(60)"],
    )
    run = executor_module.PlanRun(plan)
    lines = []

    def cancel_twice():
        while run.process is None:
            time.sleep(0.05)
        run.cancel()
        while run._cleanup_canceller is None or run._cleanup_canceller._process is None:
            time.sleep(0.05)
        run.cancel()

    threading.Thread(target=cancel_twice, daemon=True).start()
    started = time.monotonic()
    assert run.run(lines.append) == executor_module.CANCELLED_EXIT_CODE
    assert time.monotonic() - started < 40
    assert any("Cleaning up after termination" in line for line in lines)


def test_russian_sfc_line_with_few_nul_bytes_is_still_utf16(monkeypatch):
    # C2-6: 13 NULs in 148 bytes (8.8 %) fell under the 10 % rule.
    line = "Начато сканирование системы.  Этот процесс может занять некоторое время.\r\r\n".encode("utf-16-le")
    assert executor_module._looks_utf16(line)
    assert not executor_module._looks_utf16("Prefix line, plain UTF-8 text\n".encode("utf-8"))
    reads = ["Prefix\n".encode("utf-8"), line, "Проверка".encode("utf-16-le") + " 5 %\r\r\n".encode("utf-16-le"), b""]
    monkeypatch.setattr(executor_module.os, "read", lambda fd, size: reads.pop(0))
    assert list(executor_module._iter_output_segments(0)) == [
        ("Prefix", True),
        ("Начато сканирование системы.  Этот процесс может занять некоторое время.", True),
        ("Проверка 5 %", True),
    ]


def test_run_ends_when_an_orphan_keeps_writing_to_the_pipe(tmp_path):
    # C2-5: every line of the orphan refreshed the inactivity timer and the
    # exit check only ran when the pipe was quiet - the run never ended.
    import sys

    pid_file = tmp_path / "orphan.pid"
    chatter = 'import time\\nwhile True:\\n    print(\\"tick\\", flush=True)\\n    time.sleep(0.05)'
    code = (
        "import subprocess, sys; "
        f"c = subprocess.Popen([sys.executable, '-c', '{chatter}'], stdout=sys.stdout); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid)); print('done', flush=True)"
    )
    run = executor_module.PlanRun(executor_module.ExecutionPlan("run", "orphan", [sys.executable, "-c", code]))
    started = time.monotonic()
    try:
        assert run.run() == 0
        assert time.monotonic() - started < 60
        assert "done" in run.captured_output
    finally:
        if pid_file.exists():
            subprocess.run(["taskkill", "/F", "/PID", pid_file.read_text()], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)


def test_dism_progress_bar_is_a_redraw_and_is_thinned_for_the_console():
    bar = "[==                         4.9%                           ] "
    full = "[==========================100.0%==========================] "
    for text in (bar, full):
        assert executor_module._PROGRESS_BAR.match(text)
    for text in ("50 %", "[PortableFix] Skipped: 5.0%", "[== 5% ==]", "Image Version: 10.0.26200.10253"):
        assert executor_module._PROGRESS_BAR.match(text) is None

    seen = []
    emit = executor_module._thin_progress(seen.append)
    for line in (bar, bar.replace("4.9", "5.0"), "other", bar.replace("4.9", "62.2"), full, full):
        emit(line)
    assert seen == [bar, "other", bar.replace("4.9", "62.2"), full]

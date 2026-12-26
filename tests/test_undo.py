import os

import pytest

from portablefix.undo import (
    _record_sha256, _recorded_sha256, create_undo_script, forget_sha256, read_run_script, run_command, saved_steps_verified,
)


def test_create_undo_script_with_no_steps_writes_header_only(tmp_path):
    path = create_undo_script(tmp_path, "run1")
    assert path == tmp_path / "Backups" / "run1" / "undo.ps1"
    content = path.read_text(encoding="utf-8")
    assert "run1" in content
    assert "No reversible changes" in content


def test_failed_rewrite_keeps_the_steps_already_saved(tmp_path, monkeypatch):
    path = create_undo_script(tmp_path, "run1", steps=["Undo-One"])
    before = path.read_bytes()

    def disk_full(fd):
        raise OSError("disk full")

    monkeypatch.setattr("portablefix.undo.os.fsync", disk_full)
    with pytest.raises(OSError):
        create_undo_script(tmp_path, "run1", steps=["Undo-Two", "Undo-One"])
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["undo.ps1"]


@pytest.mark.parametrize("held, written", [(2, True), (3, False)])
def test_a_file_held_open_for_a_moment_is_tried_again(tmp_path, monkeypatch, held, written):
    path = create_undo_script(tmp_path, "run1", steps=["Undo-One"])
    real, calls = os.replace, []

    def replace(*args):
        calls.append(1)
        if len(calls) <= held:
            raise PermissionError("in use")
        return real(*args)

    monkeypatch.setattr("portablefix.undo.os.replace", replace)
    if written:
        create_undo_script(tmp_path, "run1", steps=["Undo-Two"])
    else:
        with pytest.raises(PermissionError):
            create_undo_script(tmp_path, "run1", steps=["Undo-Two"])
    assert len(calls) == 3
    assert ("Undo-Two" in path.read_text(encoding="utf-8-sig")) is written
    assert [p.name for p in path.parent.iterdir()] == ["undo.ps1"]


def test_half_a_surrogate_pair_does_not_stop_the_script(tmp_path):
    path = create_undo_script(tmp_path, "run1", irreversible=["Bad \ud800 App"])
    assert "Bad ? App" in path.read_text(encoding="utf-8-sig")


def test_create_undo_script_with_steps_includes_them(tmp_path):
    path = create_undo_script(tmp_path, "run2", steps=["Set-ItemProperty -Path X -Name Y -Value Z"])
    content = path.read_text(encoding="utf-8")
    assert "Set-ItemProperty -Path X -Name Y -Value Z" in content


def test_each_step_runs_in_its_own_try_catch_and_the_script_ends_with_a_summary(tmp_path):
    # Review3 H1: steps used to be concatenated, so one failing step ended
    # undo.ps1 and every older step was skipped without a word.
    content = create_undo_script(tmp_path, "run2b", steps=["Step-One", "Step-Two\nmore"]).read_text(encoding="utf-8-sig")
    body = content[content.index("$__pfUndoFailed = 0"):]
    assert body == (
        "$__pfUndoFailed = 0\n"
        "# undo step 1 of 2\n& { try {\nStep-One\n"
        "} catch { $script:__pfUndoFailed++; Write-Output ('FAILED: undo step 1 of 2: ' + $_.Exception.Message) } }\n"
        "# undo step 2 of 2\n& { try {\nStep-Two\nmore\n"
        "} catch { $script:__pfUndoFailed++; Write-Output ('FAILED: undo step 2 of 2: ' + $_.Exception.Message) } }\n"
        "if ($__pfUndoFailed) { Write-Output ('Undo finished with ' + $__pfUndoFailed"
        " + ' failure(s) - see the FAILED lines above.'); $env:PATH = $__pfOldPath; $env:PSModulePath = $__pfOldModules; $env:SystemRoot, $env:windir, $env:SystemDrive, $env:ProgramData = $__pfOldEnv; exit 1 }\n"
        "Write-Output 'Undo finished: all 2 step(s) ran without a failure.'\n"
        "$env:PATH = $__pfOldPath; $env:PSModulePath = $__pfOldModules; $env:SystemRoot, $env:windir, $env:SystemDrive, $env:ProgramData = $__pfOldEnv; exit 0\n"
    )


def test_a_failing_middle_step_does_not_skip_the_later_steps_and_the_script_exits_1(tmp_path):
    import os
    import shutil
    import subprocess
    from pathlib import Path

    import pytest

    from portablefix import items as items_mod
    from portablefix.undo import SAFE_PATHS_PS, SECURE_BACKUP_DIR_PS
    from portablefix.module_engine import load_module

    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        pytest.skip("Windows PowerShell not available")
    modules = Path(__file__).resolve().parents[1] / "Modules"
    pua = next(
        a for a in load_module(modules / "m23_antivirus" / "actions.yaml").actions
        if a.id == "hard_defender_pua_enable"
    ).undo_command
    # A real catalog undo that fails: its backup holds no valid value.
    (tmp_path / "PortableFix").mkdir()
    (tmp_path / "PortableFix" / "hard_defender_pua_enable_backup.json").write_text('{"PUAProtection": "x"}')
    path = create_undo_script(tmp_path, "runF", steps=[
        "Write-Output 'STEP 1 RAN'",
        "Write-Output 'nothing to restore'; return",
        pua,
        items_mod.undo_step("act", "throw 'item boom'", "i1", {}),
        "Write-Output 'STEP 5 RAN'",
    ])
    # The ACL step needs an administrator and is not what is tested here.
    # Nor are the machine's own paths: ProgramData is a scratch folder below.
    text = path.read_text(encoding="utf-8-sig")
    assert SAFE_PATHS_PS.rstrip() in text
    path.write_text(text.replace(SECURE_BACKUP_DIR_PS, "").replace(SAFE_PATHS_PS.rstrip(), ""), encoding="utf-8-sig")
    env = dict(os.environ)
    env["PROGRAMDATA"] = str(tmp_path)
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = result.stdout + result.stderr
    for line in (
        "STEP 1 RAN", "nothing to restore", "holds no valid PUAProtection value - nothing changed.",
        "FAILED: undo step 3 of 5: see the message above", "FAILED to restore i1 (", "item boom",
        "STEP 5 RAN", "Undo finished with 2 failure(s) - see the FAILED lines above.",
    ):
        assert line in result.stdout, out
    assert result.stdout.index("STEP 1 RAN") < result.stdout.index("FAILED: undo step 3") < result.stdout.index("STEP 5 RAN")
    assert result.returncode == 1, out


def test_create_undo_script_creates_backups_dir(tmp_path):
    create_undo_script(tmp_path, "run3")
    assert (tmp_path / "Backups" / "run3").is_dir()


def test_undo_script_points_back_to_report_and_audit_log(tmp_path):
    # research-reporting.md F9: an undo.ps1 found on its own must say where
    # the full record of the run lives.
    import socket

    content = create_undo_script(tmp_path, "run4").read_text(encoding="utf-8")
    report = tmp_path / "Reports" / f"{socket.gethostname()}_run4.html"
    assert f"# full report: {report}" in content
    assert str(tmp_path / "Logs" / "run4.jsonl") in content
    assert f"# computer: {socket.gethostname()}" in content


def test_undo_script_lists_irreversible_actions_as_comments(tmp_path):
    content = create_undo_script(
        tmp_path, "run5", steps=[], irreversible=["[DESTRUCTIVE] Reset component store (component_store_resetbase)"],
    ).read_text(encoding="utf-8")
    assert "# NOT reversible" in content
    assert "#   - [DESTRUCTIVE] Reset component store (component_store_resetbase)" in content
    # Still honest that nothing here can be rolled back.
    assert "No reversible changes" in content


def test_undo_script_irreversible_label_cannot_inject_code(tmp_path):
    content = create_undo_script(
        tmp_path, "run6", irreversible=["evil\nRemove-Item C:\\ -Recurse"],
    ).read_text(encoding="utf-8-sig")
    # Every non-empty line must still be a comment - no executable line
    # smuggled in through a label containing a line break.
    assert all(line.startswith("#") for line in content.splitlines() if line.strip())


def test_undo_script_has_exactly_one_utf8_bom_even_after_rewrites(tmp_path):
    # Windows PowerShell 5.1 reads a BOM-less .ps1 as ANSI - the Slovak
    # labels in the NOT-reversible comments came out garbled.
    label = "[DESTRUCTIVE] Vyčistenie súčastí (x)"
    create_undo_script(tmp_path, "run7", irreversible=[label])
    path = create_undo_script(tmp_path, "run7", steps=["Write-Output 'ľšč'"], irreversible=[label])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf# PortableFix undo script")
    assert raw.count(b"\xef\xbb\xbf") == 1
    content = raw.decode("utf-8-sig")
    assert label in content and "Write-Output 'ľšč'" in content


def test_hive_backup_is_named_in_undo_ps1_as_a_manual_hint_only(tmp_path):
    # research G24: never auto-restored - every line about it is a comment.
    folder = tmp_path / "Backups" / "run5" / "hives-20260924-100000"
    content = create_undo_script(tmp_path, "run5", hive_backups=[folder]).read_text(encoding="utf-8-sig")
    assert str(folder) in content
    assert "manual restore only" in content
    hint = [line for line in content.splitlines() if "hive" in line.lower() or ".hiv" in line]
    assert hint and all(line.startswith("#") for line in hint)
    assert "reg restore" not in content.lower()
    assert "Copy-Item" not in content


def test_hive_backup_path_with_a_line_break_cannot_escape_the_comment(tmp_path):
    from pathlib import Path

    content = create_undo_script(
        tmp_path, "run6", hive_backups=[Path("C:/x\nRemove-Item C:/ -Recurse")],
    ).read_text(encoding="utf-8-sig")
    assert all(line.startswith("#") or not line.strip() for line in content.splitlines())


def test_undo_script_with_hive_hint_parses_as_powershell(tmp_path):
    import os
    import shutil
    import subprocess

    import pytest

    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    path = create_undo_script(
        tmp_path, "run7", steps=["Write-Output 'undo-step'"],
        irreversible=["[DESTRUCTIVE] X"], hive_backups=[tmp_path / "Backups" / "run7" / "hives-1"],
    )
    # Running it must do only the real undo step - the hive hint is inert.
    result = subprocess.run([exe, "-NoProfile", "-File", str(path)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["undo-step", "Undo finished: all 1 step(s) ran without a failure."]


def test_read_run_script_returns_only_the_script_written_for_that_run(tmp_path):
    path = create_undo_script(tmp_path, "run_a", steps=["Undo-One"], irreversible=["Gone"])
    assert "Undo-One" in read_run_script(tmp_path, "run_a")[0]
    assert read_run_script(tmp_path, "missing") is None

    create_undo_script(tmp_path, "run_empty", irreversible=["Gone"])
    assert read_run_script(tmp_path, "run_empty") is None

    # A report on the stick names the run id - it must not lead elsewhere.
    for run_id in ("..", "../Backups/run_a", "..\\Backups\\run_a", "", "C:run_a", "run_a\n"):
        assert read_run_script(tmp_path, run_id) is None

    text = path.read_text(encoding="utf-8-sig")
    other = tmp_path / "Backups" / "run_b" / "undo.ps1"
    other.parent.mkdir()
    other.write_text(text, encoding="utf-8-sig")
    assert read_run_script(tmp_path, "run_b") is None  # another run's script
    lines = text.splitlines()
    path.write_text("\n".join([*lines[:2], "# computer: OTHER-PC", *lines[3:]]), encoding="utf-8-sig")
    assert read_run_script(tmp_path, "run_a") is None  # another PC's script


def test_run_command_runs_only_the_reviewed_bytes_and_keeps_the_failure_count(tmp_path):
    # The state folder may be writable without administrator rights: a
    # script swapped after the review must not run elevated.
    import shutil
    import subprocess

    import pytest

    exe = shutil.which("powershell.exe")
    if not exe:
        pytest.skip("Windows PowerShell not available")

    def run(command):
        # As pasted into a PowerShell window.
        return subprocess.run(
            [exe, "-NoProfile", "-Command", command + "; exit $LASTEXITCODE"], capture_output=True, text=True, timeout=60,
        )

    folder = tmp_path / "it's $here"
    path = create_undo_script(folder, "run_ok", steps=["Write-Output 'STEP RAN'"])
    command = run_command(path, read_run_script(folder, "run_ok")[1])
    done = run(command)
    assert done.returncode == 0 and "STEP RAN" in done.stdout and "without a failure" in done.stdout, done

    path.write_text(path.read_text(encoding="utf-8-sig").replace("STEP RAN", "PLANTED"), encoding="utf-8-sig")
    refused = run(command)
    assert refused.returncode == 1 and "not run" in refused.stdout and "PLANTED" not in refused.stdout, refused

    path = create_undo_script(folder, "run_bad", steps=["throw 'boom'", "Write-Output 'LATER RAN'"])
    failed = run(run_command(path, read_run_script(folder, "run_bad")[1]))
    assert failed.returncode == 1 and "LATER RAN" in failed.stdout and "1 failure(s)" in failed.stdout, failed


def test_undo_ps1_run_directly_ignores_the_windows_own_path_and_modules(tmp_path):
    import os
    import subprocess

    import pytest

    from portablefix.paths import powershell_executable

    if os.name != "nt":
        pytest.skip("Windows PATH")
    planted = tmp_path / "Modules" / "Planted"
    planted.mkdir(parents=True)
    (planted / "Planted.psm1").write_text("function Get-PfPlanted { 'PLANTED' }", encoding="ascii")
    (tmp_path / "pfplanted.cmd").write_text("@echo PLANTED\n", encoding="ascii")
    step = (
        "'planted ' + @(Get-Command pfplanted.cmd, Get-PfPlanted -EA SilentlyContinue).Count; "
        # What catalog undo commands need is still found: programs and script modules.
        "'windows ' + @(Get-Command reg.exe, sc.exe, netsh.exe, bcdedit.exe, robocopy.exe, powercfg.exe, reagentc.exe, "
        "Enable-ScheduledTask, Set-NetFirewallProfile, Set-MpPreference, Get-FileHash -EA SilentlyContinue).Count"
    )
    path = create_undo_script(tmp_path, "run_p", steps=[step], verified=False)
    assert create_undo_script(tmp_path, "run_n").read_text(encoding="utf-8-sig").count("$env:PATH") == 0
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "PSModulePath": str(tmp_path / "Modules")}

    def run(*args):
        return subprocess.run([powershell_executable(), "-NoProfile", "-ExecutionPolicy", "Bypass", *args], env=env,
                              capture_output=True, text=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW).stdout

    assert "planted 2" in run("-Command", step)
    out = run("-File", str(path))
    assert "planted 0" in out and "windows 11" in out and "without a failure" in out, out


def test_undo_ps1_uses_program_files_modules_and_gives_the_window_its_paths_back(tmp_path):
    import os
    import subprocess

    import pytest

    from portablefix.paths import elevated_environment, powershell_executable

    if os.name != "nt":
        pytest.skip("Windows PATH")
    ok = create_undo_script(tmp_path, "run_ok", steps=[
        "'modules ' + $env:PSModulePath; 'folders ' + ($env:ProgramData, $env:SystemDrive, $env:windir, $env:SystemRoot -join '|')",
    ], verified=False)
    bad = create_undo_script(tmp_path, "run_bad", steps=["throw 'boom'"], verified=False)
    # The values are from HKLM: planted %ProgramFiles% and %ProgramData% must not count.
    planted = {"PROGRAMFILES": str(tmp_path), "PROGRAMW6432": str(tmp_path), "PROGRAMDATA": str(tmp_path)}
    env = {**os.environ, **planted}
    show = (
        "'after ' + (($env:PATH -eq $p) -and ($env:PSModulePath -eq $m) -and ($env:ProgramData -eq $d) "
        "-and ($env:SystemDrive -eq 'Q:')) + ' ' + $LASTEXITCODE"
    )
    out = subprocess.run(
        [powershell_executable(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         "$env:PATH += ';C:\\Own Tools'; $env:PSModulePath += ';C:\\Own Modules'; $p = $env:PATH; $m = $env:PSModulePath; "
         "$d = $env:ProgramData; $env:SystemDrive = 'Q:'; "
         f"& '{ok}'; {show}; & '{bad}'; {show}"],
        env=env, capture_output=True, text=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW,
    ).stdout
    assert "after True 0" in out and "after True 1" in out, out
    modules = next(line for line in out.splitlines() if line.startswith("modules ")).removeprefix("modules ")
    safe = elevated_environment()
    assert modules.casefold().endswith(";" + safe["PSModulePath"].casefold()), out
    folders = "|".join(safe[name] for name in ("ProgramData", "SystemDrive", "windir", "SystemRoot"))
    assert f"folders {folders}".casefold() in out.casefold(), out


def test_undo_commands_use_no_machine_folder_that_undo_ps1_does_not_set():
    import re
    from pathlib import Path

    from portablefix.module_engine import load_all_modules
    from portablefix.paths import MACHINE_FOLDERS
    from portablefix.undo import SAFE_PATHS_PS

    modules, _ = load_all_modules(Path(__file__).resolve().parents[1] / "Modules")
    texts = " ".join(action.undo_command or "" for module in modules for action in module.actions).casefold()
    used = {row[0] for row in MACHINE_FOLDERS if re.search(rf"env:{re.escape(row[0])}(?!\w|\()".casefold(), texts)}
    assert used == {"ProgramData"} and "$env:ProgramData = " in SAFE_PATHS_PS


def test_only_an_unchanged_recorded_script_is_verified(tmp_path):
    path = create_undo_script(tmp_path, "run_v", steps=["Undo-One"])
    assert read_run_script(tmp_path, "run_v")[1]
    path.write_bytes(path.read_bytes().replace(b"Undo-One", b"Planted"))
    text, sha256 = read_run_script(tmp_path, "run_v")
    assert "Planted" in text and sha256 is None

    create_undo_script(tmp_path, "run_u", steps=["Undo-One"], verified=False)
    assert read_run_script(tmp_path, "run_u")[1] is None


def test_saved_steps_count_only_when_the_verified_script_has_exactly_them(tmp_path):
    steps = ["Undo-Two\r\nmore", "Undo-One\nmore"]
    path = create_undo_script(tmp_path, "run_s", steps=steps)
    assert saved_steps_verified(tmp_path, "run_s", steps)
    assert saved_steps_verified(tmp_path, "run_other", [])
    for changed in (["Planted", *steps], steps[:1], steps[::-1], ["Planted", steps[1]]):
        assert not saved_steps_verified(tmp_path, "run_s", changed)
    path.write_bytes(path.read_bytes() + b"# edited")
    assert not saved_steps_verified(tmp_path, "run_s", steps)


def test_script_hashes_are_kept_in_the_registry(monkeypatch):
    # The real functions, with a throwaway HKCU key in place of HKLM.
    import uuid

    import pytest

    winreg = pytest.importorskip("winreg")
    from portablefix import undo

    key = rf"Software\PortableFixTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(winreg, "HKEY_LOCAL_MACHINE", winreg.HKEY_CURRENT_USER)
    monkeypatch.setattr(undo, "_HASH_KEY", key)
    assert _recorded_sha256("run_r") is None
    try:
        _record_sha256("run_r", "ab" * 32)
        assert _recorded_sha256("run_r") == "ab" * 32 and _recorded_sha256("run_x") is None
        forget_sha256("run_x")
        forget_sha256("run_r")
        assert _recorded_sha256("run_r") is None
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


def test_script_outline_reads_back_the_steps_and_what_cannot_be_reverted(tmp_path):
    from portablefix.undo import script_outline

    path = create_undo_script(
        tmp_path, "run_outline", steps=["Undo-Two\nWrite-Output 'second line'", "Undo-One"],
        irreversible=["Uninstall: Some Toolbar", "Reset the\nfirewall"],
    )
    steps, irreversible = script_outline(path.read_text(encoding="utf-8-sig"))
    assert steps == ["Undo-Two\nWrite-Output 'second line'", "Undo-One"]
    assert irreversible == ["Uninstall: Some Toolbar", "Reset the firewall"]


def test_script_outline_of_a_text_without_steps_is_none(tmp_path):
    from portablefix.undo import script_outline

    assert script_outline(create_undo_script(tmp_path, "run_empty").read_text(encoding="utf-8-sig")) is None
    assert script_outline("Remove-Item C:\\ -Recurse") is None
    # A step marker without the wrapper this app writes is not taken for a step.
    assert script_outline("# undo step 1 of 1\nRemove-Item C:\\ -Recurse") is None

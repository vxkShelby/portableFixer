import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m04_integrity" / "actions.yaml"
STUB_GUARD_EXIT = 97


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_ps(tmp_path: Path, stubs: list, names: list, command: str, env: dict | None = None):
    """Runs `command` with every listed cmdlet shadowed by a stub (exit 97
    unless each name resolves to a function) and env variables set inside
    the script; returns (result, logged calls)."""
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    guard = (
        "foreach ($n in " + ", ".join(_ps_quote(n) for n in names) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    prelude = ["[Console]::OutputEncoding=[Text.Encoding]::UTF8", f"$global:PfLog = {_ps_quote(str(log))}"]
    prelude += [f"$env:{k} = {_ps_quote(str(v))}" for k, v in (env or {}).items()]
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(prelude + stubs + [guard, command])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system tool was not stubbed - refusing to run the real one"
    return result, log.read_text(encoding="utf-8-sig").splitlines()


def test_m04_catalog_loads_16_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m04_integrity"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 16


def test_m04_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert len(by_risk[RiskLevel.SAFE]) == 8
    assert len(by_risk[RiskLevel.MODERATE]) == 5
    assert len(by_risk[RiskLevel.DESTRUCTIVE]) == 1
    assert len(by_risk[RiskLevel.REQUIRES_REBOOT]) == 2


def test_m04_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "dism_checkhealth",
        "dism_scanhealth",
        "dism_restorehealth",
        "dism_restorehealth_from_source",
        "sfc_scannow",
        "sfc_verifyonly",
        "appx_reregister",
        "wmi_verify",
        "wmi_backup",
        "wmi_salvage",
        "search_index_rebuild",
        "store_cache_reset",
        "perf_counters_rebuild",
        "profile_list_report",
        "secpol_export_snapshot",
        "xbox_app_stack_report",
    }


def test_m04_catalog_new_moderate_repair_actions_have_no_undo():
    # None of these have a sensible undo (rebuild/cache-clear operations
    # with no better "previous state" to roll back to) - matches the
    # existing no-undo precedent of dism_scanhealth/disk_optimize_volume.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("search_index_rebuild", "store_cache_reset", "perf_counters_rebuild"):
        assert by_id[action_id].risk == RiskLevel.MODERATE, action_id
        assert by_id[action_id].undo_command is None, action_id


def test_m04_catalog_wmi_salvage_undo_restores_from_wmi_backup_action():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["wmi_backup"].undo_command is None
    assert by_id["wmi_salvage"].undo_command is not None
    assert "wmi_backup.bin" in by_id["wmi_backup"].command
    assert "wmi_backup.bin" in by_id["wmi_salvage"].undo_command


def test_m04_catalog_dism_restorehealth_before_sfc_scannow():
    module = load_module(CATALOG_PATH)
    ids = [a.id for a in module.actions]
    assert ids.index("dism_restorehealth") < ids.index("sfc_scannow")
    assert ids.index("sfc_scannow") < ids.index("sfc_verifyonly")


def test_m04_catalog_no_preview_command_set():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.preview_command is None


def test_m04_catalog_profile_list_report_is_read_only_and_flags_temp_profile_causes():
    # Deliberately report-only: picking the wrong SID to "repair" on a
    # shared PC breaks another user's profile (research-repair-additions.md).
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    action = by_id["profile_list_report"]
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None
    command = action.command
    assert "ProfileList" in command
    for flag in ("BAK DUPLICATE", "TEMP PROFILE", "FOLDER MISSING"):
        assert flag in command, flag
    for verb in ("Set-ItemProperty", "Remove-Item", "Rename-Item", "New-ItemProperty"):
        assert verb not in command, verb


def test_m04_catalog_secpol_export_snapshot_only_writes_a_new_backup_file():
    # Backup-only stand-in for the rejected group-policy reset
    # (research-repair-additions.md): exports, never applies a policy.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "secpol_export_snapshot")
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None
    command = action.command
    assert "secedit /export /cfg $bk /quiet" in command
    assert "$env:ProgramData\\PortableFix" in command
    # A timestamped name, so a second run never overwrites the pre-change snapshot.
    assert "Get-Date -Format 'yyyyMMdd_HHmmss'" in command
    for verb in ("/configure", "/import", "gpupdate", "Remove-Item"):
        assert verb not in command, verb
    # No file written = failure, not a silent "success".
    missing = command.index("if (-not (Test-Path -LiteralPath $bk))")
    assert "exit 1" in command[missing : command.index("}", missing)]


def test_appx_reregister_targets_the_signed_in_user_and_never_registers_other_users_packages():
    # Get-AppxPackage -AllUsers + Add-AppxPackage -Register put every user's
    # packages into the running account (the technician's, over the
    # shoulder). PS 5.1's Add-AppxPackage has no -User, so the listing is
    # the target user's and a different signed-in user is refused.
    action = _action("appx_reregister")
    command = action.command
    assert "-AllUsers" not in command
    assert "Get-AppxPackage -User $sid" in command
    assert "$__pfUserSid" in command
    assert "-not $_.IsFramework -and -not $_.IsResourcePackage" in command
    refusal = command.index("$__pfUserSid -ne $me")
    assert "exit 1" in command[refusal : command.index("}", refusal)]
    assert command.index("exit 1") < command.index("Add-AppxPackage -DisableDevelopmentMode")
    assert "signed-in user" in action.description_en and "prihláseného používateľa" in action.description_sk
    assert "all users" not in action.description_en


SEARCH_FILES = ("Windows.edb", "Windows.db", "Windows-gather.db", "Windows-usn.db")


def _search_stubs(set_fails=False):
    fail = "throw [System.UnauthorizedAccessException]::new('Prístup odmietnutý.')" if set_fails else ""
    return [
        "$global:PfSvc = 'Running'",
        "function Get-Service { [CmdletBinding()] param([string] $Name) "
        "$o = [pscustomobject]@{ Name = $Name; Status = $global:PfSvc }; "
        "$o | Add-Member -MemberType ScriptMethod -Name Refresh -Value { $this.Status = $global:PfSvc } -PassThru }",
        "function Stop-Service { [CmdletBinding()] param([string] $Name, [switch] $Force) "
        "Add-Content -Path $global:PfLog -Value ('stop ' + $Name); $global:PfSvc = 'Stopped' }",
        "function Start-Service { [CmdletBinding()] param([string] $Name) "
        "Add-Content -Path $global:PfLog -Value ('start ' + $Name); $global:PfSvc = 'Running' }",
        "function Set-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name, $Value, [string] $Type) "
        f"Add-Content -Path $global:PfLog -Value ('set ' + $Path + ' ' + $Name + ' ' + $Value); {fail} }}",
    ]


SEARCH_NAMES = ["Get-Service", "Stop-Service", "Start-Service", "Set-ItemProperty"]


def _search_tree(tmp_path, *files):
    program_data = tmp_path / "ProgramData"
    folder = program_data / "Microsoft" / "Search" / "Data" / "Applications" / "Windows"
    folder.mkdir(parents=True)
    for name in files:
        (folder / name).write_bytes(b"\0" * 16)
    (folder / "GatherLogs").mkdir()  # not an index file - stays
    return program_data, folder


def test_search_index_rebuild_removes_the_windows_11_index_and_marks_the_rebuild(tmp_path):
    # Windows 11 keeps the index in Windows.db; deleting only the legacy
    # Windows.edb removed nothing while printing success.
    program_data, folder = _search_tree(tmp_path, "Windows.db", "Windows-gather.db")
    result, calls = _run_ps(tmp_path, _search_stubs(), SEARCH_NAMES, _action("search_index_rebuild").command,
                            {"ProgramData": program_data})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Removed 2 index file(s): Windows.db, Windows-gather.db" in result.stdout
    assert sorted(p.name for p in folder.iterdir()) == ["GatherLogs"]
    assert calls == ["stop WSearch", "set HKLM:\\SOFTWARE\\Microsoft\\Windows Search SetupCompletedSuccessfully 0",
                     "start WSearch"]


def test_search_index_rebuild_fails_when_no_index_file_exists(tmp_path):
    program_data, _ = _search_tree(tmp_path)
    result, calls = _run_ps(tmp_path, _search_stubs(), SEARCH_NAMES, _action("search_index_rebuild").command,
                            {"ProgramData": program_data})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "No index database found" in result.stdout
    assert calls[-1] == "start WSearch"  # the service is never left stopped


def test_search_index_rebuild_restarts_the_service_when_the_registry_write_fails(tmp_path):
    program_data, _ = _search_tree(tmp_path, "Windows.edb")
    result, calls = _run_ps(tmp_path, _search_stubs(set_fails=True), SEARCH_NAMES,
                            _action("search_index_rebuild").command, {"ProgramData": program_data})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "needs administrator" in result.stdout
    assert calls[-1] == "start WSearch"


def test_search_index_rebuild_names_every_index_file():
    command = _action("search_index_rebuild").command
    for name in SEARCH_FILES:
        assert f"'{name}'" in command, name


def test_store_cache_reset_closes_the_store_window_wsreset_opens():
    # wsreset.exe launches the Store when it finishes; no lingering windows.
    command = _action("store_cache_reset").command
    assert "Start-Process wsreset.exe -Wait" in command
    assert command.index("-Wait") < command.index("WinStore.App") < command.index("Stop-Process")


def test_perf_counters_rebuild_also_runs_the_32_bit_lodctr():
    command = _action("perf_counters_rebuild").command
    assert command.startswith("lodctr /R")
    assert "SysWOW64\\lodctr.exe" in command
    wow = command.index("$wow /R")
    assert "Test-Path -LiteralPath $wow" in command[:wow]
    assert "$wowExit -eq 0" in command


# --- M1: silent long runners declare a longer inactivity timeout -------------

def test_silent_long_runners_raise_the_inactivity_timeout():
    for action_id in ("dism_scanhealth", "dism_restorehealth", "dism_restorehealth_from_source", "sfc_scannow",
                      "sfc_verifyonly", "appx_reregister"):
        assert _action(action_id).inactivity_timeout_sec >= 1800, action_id
    assert _action("dism_restorehealth").hard_cap_sec == 10800


# --- M3: SFC verdict from CBS.log ----------------------------------------------
#
# sfc is a stub that appends [SR] lines stamped "now" to a fake
# %WINDIR%\Logs\CBS\CBS.log; an old line proves that only what was written
# after the start counts.

OLD_FAILURE = "2020-01-01 10:00:00, Info  CSI  00000001 [SR] Cannot repair member file [l:10]'old.dll'"


def _run_sfc(tmp_path, action_id, lines, sfc_exit=0, write_log=True):
    windir = tmp_path / "Windows"
    cbs = windir / "Logs" / "CBS"
    cbs.mkdir(parents=True)
    (cbs / "CBS.log").write_text(OLD_FAILURE + "\n", encoding="utf-8")
    body = "; ".join(
        "Add-Content -LiteralPath (Join-Path $env:WINDIR 'Logs\\CBS\\CBS.log') -Value ("
        "(Get-Date).ToString('yyyy-MM-dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture) + "
        f"{_ps_quote(', Info  CSI  00000002 ' + line)})"
        for line in (lines if write_log else [])
    )
    stub = f"function sfc {{ Write-Output 'Overenie: 100 %'; {body}; $global:LASTEXITCODE = {sfc_exit} }}"
    return _run_ps(tmp_path, [stub], ["sfc"], _action(action_id).command, {"WINDIR": str(windir)})[0]


def _sfc_verdict(stdout):
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_sfc_scannow_clean_run_is_ok(tmp_path):
    result = _run_sfc(tmp_path, "sfc_scannow", ["[SR] Verifying 100 components", "[SR] Verify complete"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: OK")
    assert "Overenie: 100 %" in result.stdout  # sfc's own output still streams


def test_sfc_scannow_repaired_files_are_counted(tmp_path):
    result = _run_sfc(tmp_path, "sfc_scannow", [
        "[SR] Verifying 100 components",
        "Hashes for file member [l:8]'a.dll' do not match actual file",
        "[SR] Repairing corrupted file [l:8]'a.dll' from store",
        "[SR] Repairing corrupted file [l:8]'b.dll' from store",
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout) == "VERDICT: REPAIRED - 2 corrupted file(s) repaired. Restart the PC."


def test_sfc_scannow_unrepaired_files_fail_and_point_to_dism(tmp_path):
    result = _run_sfc(tmp_path, "sfc_scannow", [
        "[SR] Verifying 100 components",
        "[SR] Cannot repair member file [l:8]'c.dll'",
        "[SR] Repairing corrupted file [l:8]'d.dll' from store",
    ])
    assert result.returncode == 1, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: NOT REPAIRED - 1 file(s)")
    assert "DISM RestoreHealth" in result.stdout


def test_sfc_without_new_log_lines_is_unknown_and_fails(tmp_path):
    result = _run_sfc(tmp_path, "sfc_scannow", [], write_log=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: UNKNOWN")
    assert "0 not repaired" in result.stdout  # the 2020 failure is not counted


def test_sfc_verifyonly_reports_violations_without_failing(tmp_path):
    result = _run_sfc(tmp_path, "sfc_verifyonly", [
        "[SR] Verifying 100 components",
        "Hashes for file member [l:8]'a.dll' do not match actual file",
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: VIOLATIONS FOUND - 1 damaged")


def test_sfc_verifyonly_clean_run_is_ok(tmp_path):
    result = _run_sfc(tmp_path, "sfc_verifyonly", ["[SR] Verifying 100 components"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: OK")


# --- M13: wmi_salvage backs up first and checks winmgmt's exit codes ----------

def _run_wmi(tmp_path, field, backup_exit=0, salvage_exit=0, restore_exit=0, existing_backup=False):
    program_data = tmp_path / "ProgramData"
    (program_data / "PortableFix").mkdir(parents=True)
    if existing_backup:
        (program_data / "PortableFix" / "wmi_backup.bin").write_bytes(b"old")
    stub = (
        "function winmgmt { Add-Content -LiteralPath $global:PfLog -Value ('winmgmt ' + ($args -join ' ')); "
        f"if ($args[0] -eq '/backup') {{ if ({backup_exit} -eq 0) {{ Set-Content -LiteralPath $args[1] -Value 'new' }}; "
        f"$global:LASTEXITCODE = {backup_exit} }} elseif ($args[0] -eq '/salvagerepository') {{ "
        f"$global:LASTEXITCODE = {salvage_exit} }} else {{ $global:LASTEXITCODE = {restore_exit} }} }}"
    )
    command = getattr(_action("wmi_salvage"), field)
    return _run_ps(tmp_path, [stub], ["winmgmt"], command, {"ProgramData": program_data}) + (program_data,)


def test_wmi_salvage_takes_a_fresh_backup_before_salvaging(tmp_path):
    result, calls, program_data = _run_wmi(tmp_path, "command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [c.split(" ")[1] for c in calls] == ["/backup", "/salvagerepository"]
    assert (program_data / "PortableFix" / "wmi_backup.bin").read_text().strip() == "new"
    assert not (program_data / "PortableFix" / "wmi_backup.bin.new").exists()


def test_wmi_salvage_refuses_without_any_backup(tmp_path):
    result, calls, _ = _run_wmi(tmp_path, "command", backup_exit=1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert [c.split(" ")[1] for c in calls] == ["/backup"]
    assert "Nothing was changed" in result.stdout


def test_wmi_salvage_keeps_the_older_backup_when_a_fresh_one_fails(tmp_path):
    result, calls, program_data = _run_wmi(tmp_path, "command", backup_exit=1, existing_backup=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: a fresh WMI backup failed" in result.stdout
    assert (program_data / "PortableFix" / "wmi_backup.bin").read_bytes() == b"old"


def test_wmi_salvage_failure_is_reported(tmp_path):
    result, _, _ = _run_wmi(tmp_path, "command", salvage_exit=5)
    assert result.returncode == 1
    assert "failed (exit 5)" in result.stdout


def test_wmi_salvage_undo_fails_when_the_restore_fails(tmp_path):
    result, _, _ = _run_wmi(tmp_path, "undo_command", restore_exit=4, existing_backup=True)
    assert result.returncode == 1
    assert "winmgmt exit 4" in result.stdout
    assert "restored from backup" not in result.stdout


# --- Group A: DISM repair from a mounted ISO ---------------------------------

def _run_from_source(tmp_path, images, dism_exit=0, edition="Professional"):
    """images: {letter: [(index, EditionId, Version)]} - each letter gets a
    real sources\\install.wim file under tmp_path, mapped by a Test-Path
    stub; everything else is stubbed."""
    table = "; ".join(
        f"'{letter}' = @(" + ", ".join(f"@{{ i = {i}; e = '{e}'; v = '{v}' }}" for i, e, v in imgs) + ")"
        for letter, imgs in images.items()
    )
    stubs = [
        f"$global:PfImgs = @{{ {table} }}",
        "function Get-ItemProperty { [CmdletBinding()] param([string] $LiteralPath) "
        f"[pscustomobject]@{{ EditionID = {_ps_quote(edition)} }} }}",
        "function Get-Volume { [CmdletBinding()] param() "
        "@('C') + @($global:PfImgs.Keys) | ForEach-Object { [pscustomobject]@{ DriveLetter = [char]$_ } } }",
        "function Test-Path { [CmdletBinding()] param([string] $LiteralPath) "
        "$global:PfImgs.ContainsKey($LiteralPath.Substring(0, 1)) -and $LiteralPath.EndsWith('install.wim') }",
        "function Get-WindowsImage { [CmdletBinding()] param([string] $ImagePath, [int] $Index) "
        "$all = $global:PfImgs[$ImagePath.Substring(0, 1)]; foreach ($x in $all) { if (-not $Index -or $x.i -eq $Index) "
        "{ [pscustomobject]@{ ImageIndex = $x.i; EditionId = $x.e; Version = $x.v } } } }",
        "function DISM { Add-Content -LiteralPath $global:PfLog -Value ('DISM ' + ($args -join ' ')); "
        f"$global:LASTEXITCODE = {dism_exit} }}",
    ]
    names = ["Get-ItemProperty", "Get-Volume", "Test-Path", "Get-WindowsImage", "DISM"]
    return _run_ps(tmp_path, stubs, names, _action("dism_restorehealth_from_source").command, {"SystemDrive": "C:"})


def _build():
    import sys

    return sys.getwindowsversion().build


def test_from_source_picks_the_matching_edition_and_build(tmp_path):
    b = _build()
    result, calls = _run_from_source(tmp_path, {"E": [(1, "Core", f"10.0.{b}.1"), (6, "Professional", f"10.0.{b}.1")]})
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["DISM /Online /Cleanup-Image /RestoreHealth /Source:wim:E:\\sources\\install.wim:6 /LimitAccess"]


def test_from_source_refuses_another_build_and_changes_nothing(tmp_path):
    result, calls = _run_from_source(tmp_path, {"E": [(6, "Professional", "10.0.1.1")]})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "No mounted Windows image matches" in result.stdout
    assert calls == []


def test_from_source_reports_a_dism_failure(tmp_path):
    b = _build()
    result, _ = _run_from_source(tmp_path, {"E": [(1, "Professional", f"10.0.{b}.1")]}, dism_exit=0x800F081F - 2**32)
    assert result.returncode != 0
    assert "DISM failed" in result.stdout


# --- Review 2: M2-2 build family, M2-12 no ISO is a skip, M2-13 SFC CHECK ------

def _family(builds):
    from report_rig import run_ps

    fam = _action("dism_restorehealth_from_source").command.split("; $cv = ", 1)[0]
    assert fam.startswith("$fam = {")
    result = run_ps(fam + "; " + "; ".join(f"Write-Output (& $fam {b})" for b in builds), ["function PfNoSource { }"], ["PfNoSource"])
    assert result.returncode == 0, result.stdout + result.stderr
    return [int(x) for x in result.stdout.split()]


def test_from_source_compares_enablement_package_builds_by_family():
    # A Windows 10 22H2 ISO holds 19041; 23H2/25H2/26H2 are enablement packages.
    assert _family([19041, 19045, 19044, 22621, 22631, 26100, 26200, 26300]) == [
        19041, 19041, 19041, 22621, 22621, 26100, 26100, 26100]
    # Different cores stay apart: 22000 (21H2), 28000 (26H1), Server 20348.
    assert _family([22000, 28000, 20348, 26120]) == [22000, 28000, 20348, 26120]


def test_from_source_without_any_mounted_image_is_skipped_not_failed(tmp_path):
    result, calls = _run_from_source(tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SKIPPED - no mounted Windows image" in result.stdout
    assert calls == []


def test_sfc_scannow_hash_mismatch_without_a_counted_repair_is_not_ok(tmp_path):
    result = _run_sfc(tmp_path, "sfc_scannow", [
        "[SR] Verifying 100 components",
        "Hashes for file member [l:8]'a.dll' do not match actual file",
        "[SR] Repaired file \\SystemRoot\\a.dll by copying from backup",
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _sfc_verdict(result.stdout).startswith("VERDICT: CHECK - 1 hash mismatch(es)")


# --- Wave 3 WP2: xbox_app_stack_report -------------------------------------------

def test_xbox_app_stack_report_names_missing_pieces_and_the_self_inflicted_cause(tmp_path):
    action = _action("xbox_app_stack_report")
    assert action.risk == RiskLevel.SAFE and action.undo_command is None
    stubs = [
        "function Get-AppxPackage { [CmdletBinding()] param([switch] $AllUsers, [string] $Name) "
        "if ($AllUsers) { throw 'Access denied' }; "
        "if ($Name -in 'Microsoft.XboxIdentityProvider', 'Microsoft.GamingServices') { return }; "
        "[pscustomobject]@{ Name = $Name; Version = '1.0.0.0'; Status = 'Ok' } }",
        "function Get-Service { [CmdletBinding()] param([string] $Name) "
        "if ($Name -like 'GamingServices*') { return }; "
        "[pscustomobject]@{ Name = $Name; Status = 'Running'; StartType = 'Manual' } }",
    ]
    result, _ = _run_ps(tmp_path, stubs, ["Get-AppxPackage", "Get-Service"], action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Not run as administrator" in out
    assert "debloat_remove_xbox_identity" in out
    assert "KB5004327" in out
    verdict = next(line for line in out.splitlines() if line.startswith("VERDICT: "))
    assert "Microsoft.XboxIdentityProvider" in verdict and "service GamingServices" in verdict
    assert "Microsoft.WindowsStore" not in verdict

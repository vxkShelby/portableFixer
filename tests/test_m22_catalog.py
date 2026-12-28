import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m22_deep_cleanup" / "actions.yaml"


def test_m22_catalog_loads_6_actions_in_cleanup_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m22_deep_cleanup"
    assert module.category == ModuleCategory.CLEANUP
    assert len(module.actions) == 6


def test_m22_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "leftover_uninstall_keys_report",
        "duplicate_files_report",
        "broken_shortcuts_report",
        "shortcut_hijack_report",
        "disk_space_by_folder_report",
    }
    assert by_risk[RiskLevel.MODERATE] == ["wipe_free_space"]
    assert RiskLevel.DESTRUCTIVE not in by_risk
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m22_catalog_no_action_has_undo_command():
    # All five report actions are deliberately report-only (no companion
    # delete/fix action - registry/hash/shortcut false positives make manual
    # review the right call), and wipe_free_space only touches already-free
    # space, so there is nothing to undo.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.undo_command is None, action.id


def test_m22_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "leftover_uninstall_keys_report",
        "duplicate_files_report",
        "broken_shortcuts_report",
        "shortcut_hijack_report",
        "disk_space_by_folder_report",
        "wipe_free_space",
    }


def test_m22_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m22_catalog_long_running_actions_declare_inactivity_timeout_sec():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["duplicate_files_report"].inactivity_timeout_sec == 900
    assert by_id["wipe_free_space"].inactivity_timeout_sec == 600  # heartbeat every 60 s
    assert by_id["disk_space_by_folder_report"].inactivity_timeout_sec == 600
    default_timeout_ids = {
        "leftover_uninstall_keys_report",
        "broken_shortcuts_report",
        "shortcut_hijack_report",
    }
    for action_id in default_timeout_ids:
        assert by_id[action_id].inactivity_timeout_sec is None, action_id


def test_m22_catalog_wipe_free_space_has_a_raised_hard_cap():
    # cipher /w on a large/mostly-full drive can genuinely run for hours -
    # three passes over 1 TB of HDD free space take about 8 h.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "wipe_free_space")
    assert action.hard_cap_sec == 43200
    assert action.exclude_from_select_all


def test_m22_catalog_wipe_free_space_is_the_only_disk_stressing_action():
    # G13: cipher /w writes every free sector of %SystemDrive% three times -
    # on a dying disk that is as risky as the m03 defrag, so the pre-flight
    # image-first gate must fire for it. The reports only read.
    from portablefix.preflight import profile_for

    module = load_module(CATALOG_PATH)
    assert {a.id for a in module.actions if a.stresses_disk} == {"wipe_free_space"}
    wipe = next(a for a in module.actions if a.id == "wipe_free_space")
    assert profile_for([(module, wipe)]).stresses_disk


def test_m22_catalog_wipe_free_space_targets_the_system_drive_not_a_hardcoded_letter():
    # A portable tool can't assume the OS lives on C: - every other
    # drive-wide action in this codebase (m03_disk) uses $env:SystemDrive.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "wipe_free_space")
    assert "$env:SystemDrive" in action.command
    assert "C:\\" not in action.command


def test_m22_catalog_duplicate_files_report_skips_legacy_compatibility_junctions():
    # Windows PowerShell 5.1's -Recurse follows reparse points, so classic
    # per-profile compat junctions (Application Data -> AppData\Roaming,
    # My Documents -> Documents, etc.) would make -Recurse visit the same
    # physical file twice under two different logical paths, producing a
    # false-positive "duplicate".
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "duplicate_files_report")
    assert "ReparsePoint" in action.command


def test_m22_catalog_disk_space_by_folder_report_skips_reparse_points():
    # Same PS 5.1 -Recurse-follows-junctions issue as duplicate_files_report:
    # without excluding reparse points at the top level, a self-referential
    # or legacy compat junction can double-count size or blow up scan time.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "disk_space_by_folder_report")
    assert "ReparsePoint" in action.command


def test_m22_catalog_disk_space_by_folder_report_emits_progress_per_folder():
    # inactivity_timeout_sec: 600 is a watchdog that resets on output. Sizing
    # C:\Windows/Program Files/Users etc. can take well past 10 minutes with
    # no output, so each top-level folder must Write-Output as soon as it is
    # measured, not just in the final summary table.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "disk_space_by_folder_report")
    assert "Write-Output" in action.command
    # the per-folder progress line must run inside the sizing loop, i.e.
    # before the final sort/select-first-15 summary step
    progress_idx = action.command.index("Write-Output ($dir.FullName")
    summary_idx = action.command.index("Sort-Object SizeGB -Descending")
    assert progress_idx < summary_idx


def test_m22_catalog_shortcut_hijack_report_excludes_pwa_app_flags():
    # chrome.exe --app=https://... is Chrome/Edge's standard "Install as
    # app" flow (Gmail, Docs, etc.), not a hijack - it must not match.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "shortcut_hijack_report")
    assert "--app" in action.command
    assert "$args" not in action.command
    assert "$linkArgs" in action.command


def test_profile_reports_read_the_signed_in_users_profile_and_say_so():
    # C2 (m22 and m16's OST/PST report): over the shoulder, $env:USERPROFILE
    # and the AppData variables are the technician's - the prelude's
    # $__pfUserProfile wins, and the output names whose profile was read.
    m16 = load_module(CATALOG_PATH.parent.parent / "m16_office_repair" / "actions.yaml")
    actions = {a.id: a for a in [*load_module(CATALOG_PATH).actions, *m16.actions]}
    for aid in ("duplicate_files_report", "broken_shortcuts_report", "shortcut_hijack_report", "office_ost_pst_report"):
        command = actions[aid].command
        head, body = command.split("Write-Output ('Profile read: ' + $pfProf); ", 1)
        assert "if ($__pfUserProfile) { $pfProf = $__pfUserProfile" in head, aid
        for env in ("$env:USERPROFILE", "$env:LOCALAPPDATA", "$env:APPDATA"):
            assert env not in body, (aid, env)


# --- M2: wipe_free_space runs cipher with a heartbeat and cleans up ---------
#
# Everything cipher-related is a stub: Start-Process returns a fake process
# that "runs" for `minutes` WaitForExit(60000) calls, Get-PhysicalDisk
# reports the media type. %SystemDrive% points into tmp_path, so the
# EFSTMPWP cleanup works on a real but disposable folder.

def _run_wipe(tmp_path, media="HDD", minutes=2, exit_code=0, cipher_running=False, leftover=True,
              owner="S-1-5-32-544", setup=None, field="command"):
    from report_rig import ps_quote, run_ps

    drive = tmp_path / "drive"
    drive.mkdir()
    if leftover:
        (drive / "EFSTMPWP").mkdir()
        (drive / "EFSTMPWP" / "fill.tmp").write_bytes(b"\0" * 16)
    if setup:
        setup(drive)
    temp = tmp_path / "temp"
    temp.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    proc = (
        f"$global:PfLeft = {minutes}; $o = [pscustomobject]@{{ Id = 4242; Handle = 1; ExitCode = {exit_code} }}; "
        "$o | Add-Member ScriptProperty HasExited { $global:PfLeft -le 0 }; "
        "$o | Add-Member ScriptMethod WaitForExit { if ($args.Count -eq 0) { $global:PfLeft = 0; return $true }; "
        "$global:PfLeft--; return ($global:PfLeft -lt 0) }; $o"
    )
    stubs = [
        f"$env:SystemDrive = {ps_quote(str(drive))}",
        f"$env:TEMP = {ps_quote(str(temp))}",
        "function Get-Partition { [CmdletBinding()] param([string] $DriveLetter) [pscustomobject]@{ DiskNumber = 0 } }",
        "function Get-PhysicalDisk { [CmdletBinding()] param() "
        f"[pscustomobject]@{{ DeviceId = '0'; MediaType = {ps_quote(media)} }} }}",
        "function Get-Process { [CmdletBinding()] param([string] $Name) "
        + ("[pscustomobject]@{ Name = 'cipher' } }" if cipher_running else "}"),
        "function Start-Process { [CmdletBinding()] param($FilePath, $ArgumentList, $WindowStyle, [switch] $PassThru, "
        f"$RedirectStandardOutput) Add-Content -LiteralPath {ps_quote(str(log))} -Value ('start ' + $FilePath + ' ' "
        "+ $ArgumentList); Set-Content -LiteralPath $RedirectStandardOutput -Value 'Zapisuje sa 0x00'; "
        f"{proc} }}",
        # The owner is stubbed: the test user is not Administrators.
        "function Get-Item { [CmdletBinding()] param([string] $LiteralPath, [switch] $Force) "
        "$d = [IO.DirectoryInfo]::new($LiteralPath); if (-not $d.Exists) { return }; "
        f"$o = [pscustomobject]@{{ Attributes = $d.Attributes; PSIsContainer = $true; Owner = {ps_quote(owner)} }}; "
        "$o | Add-Member ScriptMethod GetAccessControl { $x = [pscustomobject]@{ S = $this.Owner }; "
        "$x | Add-Member ScriptMethod GetOwner { [Security.Principal.SecurityIdentifier]::new($this.S) }; $x }; $o }",
        f"function Stop-Process {{ [CmdletBinding()] param($Id, [switch] $Force) "
        f"Add-Content -LiteralPath {ps_quote(str(log))} -Value ('stop ' + $Id) }}",
        "function Get-CimInstance { [CmdletBinding()] param([string] $ClassName, [string] $Filter) "
        + ("[pscustomobject]@{ ProcessId = 77; CommandLine = 'cipher.exe /w:C:\\' }; "
           "[pscustomobject]@{ ProcessId = 78; CommandLine = 'cipher.exe /e x' } }" if cipher_running else "}"),
        "function Start-Sleep { [CmdletBinding()] param([int] $Seconds) }",
    ]
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "wipe_free_space")
    result = run_ps(getattr(action, field), stubs,
                    ["Get-Partition", "Get-PhysicalDisk", "Get-Process", "Start-Process", "Stop-Process", "Get-Item",
                     "Get-CimInstance", "Start-Sleep"])
    return result, log.read_text(encoding="utf-8-sig").splitlines(), drive


def test_wipe_prints_a_heartbeat_and_removes_the_work_folder(tmp_path):
    result, calls, drive = _run_wipe(tmp_path, minutes=2)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["start cipher.exe /w:" + str(drive) + "\\"]
    assert result.stdout.count("Still wiping - ") == 2
    assert "cipher: Zapisuje sa 0x00" in result.stdout
    assert not (drive / "EFSTMPWP").exists()
    assert "securely wiped" in result.stdout


def test_wipe_failure_still_removes_the_work_folder(tmp_path):
    result, _, drive = _run_wipe(tmp_path, minutes=0, exit_code=5, leftover=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "cipher /w failed (exit 5)" in result.stdout
    assert not (drive / "EFSTMPWP").exists()


def test_wipe_refuses_on_an_ssd(tmp_path):
    result, calls, drive = _run_wipe(tmp_path, media="SSD")
    assert result.returncode == 3, result.stdout + result.stderr
    assert calls == []
    assert "Optimize volume" in result.stdout


@pytest.mark.parametrize("media", ["Unspecified", "", "0", "SCM"])
def test_wipe_refuses_when_the_disk_is_not_confirmed_as_a_hard_disk(tmp_path, media):
    # Review 2 M2-10: an NVMe SSD behind Intel VMD reports Unspecified.
    result, calls, drive = _run_wipe(tmp_path, media=media)
    assert result.returncode == 3, result.stdout + result.stderr
    assert calls == []
    assert "not confirmed as a hard disk" in result.stdout


def test_wipe_runs_on_the_numeric_hdd_media_type(tmp_path):
    result, calls, _ = _run_wipe(tmp_path, media="3", minutes=0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 1


def test_wipe_cleanup_command_runs_the_same_guarded_cleanup():
    # Review 2 M2-1: taskkill /F skips the finally, the executor runs this.
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "wipe_free_space")
    pf_clean = action.command.split("function PfClean ", 1)[1].split("; $media = ''", 1)[0]
    assert ("function PfClean " + pf_clean + "; PfClean") in action.cleanup_command
    assert "Remove-Item" not in action.cleanup_command and "-Recurse" not in action.cleanup_command


def test_wipe_cleanup_command_stops_a_leftover_cipher_and_removes_the_work_folder(tmp_path):
    result, calls, drive = _run_wipe(tmp_path, cipher_running=True, field="cleanup_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["stop 77"]  # only the cipher /w, not another cipher
    assert not (drive / "EFSTMPWP").exists()
    assert "Removed the cipher work folder" in result.stdout


def test_wipe_cleanup_command_leaves_a_work_folder_a_standard_user_owns(tmp_path):
    result, _, drive = _run_wipe(tmp_path, owner="S-1-5-21-1-2-3-1001", field="cleanup_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (drive / "EFSTMPWP" / "fill.tmp").exists()
    assert "left alone" in result.stdout


def test_wipe_refuses_while_another_cipher_runs_and_keeps_its_folder(tmp_path):
    result, calls, drive = _run_wipe(tmp_path, cipher_running=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert calls == []
    assert (drive / "EFSTMPWP").exists()


def test_wipe_leaves_a_work_folder_a_standard_user_owns(tmp_path):
    result, _, drive = _run_wipe(tmp_path, owner="S-1-5-21-1-2-3-1001")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (drive / "EFSTMPWP" / "fill.tmp").exists()
    assert "not a plain folder owned by SYSTEM or Administrators - left alone" in result.stdout


def test_wipe_cleanup_deletes_only_plain_top_level_files(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("x", encoding="utf-8")

    def plant(drive):
        subprocess.run(["cmd", "/c", "mklink", "/J", str(drive / "EFSTMPWP" / "link"), str(victim)],
                       check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    result, _, drive = _run_wipe(tmp_path, setup=plant)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (victim / "keep.txt").exists()
    assert not (drive / "EFSTMPWP" / "fill.tmp").exists()
    assert (drive / "EFSTMPWP" / "link").exists()  # never recursed into or removed
    assert "not a plain file, left in place" in result.stdout
    assert "could not remove all of" in result.stdout


# --- M9: per-user uninstall entries come from the signed-in user's hive -----

def test_leftover_uninstall_keys_report_reads_the_target_users_hive():
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "leftover_uninstall_keys_report").command
    assert "HKCU:\\SOFTWARE" not in command
    assert command.startswith("$uh = if ($__pfUserHive) { $__pfUserHive } else { 'HKCU:' }")
    assert "($uh + '\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*')" in command


def test_leftover_uninstall_keys_report_reads_a_quoted_install_location(tmp_path):
    # Installers write InstallLocation in quotes; as written that path never exists.
    from report_rig import ps_quote, run_ps

    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "leftover_uninstall_keys_report").command
    there = ps_quote(f'"{tmp_path}"')
    gone = ps_quote(f'"{tmp_path / "gone"}"')
    result = run_ps(command, ("function Get-ItemProperty { [CmdletBinding()] param($Path) if ($Path -like 'HKLM:\\SOFTWARE\\Microsoft*') { "
                    f"[pscustomobject]@{{ DisplayName = 'Installed'; InstallLocation = {there}; PSChildName = 'a' }}; "
                    f"[pscustomobject]@{{ DisplayName = 'Removed'; InstallLocation = {gone}; PSChildName = 'b' }} }} }}",))
    assert "Removed" in result.stdout and "Installed" not in result.stdout, result.stdout + result.stderr
    assert "Found 1 orphaned" in result.stdout

from pathlib import Path

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m16_office_repair" / "actions.yaml"


def test_m16_catalog_loads_10_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m16_office_repair"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 10


def test_m16_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "office_version_channel_report",
        "office_addins_report",
        "office_ost_pst_report",
        "office_license_activation_report",
        "outlook_new_vs_classic_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "office_com_addin_disable_all_thirdparty",
        "office_com_addin_disable_machine_wide",
        "office_quick_repair",
        "office_online_repair",
        "office_reset_outlook_profile",
    }
    assert RiskLevel.DESTRUCTIVE not in by_risk
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m16_catalog_only_addin_disable_has_undo():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["office_com_addin_disable_all_thirdparty"].undo_command is not None
    assert by_id["office_com_addin_disable_machine_wide"].undo_command is not None
    for not_undoable in (
        "office_version_channel_report",
        "office_addins_report",
        "office_ost_pst_report",
        "office_quick_repair",
        "office_online_repair",
        "office_reset_outlook_profile",
        "office_license_activation_report",
        "outlook_new_vs_classic_report",
    ):
        assert by_id[not_undoable].undo_command is None, not_undoable


def test_m16_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "office_version_channel_report",
        "office_addins_report",
        "office_ost_pst_report",
        "office_com_addin_disable_all_thirdparty",
        "office_com_addin_disable_machine_wide",
        "office_quick_repair",
        "office_online_repair",
        "office_reset_outlook_profile",
        "office_license_activation_report",
        "outlook_new_vs_classic_report",
    }


def test_m16_catalog_addins_report_has_empty_result_fallback():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "office_addins_report")
    assert "No Outlook add-ins found." in action.command


def test_m16_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m16_catalog_outlook_profile_reset_fails_the_action_if_rename_fails():
    # Rename-Item's default ErrorActionPreference is Continue - without
    # -EA Stop + a catch, a failed rename (e.g. Outlook still holding the
    # registry key open) would still print the success message and exit 0.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "office_reset_outlook_profile")
    assert "-EA Stop" in action.command
    assert "catch" in action.command
    assert "exit 1" in action.command


import json  # noqa: E402
import re  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

from portablefix import target_user  # noqa: E402
from portablefix.executor import build_execution_plan  # noqa: E402

IDENTITY_CALL = "[Security.Principal.WindowsIdentity]::GetCurrent()"
PROCESS_SID = "S-1-5-21-1111-2222-3333-1001"
CLIENT_SID = "S-1-5-21-1111-2222-3333-1002"
STUB_GUARD_EXIT = 97


def _m16(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _pwsh_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _target(status, sid):
    return target_user.TargetUser(
        status=status, process_sid=PROCESS_SID, process_user="PC\\technik", target_sid=sid, target_user="PC\\x", session_id=1,
    )


def _run_stubbed(command: str, stubs: list[str], stubbed: tuple, target=None):
    """Runs a catalog command the way the executor does (prelude included),
    with every system cmdlet in `stubbed` replaced by the given stub
    functions; refuses (exit 97) when a stub did not take."""
    command = command.replace(IDENTITY_CALL, "(Pf-WindowsIdentity)")
    assert "WindowsIdentity]" not in command
    guard = (
        "foreach ($n in " + ", ".join(f"'{n}'" for n in stubbed) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    plan = build_execution_plan(command, dry_run=False, target_user=target, harden_backups=False)
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(stubs + [guard, plan.argv[-1]])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result, [line for line in result.stdout.splitlines() if line.startswith("STUB ")]


def _run_outlook_reset(target):
    stubs = [
        f"function Pf-WindowsIdentity {{ [pscustomobject]@{{ User = [pscustomobject]@{{ Value = '{PROCESS_SID}' }} }} }}",
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $true }",
        "function Get-Process { [CmdletBinding()] param($Name) }",
        "function Stop-Process { [CmdletBinding()] param($Name, [switch] $Force) [Console]::Out.WriteLine('STUB Stop-Process') }",
        "function Rename-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $NewName, $LiteralPath) [Console]::Out.WriteLine('STUB Rename-Item ' + $Path + ' -> ' + $NewName) }",
    ]
    return _run_stubbed(
        _m16("office_reset_outlook_profile").command, stubs,
        ("Pf-WindowsIdentity", "Test-Path", "Get-Process", "Stop-Process", "Rename-Item"), target,
    )


def test_m16_outlook_profile_reset_refuses_when_the_signed_in_user_is_someone_else():
    # Over-the-shoulder elevation: HKCU is the technician's hive, so the
    # rename would park the technician's profile and leave the client's.
    result, ran = _run_outlook_reset(_target(target_user.DIFFERENT, CLIENT_SID))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was changed." in result.stdout
    assert ran == []


def test_m16_outlook_profile_reset_runs_for_the_same_user():
    result, ran = _run_outlook_reset(_target(target_user.SAME, PROCESS_SID))
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(line.startswith("STUB Rename-Item ") and "Profiles.bak-" in line for line in ran), ran


ADDIN_STUBS = [
    f"function Pf-WindowsIdentity {{ [pscustomobject]@{{ User = [pscustomobject]@{{ Value = '{PROCESS_SID}' }} }} }}",
    "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) "
    "$p = if ($LiteralPath) { $LiteralPath } else { $Path }; "
    "if ($p -like '*.json') { Microsoft.PowerShell.Management\\Test-Path -LiteralPath $p } else { $true } }",
    "function Get-ChildItem { [CmdletBinding()] param([Parameter(Position=0)] $Path) "
    "foreach ($n in 'Microsoft.VbaAddin', 'Acme.Addin', 'Contoso.Sync') { [pscustomobject]@{ PSChildName = $n; PSPath = ($Path + '\\' + $n) } } }",
    "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) "
    "$v = $global:__pfLoad[$Path]; if ($null -eq $v) { $v = [int]$env:PF_LOAD_DEFAULT }; [pscustomobject]@{ LoadBehavior = $v } }",
    "function Set-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name, $Value, $Type) "
    "[Console]::Out.WriteLine('STUB Set-ItemProperty ' + $Path + ' ' + $Value); if ($env:PF_FAIL -and ($Path -like ('*' + $env:PF_FAIL))) { throw 'Prístup odmietnutý.' }; $global:__pfLoad[$Path] = $Value }",
    "function Get-Process { [CmdletBinding()] param($Name) if ($env:PF_OUTLOOK_RUNNING) { [pscustomobject]@{ ProcessName = 'OUTLOOK' } } }",
]
ADDIN_STUBBED = ("Test-Path", "Get-ChildItem", "Get-ItemProperty", "Set-ItemProperty", "Get-Process")


def _run_addins(tmp_path, field="command", outlook_running=False, fail="", target=None, load_default=3):
    """load_default: the LoadBehavior every add-in reads before the run
    (3 = loaded at startup; 0 after a previous run disabled them)."""
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    env = [
        f"$env:ProgramData = '{program_data}'", f"$env:PF_OUTLOOK_RUNNING = '{'1' if outlook_running else ''}'",
        f"$env:PF_FAIL = '{fail}'", f"$env:PF_LOAD_DEFAULT = '{load_default}'", "$global:__pfLoad = @{}",
    ]
    result, ran = _run_stubbed(getattr(_m16("office_com_addin_disable_all_thirdparty"), field), env + ADDIN_STUBS, ADDIN_STUBBED, target)
    sid = CLIENT_SID if target else PROCESS_SID
    return result, ran, program_data / "PortableFix" / f"office_addins_backup_{sid}.json"


def test_m16_addin_disable_writes_the_backup_only_once(tmp_path):
    # The backup was rewritten on every run: after the first run every
    # add-in reads 0, so a second run's backup was all zeros and undo
    # re-disabled everything.
    result, ran, backup = _run_addins(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Disabled 2 of 2 third-party Outlook add-in(s)." in result.stdout
    assert [line for line in ran if "Microsoft.VbaAddin" in line] == []
    first = backup.read_text(encoding="utf-8-sig")
    assert {e["Key"]: e["LoadBehavior"] for e in json.loads(first)} == {"Acme.Addin": 3, "Contoso.Sync": 3}
    # Second run: every add-in now reads 0 - a rewritten backup would be all zeros.
    result, _, _ = _run_addins(tmp_path, load_default=0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Earlier backup kept" in result.stdout
    assert backup.read_text(encoding="utf-8-sig") == first


def test_m16_addin_disable_lists_failed_writes_and_fails(tmp_path):
    result, _, _ = _run_addins(tmp_path, fail="Contoso.Sync")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Disabled 1 of 2" in result.stdout
    assert "Failed: Contoso.Sync (" in result.stdout


def test_m16_addin_disable_refuses_while_outlook_runs(tmp_path):
    result, ran, backup = _run_addins(tmp_path, outlook_running=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Outlook is running" in result.stdout and "Nothing was changed." in result.stdout
    assert ran == [] and not backup.exists()


def test_m16_addin_disable_and_undo_use_the_signed_in_users_hive(tmp_path):
    target = _target(target_user.DIFFERENT, CLIENT_SID)
    result, ran, backup = _run_addins(tmp_path, target=target)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran and all(target.hive + "\\Software\\Microsoft\\Office\\Outlook\\Addins\\" in line for line in ran), ran
    result, ran, _ = _run_addins(tmp_path, field="undo_command", target=target)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(ran) == sorted(
        f"STUB Set-ItemProperty {target.hive}\\Software\\Microsoft\\Office\\Outlook\\Addins\\{k} 3" for k in ("Acme.Addin", "Contoso.Sync")
    ), ran
    assert not backup.exists()


def test_m16_addin_backup_is_per_user_and_merged_within_the_visit(tmp_path):
    client = _target(target_user.DIFFERENT, CLIENT_SID)
    _, _, tech_backup = _run_addins(tmp_path, load_default=2)
    _, _, client_backup = _run_addins(tmp_path, target=client)
    # an add-in installed after the first run is added, the first-seen value stays
    client_backup.write_text(json.dumps([{"Key": "Acme.Addin", "LoadBehavior": 3}]), encoding="utf-8")
    _run_addins(tmp_path, target=client, load_default=0)
    saved = {e["Key"]: e["LoadBehavior"] for e in json.loads(client_backup.read_text(encoding="utf-8-sig"))}
    assert saved == {"Acme.Addin": 3, "Contoso.Sync": 0}
    assert {e["LoadBehavior"] for e in json.loads(tech_backup.read_text(encoding="utf-8-sig"))} == {2}
    # a backup of an earlier visit is kept while the add-ins are still off, as PortableFix left them ...
    stamp = client_backup.stat().st_mtime - 13 * 3600
    os.utime(client_backup, (stamp, stamp))
    result, _, _ = _run_addins(tmp_path, target=client, load_default=0)
    assert "Earlier backup kept" in result.stdout
    assert {e["Key"]: e["LoadBehavior"] for e in json.loads(client_backup.read_text(encoding="utf-8-sig"))} == saved
    # ... and replaced once somebody turned them back on: that is the state to go back to
    os.utime(client_backup, (stamp, stamp))
    result, _, _ = _run_addins(tmp_path, target=client, load_default=1)
    assert "Earlier backup kept" not in result.stdout
    assert {e["LoadBehavior"] for e in json.loads(client_backup.read_text(encoding="utf-8-sig"))} == {1}


def test_m16_addin_run_after_an_update_takes_over_the_old_named_backup_only_when_the_add_ins_are_off(tmp_path):
    # The file up to 1.25.0 names no user. A run saved the already disabled
    # values under the new per-user name, and undo prefers that file.
    legacy = tmp_path / "ProgramData" / "PortableFix" / "office_addins_backup.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps([{"Key": "Acme.Addin", "LoadBehavior": 3}]), encoding="utf-8")
    # this user's add-in is on: not the user PortableFix disabled it for
    _, _, backup = _run_addins(tmp_path, target=_target(target_user.DIFFERENT, CLIENT_SID), load_default=2)
    assert legacy.exists()
    # off, as PortableFix left it: the old file holds this user's original
    result, _, backup = _run_addins(tmp_path, load_default=0)
    assert result.returncode == 0 and "Earlier backup kept" in result.stdout, result.stdout + result.stderr
    assert not legacy.exists()
    saved = {e["Key"]: e["LoadBehavior"] for e in json.loads(backup.read_text(encoding="utf-8-sig"))}
    assert saved == {"Acme.Addin": 3, "Contoso.Sync": 0}


def test_m16_addin_undo_restores_a_backup_with_the_old_name_and_keeps_it_after_a_failure(tmp_path):
    legacy = tmp_path / "ProgramData" / "PortableFix" / "office_addins_backup.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps([{"Key": "Acme.Addin", "LoadBehavior": 3}]), encoding="utf-8")
    result, _, _ = _run_addins(tmp_path, field="undo_command", fail="Acme.Addin")
    assert result.returncode == 1 and "Could not restore: Acme.Addin (" in result.stdout and legacy.exists()
    result, ran, _ = _run_addins(tmp_path, field="undo_command")
    assert result.returncode == 0 and len(ran) == 1 and ran[0].endswith("Acme.Addin 3"), result.stdout + result.stderr
    assert not legacy.exists()


def test_m16_long_running_repairs_have_extended_inactivity_timeouts():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["office_online_repair"].inactivity_timeout_sec == 2400
    assert by_id["office_quick_repair"].inactivity_timeout_sec == 600
    for default_timeout in (
        "office_version_channel_report",
        "office_addins_report",
        "office_ost_pst_report",
        "office_com_addin_disable_all_thirdparty",
        "office_com_addin_disable_machine_wide",
        "office_reset_outlook_profile",
    ):
        assert by_id[default_timeout].inactivity_timeout_sec is None, default_timeout


# --- office_com_addin_disable_machine_wide (HKLM / WOW6432Node, every user) ---

HK64 = "HKLM:\\SOFTWARE\\Microsoft\\Office"
HK32 = "HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Office"
MW_THIRD_PARTY = [
    HK64 + "\\Outlook\\Addins\\Acme.Addin",
    HK32 + "\\Outlook\\Addins\\Acme.Addin",  # same name, 32-bit branch: its own key
    HK32 + "\\Excel\\Addins\\Contoso.Sync",
]
MW_STUBS = [
    "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $p = if ($LiteralPath) { $LiteralPath } else { $Path }; "
    "if ($p -like '*.json') { Microsoft.PowerShell.Management\\Test-Path -LiteralPath $p } "
    "elseif ($env:PF_GONE -and ($p -like ('*' + $env:PF_GONE + '*'))) { $false } else { $true } }",
    "function Get-ChildItem { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $p = $LiteralPath; $names = @(); if ($env:PF_EMPTY) { } "
    "elseif ($p -eq 'HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins') { $names = 'Microsoft.VbaAddin', 'Acme.Addin', 'TeamsAddin.FastConnect' } "
    "elseif ($p -eq 'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Office\\Outlook\\Addins') { $names = 'Acme.Addin', 'UCAddin.LyncAddin.1' } "
    "elseif ($p -eq 'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Office\\Excel\\Addins') { $names = 'Contoso.Sync' } "
    "if ($env:PF_EXTRA_KEY -and ($p -eq 'HKLM:\\SOFTWARE\\Microsoft\\Office\\Word\\Addins')) { $names = $env:PF_EXTRA_KEY } "
    "foreach ($n in $names) { [pscustomobject]@{ PSChildName = $n; PSPath = ($p + '\\' + $n) } } }",
    "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, $Name) $lb = $env:PF_LOAD_DEFAULT; [pscustomobject]@{ LoadBehavior = $(if ($lb -eq 'str') { 'x' } else { [int]$lb }) } }",
    "function Set-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, $Name, $Value, $Type) "
    "[Console]::Out.WriteLine('STUB Set-ItemProperty ' + $LiteralPath + ' ' + $Value); "
    "if ($env:PF_FAIL -and ($LiteralPath -like ('*' + $env:PF_FAIL))) { throw 'Prístup odmietnutý.' } }",
    "function Remove-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, $Name) [Console]::Out.WriteLine('STUB Remove-ItemProperty ' + $LiteralPath) }",
    # Like the registry provider: '/' is a separator and '..' climbs, so the Name says where a path really lands.
    "function Get-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) "
    "$p = ($LiteralPath -replace '^(HKLM:|Microsoft\\.PowerShell\\.Core\\\\Registry::HKEY_LOCAL_MACHINE)', '') -replace '/', '\\'; "
    "$st = New-Object System.Collections.ArrayList; foreach ($s in $p.Split('\\')) { if ($s -eq '') { } elseif ($s -eq '..') { if ($st.Count) { $st.RemoveAt($st.Count - 1) } } else { [void]$st.Add($s) } }; "
    "$n = 'HKEY_LOCAL_MACHINE\\' + ($st -join '\\'); "
    "if ($env:PF_REDIRECT -and ($LiteralPath -like ('*' + $env:PF_REDIRECT + '*'))) { $n = 'HKEY_LOCAL_MACHINE\\SOFTWARE\\Elsewhere' }; [pscustomobject]@{ Name = $n } }",
    "function Get-Process { [CmdletBinding()] param($Name) if ($env:PF_RUNNING) { [pscustomobject]@{ ProcessName = $env:PF_RUNNING } } }",
]
MW_STUBBED = ("Test-Path", "Get-ChildItem", "Get-ItemProperty", "Set-ItemProperty", "Remove-ItemProperty", "Get-Item", "Get-Process")
MW_ID = "office_com_addin_disable_machine_wide"


def _run_machine_wide(tmp_path, field="command", backup=None, raw_backup=None, age_hours=0, **env_vars):
    program_data = tmp_path / "ProgramData"
    (program_data / "PortableFix").mkdir(parents=True, exist_ok=True)
    backup_file = program_data / "PortableFix" / "office_addins_machine_backup.json"
    backup_file.unlink(missing_ok=True)
    if backup is not None:
        backup_file.write_text(json.dumps(backup), encoding="utf-8")
    if raw_backup is not None:
        backup_file.write_text(raw_backup, encoding="utf-8")
    if age_hours:
        stamp = backup_file.stat().st_mtime - age_hours * 3600
        os.utime(backup_file, (stamp, stamp))
    env_vars = {"PF_LOAD_DEFAULT": "3", **env_vars}
    env = [f"$env:ProgramData = '{program_data}'"] + [f"$env:{k} = '{v}'" for k, v in env_vars.items()]
    result, ran = _run_stubbed(getattr(_m16(MW_ID), field), env + MW_STUBS, MW_STUBBED)
    return result, ran, backup_file


def _backup_map(path):
    return {e["Path"]: e["LoadBehavior"] for e in json.loads(path.read_text(encoding="utf-8-sig"))}


def test_m16_machine_wide_catalog_contract():
    action = _m16(MW_ID)
    assert action.risk == RiskLevel.MODERATE and action.exclude_from_select_all is True
    assert action.undo_command is not None
    # Machine-wide: never touches the signed-in user's hive (that is the other action).
    assert "HKCU" not in action.command and "__pfUserHive" not in action.command
    assert "WOW6432Node" in action.command
    for app in ("Outlook", "Word", "Excel", "PowerPoint"):
        assert app in action.command
    assert "VŠETKÝCH" in action.description_sk and "EVERY user" in action.description_en


def test_m16_machine_wide_disables_third_party_in_both_registry_views_and_backs_up_per_key(tmp_path):
    result, ran, backup = _run_machine_wide(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Disabled 3 of 3 third-party machine-wide Office add-in(s), failed 0." in result.stdout
    assert sorted(ran) == sorted(f"STUB Set-ItemProperty {k} 0" for k in MW_THIRD_PARTY), ran
    assert not any("Microsoft.VbaAddin" in line or "TeamsAddin" in line or "UCAddin" in line for line in ran)
    assert _backup_map(backup) == {k: 3 for k in MW_THIRD_PARTY}


def test_m16_machine_wide_backup_is_first_run_only_per_key(tmp_path):
    # A re-run reads 0 everywhere: it must not overwrite an earlier backup ...
    first = {k: 3 for k in MW_THIRD_PARTY}
    result, _, backup = _run_machine_wide(
        tmp_path, backup=[{"Path": k, "LoadBehavior": v} for k, v in first.items()], PF_LOAD_DEFAULT="0",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Earlier backup kept" in result.stdout
    assert _backup_map(backup) == first
    # ... but an add-in that was not in it yet is added with its current value.
    partial = [{"Path": MW_THIRD_PARTY[0], "LoadBehavior": 3}]
    result, _, backup = _run_machine_wide(tmp_path, backup=partial, PF_LOAD_DEFAULT="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _backup_map(backup) == {MW_THIRD_PARTY[0]: 3, MW_THIRD_PARTY[1]: 0, MW_THIRD_PARTY[2]: 0}


@pytest.mark.parametrize("now, kept", [("0", 3), ("2", 2)], ids=["still-off", "turned-on-since"])
def test_m16_machine_wide_backup_of_an_earlier_visit_is_replaced_only_for_add_ins_changed_since(tmp_path, now, kept):
    # A backup older than the visit was replaced by the zeros PortableFix itself had written.
    first = [{"Path": k, "LoadBehavior": 3} for k in MW_THIRD_PARTY]
    result, _, backup = _run_machine_wide(tmp_path, backup=first, age_hours=13, PF_LOAD_DEFAULT=now)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _backup_map(backup) == {k: kept for k in MW_THIRD_PARTY}


def test_m16_machine_wide_lists_failed_writes_and_fails(tmp_path):
    result, _, _ = _run_machine_wide(tmp_path, PF_FAIL="Contoso.Sync")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Disabled 2 of 3 third-party machine-wide Office add-in(s), failed 1." in result.stdout
    assert "Failed: " + MW_THIRD_PARTY[2] + " (" in result.stdout


@pytest.mark.parametrize("app", ["OUTLOOK", "WINWORD", "EXCEL", "POWERPNT"])
def test_m16_machine_wide_refuses_while_an_office_app_runs(tmp_path, app):
    result, ran, backup = _run_machine_wide(tmp_path, PF_RUNNING=app)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was changed." in result.stdout
    assert ran == [] and not backup.exists()


def test_m16_machine_wide_with_nothing_to_disable_changes_nothing_and_writes_no_backup(tmp_path):
    result, ran, backup = _run_machine_wide(tmp_path, PF_EMPTY="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No third-party machine-wide Office add-ins found." in result.stdout
    assert ran == [] and not backup.exists()


def test_m16_machine_wide_refuses_without_a_valid_backup(tmp_path):
    result, ran, backup = _run_machine_wide(tmp_path, raw_backup="{not json")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "refusing to change add-ins without a valid backup" in result.stdout
    assert ran == [] and backup.read_text(encoding="utf-8") == "{not json"


def test_m16_machine_wide_undo_restores_the_backed_up_values(tmp_path):
    backup = [{"Path": MW_THIRD_PARTY[0], "LoadBehavior": 3}, {"Path": MW_THIRD_PARTY[1], "LoadBehavior": 2},
              {"Path": MW_THIRD_PARTY[2], "LoadBehavior": None}]
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=backup, PF_LOAD_DEFAULT="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(ran) == sorted([
        f"STUB Set-ItemProperty {MW_THIRD_PARTY[0]} 3", f"STUB Set-ItemProperty {MW_THIRD_PARTY[1]} 2",
        f"STUB Remove-ItemProperty {MW_THIRD_PARTY[2]}",
    ]), ran
    assert "Restored 3 of 3" in result.stdout and "failed 0" in result.stdout


def test_m16_machine_wide_undo_reports_failures_and_uninstalled_add_ins(tmp_path):
    backup = [{"Path": k, "LoadBehavior": 3} for k in MW_THIRD_PARTY]
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=backup, PF_GONE="Excel", PF_FAIL="Acme.Addin")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Restored 0 of 3 machine-wide Office add-in LoadBehavior value(s), failed 2, no longer installed 1." in result.stdout
    assert not any("Contoso.Sync" in line for line in ran)


def test_m16_machine_wide_undo_without_a_backup_says_so(tmp_path):
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No backup found." in result.stdout and ran == []


BAD_PATHS = [
    "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\Evil",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\..\\..\\..\\Run",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\*",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\Acme[1]",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\Acme\\Sub",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\OneNote\\Addins\\Acme",
    "HKCU:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\Acme",
    "HKEY_USERS\\S-1-5-21\\Software\\Microsoft\\Office\\Outlook\\Addins\\Acme",
    "Microsoft.PowerShell.Core\\Registry::HKEY_CURRENT_USER\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\Acme",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\Acme\n",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\x/../../../..",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\a/../b",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\a/b",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\..",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\.",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\a..b",
    "HKLM:\\SOFTWARE\\Microsoft\\Office\\Outlook\\Addins\\a:b",
]


@pytest.mark.parametrize("bad_path", BAD_PATHS)
def test_m16_machine_wide_undo_rejects_tampered_paths(tmp_path, bad_path):
    backup = [{"Path": bad_path, "LoadBehavior": 3}, {"Path": MW_THIRD_PARTY[0], "LoadBehavior": 3}]
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=backup)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rejected" in result.stdout and "failed 1" in result.stdout
    assert ran == [f"STUB Set-ItemProperty {MW_THIRD_PARTY[0]} 3"], ran  # the valid entry is still restored


@pytest.mark.parametrize("bad_value", [4, -1, 17, 255, "3", 3.5, True, [3], {"a": 1}])
def test_m16_machine_wide_undo_rejects_out_of_range_load_behavior(tmp_path, bad_value):
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=[{"Path": MW_THIRD_PARTY[0], "LoadBehavior": bad_value}])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rejected" in result.stdout and ran == []


@pytest.mark.parametrize("value", [0, 1, 2, 3, 8, 9, 16])
def test_m16_machine_wide_undo_accepts_every_known_load_behavior(tmp_path, value):
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=[{"Path": MW_THIRD_PARTY[0], "LoadBehavior": value}])
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == [f"STUB Set-ItemProperty {MW_THIRD_PARTY[0]} {value}"]


def test_m16_machine_wide_undo_accepts_the_real_registry_provider_prefix_case_insensitively(tmp_path):
    path = "microsoft.powershell.core\\registry::hkey_local_machine\\software\\wow6432node\\microsoft\\office\\excel\\addins\\Contoso.Sync"
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=[{"Path": path, "LoadBehavior": 3}])
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == [f"STUB Set-ItemProperty {path} 3"]


@pytest.mark.parametrize("bad_path", BAD_PATHS[:6])
def test_m16_machine_wide_refuses_to_rewrite_a_tampered_backup(tmp_path, bad_path):
    result, ran, backup = _run_machine_wide(tmp_path, backup=[{"Path": bad_path, "LoadBehavior": 3}])
    assert result.returncode == 1, result.stdout + result.stderr
    assert ran == [] and _backup_map(backup) == {bad_path: 3}


def test_m16_machine_wide_refuses_a_backup_with_out_of_range_load_behavior(tmp_path):
    result, ran, backup = _run_machine_wide(tmp_path, backup=[{"Path": MW_THIRD_PARTY[0], "LoadBehavior": 99}])
    assert result.returncode == 1, result.stdout + result.stderr
    assert ran == [] and _backup_map(backup) == {MW_THIRD_PARTY[0]: 99}


@pytest.mark.parametrize("load_default", ["99", "str"])
def test_m16_machine_wide_does_not_back_up_or_change_a_key_it_would_reject(tmp_path, load_default):
    # An existing value the undo would refuse to restore: skipped, listed, exit 1, nothing written for it.
    result, ran, backup = _run_machine_wide(tmp_path, PF_LOAD_DEFAULT=load_default)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Disabled 0 of 3" in result.stdout and "failed 3" in result.stdout
    assert ran == [] and not backup.exists()


@pytest.mark.parametrize("name", ["Evil*", "Evil/../../../..", "x/../../../..", "a/../b", "a/b", "..", "a..b", "a:b", "Evil[1]"])
def test_m16_machine_wide_skips_add_in_keys_with_hostile_names(tmp_path, name):
    result, ran, backup = _run_machine_wide(tmp_path, PF_EXTRA_KEY=name)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Disabled 3 of 4" in result.stdout and "failed 1" in result.stdout
    assert not any(name in line for line in ran)
    assert name not in backup.read_text(encoding="utf-8-sig")


def test_m16_machine_wide_does_not_write_a_key_that_resolves_elsewhere(tmp_path):
    # Name passes the pattern but the provider says the key is somewhere else: skipped before any write.
    result, ran, backup = _run_machine_wide(tmp_path, PF_EXTRA_KEY="Redirect.Addin", PF_REDIRECT="Redirect")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Disabled 3 of 4" in result.stdout and "does not resolve to the expected add-in key" in result.stdout
    assert not any("Redirect" in line for line in ran)
    assert "Redirect" not in backup.read_text(encoding="utf-8-sig")


def test_m16_machine_wide_undo_does_not_write_a_key_that_resolves_elsewhere(tmp_path):
    redirected = HK64 + "\\Word\\Addins\\Redirect.Addin"
    backup = [{"Path": redirected, "LoadBehavior": 3}, {"Path": MW_THIRD_PARTY[0], "LoadBehavior": 3}]
    result, ran, _ = _run_machine_wide(tmp_path, field="undo_command", backup=backup, PF_REDIRECT="Redirect")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "failed 1" in result.stdout and "does not resolve to the expected add-in key" in result.stdout
    assert ran == [f"STUB Set-ItemProperty {MW_THIRD_PARTY[0]} 3"], ran


def test_m16_machine_wide_uses_literal_paths_for_registry_access():
    action = _m16(MW_ID)
    for script in (action.command, action.undo_command):
        for cmdlet in ("Get-ChildItem", "Get-ItemProperty", "Set-ItemProperty", "Remove-ItemProperty"):
            assert not re.search(cmdlet + r" -Path\b", script), cmdlet
    assert "Test-Path -Path" not in action.undo_command


def test_m16_machine_wide_undo_script_starts_with_the_backup_folder_hardening(tmp_path):
    from portablefix import undo
    from portablefix.backup_acl import references_backup_dir

    step = _m16(MW_ID).undo_command
    assert references_backup_dir(step)
    text = undo.create_undo_script(tmp_path, "run1", steps=[step]).read_text(encoding="utf-8-sig")
    assert undo.SECURE_BACKUP_DIR_PS in text
    assert text.index(undo.SECURE_BACKUP_DIR_PS) < text.index(step)


# --- M9 / M15: whose hive the reports read; repairs check what they started ---


def test_m16_version_report_reads_the_machine_wide_click_to_run_key():
    # ClickToRun\Configuration lives in HKLM; the HKCU read always said "not found".
    command = _m16("office_version_channel_report").command
    assert "HKLM:\\SOFTWARE\\Microsoft\\Office\\ClickToRun\\Configuration" in command
    assert "HKCU" not in command


def test_m16_addins_report_reads_and_names_the_signed_in_users_hive():
    target = _target(target_user.DIFFERENT, CLIENT_SID)
    stubs = [
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path) $true }",
        "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path) "
        "foreach ($p in $Path) { [Console]::Out.WriteLine('STUB Get-ItemProperty ' + $p) } }",
    ]
    result, ran = _run_stubbed(_m16("office_addins_report").command, stubs, ("Test-Path", "Get-ItemProperty"), target)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"User hive read: {target.hive} (signed-in user {CLIENT_SID})" in result.stdout
    assert f"STUB Get-ItemProperty {target.hive}\\Software\\Microsoft\\Office\\Outlook\\Addins\\*" in ran
    assert not any("HKCU" in line for line in ran), ran


def _run_repair(action_id, running=False, exit_code=0):
    stubs = [
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path) $true }",
        "function Get-Process { [CmdletBinding()] param($Name) " + ("[pscustomobject]@{ ProcessName = 'WINWORD' } }" if running else "}"),
        "function Start-Process { [CmdletBinding()] param($FilePath, $ArgumentList, [switch] $Wait, [switch] $PassThru) "
        f"[Console]::Out.WriteLine('STUB Start-Process ' + ($ArgumentList -join ' ')); [pscustomobject]@{{ ExitCode = {exit_code} }} }}",
    ]
    return _run_stubbed(_m16(action_id).command, stubs, ("Test-Path", "Get-Process", "Start-Process"))


@pytest.mark.parametrize("action_id", ["office_quick_repair", "office_online_repair"])
def test_m16_repairs_refuse_while_an_office_app_runs(action_id):
    result, ran = _run_repair(action_id, running=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was started." in result.stdout and ran == []


@pytest.mark.parametrize("action_id", ["office_quick_repair", "office_online_repair"])
@pytest.mark.parametrize("code,expected", [(0, 0), (17, 1)])
def test_m16_repairs_report_the_client_exit_code(action_id, code, expected):
    result, ran = _run_repair(action_id, exit_code=code)
    assert result.returncode == expected, result.stdout + result.stderr
    assert len(ran) == 1 and "scenario=Repair" in ran[0]
    if code:
        assert f"returned exit code {code}" in result.stdout


# --- wave 3 WP4: licence report and new-vs-classic Outlook ----------------------------

FULL_KEY = "VK7JG-NPHTM-C97JM-9MPGT-3V66T"


def _run_licence(tmp_path, vnext_out, ospp_out, target=None):
    office = tmp_path / "PF" / "Microsoft Office" / "Office16"
    office.mkdir(parents=True)
    (office / "vnextdiag.ps1").write_text("# stub", encoding="utf-8")
    (office / "OSPP.VBS").write_text("' stub", encoding="utf-8")
    env = f"$env:ProgramFiles = '{tmp_path / 'PF'}'; ${{env:ProgramFiles(x86)}} = $null"
    stubs = [
        env, OUTLOOK_STUBS[0],
        "function powershell.exe { [Console]::Out.WriteLine('STUB powershell.exe ' + ($args -join ' ')); "
        + "; ".join(f"'{line}'" for line in vnext_out) + " }",
        "function cscript.exe { [Console]::Out.WriteLine('STUB cscript.exe ' + ($args -join ' ')); "
        + "; ".join(f"'{line}'" for line in ospp_out) + " }",
    ]
    return _run_stubbed(_m16("office_license_activation_report").command, stubs, ("powershell.exe", "cscript.exe"),
                        target=target)


def test_m16_licence_report_never_prints_more_than_five_key_characters(tmp_path):
    result, ran = _run_licence(
        tmp_path,
        vnext_out=['"LicenseState":  "Licensed",', f'"ProductKey":  "{FULL_KEY}",'],
        ospp_out=["LICENSE STATUS:  ---LICENSED---", f"Installed key {FULL_KEY}",
                  "Last 5 characters of installed product key: 3V66T"],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert any("vnextdiag.ps1 -action list" in r for r in ran), ran
    assert any("/dstatus" in r for r in ran), ran
    shown = "\n".join(line for line in result.stdout.splitlines() if not line.startswith("STUB "))
    assert "XXXXX-XXXXX-XXXXX-XXXXX-3V66T" in shown
    assert "VK7JG" not in shown and "NPHTM" not in shown and "9MPGT" not in shown
    keys = re.findall(r"(?:[A-Za-z0-9]{5}-){4}[A-Za-z0-9]{5}", shown)
    assert keys and all(k.startswith("XXXXX-XXXXX-XXXXX-XXXXX-") for k in keys), keys
    assert "WARN" not in shown


def test_m16_licence_report_points_to_the_reset_article_when_unlicensed(tmp_path):
    result, _ = _run_licence(tmp_path, vnext_out=[], ospp_out=["LICENSE STATUS:  ---UNLICENSED---"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARN: a licence is not in the licensed state" in result.stdout
    assert "learn.microsoft.com/troubleshoot/microsoft-365-apps/activation/reset-activation-state" in result.stdout


def test_m16_licence_report_without_office_says_so(tmp_path):
    stubs = [f"$env:ProgramFiles = '{tmp_path}'; ${{env:ProgramFiles(x86)}} = $null",
             "function cscript.exe { [Console]::Out.WriteLine('STUB cscript.exe') }"]
    result, ran = _run_stubbed(_m16("office_license_activation_report").command, stubs, ("cscript.exe",))
    assert not ran
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No Office16 licensing tool found" in result.stdout


def test_m16_licence_report_warns_when_run_over_the_shoulder(tmp_path):
    result, _ = _run_licence(tmp_path, vnext_out=[], ospp_out=[],
                             target=_target(target_user.DIFFERENT, CLIENT_SID))
    assert "NOTE: the signed-in user is not the account PortableFix runs as" in result.stdout


OUTLOOK_STUBS = [
    "function Pf-WindowsIdentity { [pscustomobject]@{ User = [pscustomobject]@{ Value = '" + PROCESS_SID + "' } } }",
    "function Get-AppxPackage { [CmdletBinding()] param([string] $Name, [string] $User) "
    "[Console]::Out.WriteLine('STUB Get-AppxPackage ' + $User + ' ' + $Name); "
    "if ($env:PF_NEW) { [pscustomobject]@{ Name = $Name; Version = '1.2025.1.0' } } }",
    "function Get-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) "
    "$p = if ($LiteralPath) { [string]$LiteralPath } else { [string]$Path }; [Console]::Out.WriteLine('STUB Get-Item ' + $p); "
    "$v = @{}; if ($p -like '*App Paths\\OUTLOOK.EXE' -and $p -notlike '*WOW6432Node*' -and $env:PF_CLASSIC) { $v[''] = 'C:\\Office\\OUTLOOK.EXE' }; "
    "if ($p -like '*mailto\\UserChoice') { $v['ProgId'] = $env:PF_MAILTO }; if (-not $v.Count) { return }; "
    "$o = [pscustomobject]@{ V = $v }; $o | Add-Member ScriptMethod GetValue { param($n, $d) if ($this.V.ContainsKey($n)) { $this.V[$n] } else { $d } }; $o }",
]


@pytest.mark.parametrize(("new", "classic", "mailto", "expected"), [
    ("1", "1", "Outlook.URL.mailto.15", ["installed, version 1.2025.1.0", "C:\\Office\\OUTLOOK.EXE",
                                         "Outlook.URL.mailto.15 = classic Outlook", "Both Outlooks are installed"]),
    ("1", "", "AppX123", ["not installed", "AppX123 = a Store app", "Only the new Outlook is installed"]),
    ("", "1", "", ["not installed for the signed-in user", "no default chosen", "Only classic Outlook is installed"]),
])
def test_m16_outlook_new_vs_classic_report(new, classic, mailto, expected):
    env = f"$env:PF_NEW = '{new}'; $env:PF_CLASSIC = '{classic}'; $env:PF_MAILTO = '{mailto}'"
    target = _target(target_user.DIFFERENT, CLIENT_SID)
    result, ran = _run_stubbed(_m16("outlook_new_vs_classic_report").command, [env] + OUTLOOK_STUBS,
                               ("Get-AppxPackage", "Get-Item"), target=target)
    assert result.returncode == 0, result.stdout + result.stderr
    for text in expected:
        assert text in result.stdout, (text, result.stdout)
    # The signed-in user's app list and hive, not the technician's.
    assert f"STUB Get-AppxPackage {CLIENT_SID} Microsoft.OutlookForWindows" in ran
    assert any(r.startswith(f"STUB Get-Item {target.hive}\\Software\\Microsoft\\Windows\\Shell") for r in ran), ran
    assert "UseNewOutlook" not in _m16("outlook_new_vs_classic_report").command

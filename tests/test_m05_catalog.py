import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m05_windows_update" / "actions.yaml"


def test_m05_catalog_loads_16_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m05_windows_update"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 16


def test_m05_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "wu_check_services",
        "wu_restart_services",
        "wu_trigger_detection",
        "wu_driver_updates_report",
        "os_win10_esu_status",
        "wu_pause_status_report",
        "wu_failure_code_triage",
        "wu_safeguard_hold_report",
        "wu_policy_leftovers_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "wu_stop_services",
        "wu_reset_cache",
        "wu_reregister_dlls",
        "wu_pause_updates_7d",
        "wu_full_reset",
        "wu_policy_leftovers_clear",
    }
    assert set(by_risk[RiskLevel.REQUIRES_REBOOT]) == {"wu_uninstall_last_update"}
    assert RiskLevel.DESTRUCTIVE not in by_risk


def test_m05_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "wu_pause_updates_7d",
        "wu_full_reset",
        "wu_check_services",
        "wu_stop_services",
        "wu_reset_cache",
        "wu_restart_services",
        "wu_reregister_dlls",
        "wu_trigger_detection",
        "wu_driver_updates_report",
        "wu_uninstall_last_update",
        "os_win10_esu_status",
        "wu_pause_status_report",
        "wu_failure_code_triage",
        "wu_safeguard_hold_report",
        "wu_policy_leftovers_report",
        "wu_policy_leftovers_clear",
    }


def test_m05_catalog_stop_services_before_reset_cache_before_restart_services():
    module = load_module(CATALOG_PATH)
    ids = [a.id for a in module.actions]
    assert ids.index("wu_stop_services") < ids.index("wu_reset_cache")
    assert ids.index("wu_reset_cache") < ids.index("wu_restart_services")


def test_m05_catalog_undo_commands_present_only_on_stop_services_and_reset_cache():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["wu_stop_services"].undo_command is not None
    assert by_id["wu_reset_cache"].undo_command is not None
    assert by_id["wu_check_services"].undo_command is None
    assert by_id["wu_restart_services"].undo_command is None
    assert by_id["wu_reregister_dlls"].undo_command is None
    assert by_id["wu_trigger_detection"].undo_command is None
    assert by_id["wu_driver_updates_report"].undo_command is None
    assert by_id["wu_uninstall_last_update"].undo_command is None
    assert by_id["os_win10_esu_status"].undo_command is None
    for report in ("wu_failure_code_triage", "wu_safeguard_hold_report", "wu_policy_leftovers_report"):
        assert by_id[report].undo_command is None, report
    assert by_id["wu_policy_leftovers_clear"].undo_command is not None


def test_m05_catalog_driver_updates_report_uses_wua_com_api_not_trigger_detection():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "wu_driver_updates_report")
    assert action.risk == RiskLevel.SAFE
    assert "Microsoft.Update.Session" in action.command
    assert "UsoClient" not in action.command
    # A live WUA search against Microsoft Update can take several minutes -
    # the default 300s inactivity timeout is too tight for a single silent
    # long-running COM call with no interim output.
    assert action.inactivity_timeout_sec == 600


def test_m05_catalog_uninstall_last_update_requires_reboot():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "wu_uninstall_last_update")
    assert action.risk == RiskLevel.REQUIRES_REBOOT
    assert action.restart_before_next is True
    assert action.undo_command is None
    # wusa /quiet uninstall is refused by Windows (disabled since 1507).
    assert "wusa" not in action.command
    assert "/Remove-Package" in action.command and "/NoRestart" in action.command
    # DISM's text is localized: only its exit code may decide.
    assert "-match" not in action.command.split("dism.exe", 1)[1]
    assert "Select-String" not in action.command


BASE_PKG = "Package_for_RollupFix~31bf3856ad364e35~amd64~~26100.1.1.0"
OLD_PKG = "Package_for_RollupFix~31bf3856ad364e35~amd64~~26100.4061.1.8"
NEW_PKG = "Package_for_RollupFix~31bf3856ad364e35~amd64~~26100.4349.1.10"

UNINSTALL_STUBS = r"""
function Get-ChildItem { [CmdletBinding()] param([string] $LiteralPath) foreach ($n in $global:PKGS.Keys) { [pscustomobject]@{ PSChildName = $n; PSPath = 'CBS::' + $n } } }
function Get-ItemProperty { [CmdletBinding()] param([string] $LiteralPath) $global:PKGS[$LiteralPath.Substring(5)] }
function dism.exe { [Console]::Out.WriteLine('STUB dism ' + ($args -join ' ')); [Console]::Out.WriteLine('Hotfix lokalizovaný text'); $global:LASTEXITCODE = $global:DISM_EXIT }
foreach ($n in 'Get-ChildItem', 'Get-ItemProperty', 'dism.exe') { if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') { exit 97 } }
"""


def _filetime(days_ago: float) -> int:
    from datetime import datetime, timedelta, timezone

    moment = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return int((moment - datetime(1601, 1, 1, tzinfo=timezone.utc)).total_seconds() * 10_000_000)


def _run_uninstall(packages, dism_exit=3010):
    """packages: {servicing package name: (CurrentState, days since install)}."""
    rows = []
    for name, (state, days) in packages.items():
        ft = _filetime(days)
        rows.append(
            f"{_ps_quote(name)} = [pscustomobject]@{{ CurrentState = {state}; InstallTimeHigh = {ft >> 32}; InstallTimeLow = {ft & 0xFFFFFFFF} }}"
        )
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "wu_uninstall_last_update").command
    script = "\n".join([
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
        "$global:PKGS = [ordered]@{ " + "; ".join(rows) + " }",
        f"$global:DISM_EXIT = {dism_exit}",
        UNINSTALL_STUBS, command,
    ])
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system lookup was not stubbed - refusing to run the real one"
    return result


def test_m05_uninstall_last_update_removes_the_newest_installed_rollup_with_dism():
    # Listed oldest-first and newest-in-the-middle on purpose: the install
    # time decides, not the enumeration order; the base image package and a
    # superseded package (state 80) are never candidates.
    result = _run_uninstall({BASE_PKG: (112, 400), NEW_PKG: (112, 3), OLD_PKG: (112, 40), "Package_for_RollupFix~x~amd64~~26100.9999.1.1": (80, 1)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Newest installed cumulative update package: " + NEW_PKG in result.stdout
    assert f"STUB dism /Online /Remove-Package /PackageName:{NEW_PKG} /NoRestart" in result.stdout
    assert "Removal of " + NEW_PKG + " started (DISM exit code 3010). Restart required" in result.stdout


def test_m05_uninstall_last_update_accepts_exit_code_zero_too():
    result = _run_uninstall({OLD_PKG: (112, 40)}, dism_exit=0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DISM exit code 0" in result.stdout


@pytest.mark.parametrize("packages", [{}, {BASE_PKG: (112, 400)}, {OLD_PKG: (80, 3)}])
def test_m05_uninstall_last_update_refuses_when_there_is_no_update_to_remove(packages):
    result = _run_uninstall(packages)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "there is no update to uninstall" in result.stdout
    assert "STUB dism" not in result.stdout


def test_m05_uninstall_last_update_reports_a_failed_removal_honestly():
    result = _run_uninstall({OLD_PKG: (112, 40)}, dism_exit=-2146498555)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "DISM could not remove " + OLD_PKG + " (exit code -2146498555, 0x800F0805)" in result.stdout
    assert "Uninstall updates" in result.stdout
    assert "Restart required" not in result.stdout


def test_m05_reset_cache_in_use_warning_fails_and_points_at_stop_services():
    # A folder still locked by a running service used to print a WARNING and
    # exit 0 - the report/history showed success and an undo was recorded for
    # a reset that never happened. Name the real step that fixes it.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    command = by_id["wu_reset_cache"].command
    warning_branch = command[command.index("still in use"):]
    assert "exit 1" in warning_branch
    assert f'"{by_id["wu_stop_services"].label_en}"' in warning_branch


def test_m05_reset_cache_removes_stale_bak_before_rename_so_a_rerun_works():
    # Rename-Item fails when <folder>.bak is left over from an earlier reset,
    # so a second run on the same machine could never succeed. The stale .bak
    # goes through the junction-safe helper (tests/test_safe_delete.py).
    module = load_module(CATALOG_PATH)
    command = next(a for a in module.actions if a.id == "wu_reset_cache").command
    for folder in ("SoftwareDistribution", "System32\\catroot2"):
        bak_removal = f'$null = Remove-PfSafe "$env:WINDIR\\{folder}.bak"'
        rename = f'Rename-Item -Path "$env:WINDIR\\{folder}"'
        assert bak_removal in command, folder
        assert command.index(bak_removal) < command.index(rename), folder


def test_m05_reregister_dlls_checks_each_regsvr32_exit_code():
    # regsvr32 is a GUI-subsystem exe: a bare call returns before it finishes
    # and its exit code was never looked at, so the action always "worked".
    # Start-Process -Wait -PassThru gives a real ExitCode per dll; dlls not
    # present on this Windows build are skipped, not counted as failures.
    module = load_module(CATALOG_PATH)
    command = next(a for a in module.actions if a.id == "wu_reregister_dlls").command
    for token in ("Start-Process", "-Wait", "-PassThru", "Test-Path", "$r.ExitCode"):
        assert token in command, token
    assert "regsvr32.exe /s" not in command
    assert command.index("Test-Path") < command.index("Start-Process")
    assert "exit 1" in command[command.rindex("if ($failed.Count -gt 0)"):]


# --- G29 os_win10_esu_status -----------------------------------------------------
#
# The real catalog command runs in PowerShell against stubbed registry,
# servicing, WUA, service and identity lookups (functions win over cmdlets
# in command lookup); the script refuses to run (exit 97) unless every
# stubbed name resolves to the stub.

ESU_ID = "os_win10_esu_status"
STUB_GUARD_EXIT = 97
CV_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"
CBS_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing\\Packages"
ESU_HKCU = "HKCU:\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Windows\\ConsumerESU"
ESU_HKLM = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Windows\\ConsumerESU"
UNINSTALL_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
SECURITY_UPDATES = "0fa1201d-4330-4fa8-8ae9-b877473b6441"
DEFINITION_UPDATES = "e0789628-ce08-4437-be74-2495b842f43b"
# UBR 6575 = the November 2025 ESU update, above the last public 6456.
WIN10 = {"CurrentBuildNumber": "19045", "UBR": 6575, "EditionID": "Professional", "DisplayVersion": "22H2",
         "InstallationType": "Client"}

ESU_STUB_HELPERS = r"""
function Pf-Ft($days, $part) { $ft = [DateTime]::UtcNow.AddDays(-$days).ToFileTimeUtc() -bor 2147483648; if ($part -eq 'hi') { [int]($ft -shr 32) } else { [BitConverter]::ToInt32([BitConverter]::GetBytes([int64]($ft -band 4294967295)), 0) } }
function Get-ItemProperty { [CmdletBinding()] param([string] $LiteralPath) if ($global:REG.ContainsKey($LiteralPath)) { $global:REG[$LiteralPath] } }
function Get-ChildItem { [CmdletBinding()] param([string] $LiteralPath) if ($global:KIDS.ContainsKey($LiteralPath)) { $global:KIDS[$LiteralPath] } }
function New-Object { [CmdletBinding()] param([string] $ComObject) if ($null -eq $global:WUH) { throw [System.Runtime.InteropServices.COMException]::new('Trieda nie je zaregistrovaná.') }; $searcher = [pscustomobject]@{}; $searcher | Add-Member ScriptMethod GetTotalHistoryCount { @($global:WUH).Count }; $searcher | Add-Member ScriptMethod QueryHistory { param($start, $count) $global:WUH }; $session = [pscustomobject]@{ S = $searcher }; $session | Add-Member ScriptMethod CreateUpdateSearcher { $this.S }; $session }
function Get-Service { [CmdletBinding()] param([string] $Name) if ($global:SVC -and $Name -eq '0patchservice') { [pscustomobject]@{ Name = $Name; Status = 'Running' } } }
function Pf-WindowsIdentity { if (-not $env:PF_WHO_NAME) { throw [System.Security.SecurityException]::new('Prístup odmietnutý.') }; [pscustomobject]@{ Name = $env:PF_WHO_NAME; User = [pscustomobject]@{ Value = $env:PF_WHO_SID } } }
function Get-CimInstance { [CmdletBinding()] param([string] $ClassName) [pscustomobject]@{ UserName = $env:PF_CONSOLE_USER } }
"""

# [Security.Principal.WindowsIdentity]::GetCurrent() is a .NET static call a
# PowerShell function cannot shadow, so the harness swaps exactly that call
# for a stub; with_identity_stub() refuses a command that reads the identity
# any other way.
IDENTITY_CALL = "[Security.Principal.WindowsIdentity]::GetCurrent()"


def with_identity_stub(command: str) -> str:
    assert IDENTITY_CALL in command
    stubbed = command.replace(IDENTITY_CALL, "(Pf-WindowsIdentity)")
    assert "WindowsIdentity]" not in stubbed and "whoami" not in stubbed
    return stubbed


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ps_obj(values: dict) -> str:
    def val(v):
        if isinstance(v, bool):
            return "$true" if v else "$false"
        if isinstance(v, int):
            return str(v)
        return _ps_quote(v)
    return "[pscustomobject]@{ " + "; ".join(f"{_ps_quote(k)} = {val(v)}" for k, v in values.items()) + " }"


def _esu_command():
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == ESU_ID).command


# M8: the only clock read that decides "Consumer ESU has ended". The harness
# pins it (the install-age math keeps the real clock); None keeps the real one.
ESU_ENDED_EXPR = "$ended = $now -ge [DateTime]::new(2027, 10, 13, 0, 0, 0, [DateTimeKind]::Utc)"
CLIENT_HIVE = "Registry::HKEY_USERS\\S-1-5-21-1-2-3-1002"


def _run_esu(tmp_path, cv=WIN10, rollups=(), hkcu=None, hklm=None, wu_history=None, patch_service=False,
             patch_uninstall=None, who=("PC\\technik", "S-1-5-21-1-2-3-1001"), console=None, dll=True,
             esu_ended=False, user_hive=None):
    """rollups: (package name, CurrentState, days ago). wu_history: None = WUA
    unavailable, else (operation, result code, days ago, [category ids]).
    user_hive: values of the client's ConsumerESU key, handed over through
    the $__pfUserHive prelude (hkcu then stands for the technician's)."""
    windows = tmp_path / "Windows"
    (windows / "System32").mkdir(parents=True, exist_ok=True)
    if dll:
        (windows / "System32" / "ConsumerESUMgr.dll").write_bytes(b"MZ")
    reg = [f"{_ps_quote(CV_KEY)} = {_ps_obj(cv)}"] if cv is not None else []
    kids = []
    packages = []
    for i, (name, state, days) in enumerate(rollups):
        path = f"{CBS_KEY}\\{name}"
        packages.append(f"[pscustomobject]@{{ PSChildName = {_ps_quote(name)}; PSPath = {_ps_quote(path)} }}")
        reg.append(f"{_ps_quote(path)} = [pscustomobject]@{{ CurrentState = {state}; "
                   f"InstallTimeHigh = (Pf-Ft {days} 'hi'); InstallTimeLow = (Pf-Ft {days} 'lo') }}")
    # An unrelated package the command must skip by name.
    packages.append(f"[pscustomobject]@{{ PSChildName = 'Package_for_KB5000000~31bf3856ad364e35~amd64~~19041.1'; "
                    f"PSPath = {_ps_quote(CBS_KEY + chr(92) + 'Package_for_KB5000000')} }}")
    kids.append(f"{_ps_quote(CBS_KEY)} = @({', '.join(packages)})")
    if hkcu is not None:
        reg.append(f"{_ps_quote(ESU_HKCU)} = {_ps_obj(hkcu)}")
    if hklm is not None:
        reg.append(f"{_ps_quote(ESU_HKLM)} = {_ps_obj(hklm)}")
    if user_hive is not None:
        reg.append(f"{_ps_quote(CLIENT_HIVE + ESU_HKCU[len('HKCU:'):])} = {_ps_obj(user_hive)}")
    command = with_identity_stub(_esu_command())
    if esu_ended is not None:
        assert ESU_ENDED_EXPR in command
        command = command.replace(ESU_ENDED_EXPR, "$ended = " + ("$true" if esu_ended else "$false"))
    if user_hive is not None:
        command = f"$__pfUserHive = {_ps_quote(CLIENT_HIVE)}; $__pfUserSid = 'S-1-5-21-1-2-3-1002'; " + command
    if patch_uninstall:
        path = UNINSTALL_KEY + "\\{0PATCH}"
        kids.append(f"{_ps_quote(UNINSTALL_KEY)} = @([pscustomobject]@{{ PSChildName = '{{0PATCH}}'; PSPath = {_ps_quote(path)} }})")
        reg.append(f"{_ps_quote(path)} = [pscustomobject]@{{ DisplayName = {_ps_quote(patch_uninstall)} }}")
    if wu_history is None:
        wuh = "$null"
    else:
        entries = []
        for op, rc, days, cats in wu_history:
            cat_objs = ", ".join(f"[pscustomobject]@{{ CategoryID = {_ps_quote(c)} }}" for c in cats)
            entries.append(f"[pscustomobject]@{{ Operation = {op}; ResultCode = {rc}; "
                           f"Date = [DateTime]::UtcNow.AddDays(-{days}); Categories = @({cat_objs}) }}")
        wuh = "@(" + ", ".join(entries) + ")"
    # Swapped in the text, not set in the process: with $env:SystemRoot
    # elsewhere .NET may fail to load the assembly behind Write-Output, and
    # PowerShell ends with exit code 1 and no output at all.
    assert "$env:SystemRoot" in command
    command = command.replace("$env:SystemRoot", _ps_quote(str(windows)))
    env_vars = {"PF_WHO_NAME": who[0] if who else "", "PF_WHO_SID": who[1] if who else "",
                "PF_CONSOLE_USER": console if console is not None else (who[0] if who else "")}
    script = "\n".join(
        ["[Console]::OutputEncoding=[Text.Encoding]::UTF8"]
        + [f"$env:{k} = {_ps_quote(v)}" for k, v in env_vars.items()]
        + [ESU_STUB_HELPERS,
           "$global:REG = @{ " + "; ".join(reg) + " }",
           "$global:KIDS = @{ " + "; ".join(kids) + " }",
           f"$global:WUH = {wuh}",
           f"$global:SVC = {'$true' if patch_service else '$false'}",
           "foreach ($n in 'Get-ItemProperty', 'Get-ChildItem', 'New-Object', 'Get-Service', 'Pf-WindowsIdentity', 'Get-CimInstance') { "
           f"if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') {{ exit {STUB_GUARD_EXIT} }} }}",
           command]
    )
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system lookup was not stubbed - refusing to run the real one"
    return result


def _verdict(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


ROLLUP = "Package_for_RollupFix~31bf3856ad364e35~amd64~~19041.6575.1.6"
ENROLLED = {"ESUEligibility": 3, "ESUEligibilityResult": 1}


def test_esu_windows_11_is_not_applicable(tmp_path):
    result = _run_esu(tmp_path, cv=dict(WIN10, CurrentBuildNumber="26100", UBR=6584, DisplayVersion="24H2"),
                      rollups=[(ROLLUP, 112, 10.5)])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Windows build: 26100.6584 (EditionID Professional, DisplayVersion 24H2" in result.stdout
    assert _verdict(result.stdout) == "VERDICT: NOT APPLICABLE - Windows 11 (build 26100): Windows 10 ESU does not apply."
    assert "ConsumerESU" not in result.stdout


def test_esu_windows_11_unpatched_still_warns(tmp_path):
    result = _run_esu(tmp_path, cv=dict(WIN10, CurrentBuildNumber="22631"), rollups=[(ROLLUP, 112, 80.5)])
    assert "WARNING: the last cumulative update is 80 days old" in _verdict(result.stdout)


def test_esu_enrolled_and_patched_is_ok(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hkcu=ENROLLED)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Windows build: 19045.6575 (EditionID Professional, DisplayVersion 22H2, InstallationType Client)" in out
    assert re.search(r"Last cumulative update installed: \d{4}-\d{2}-\d{2} \(10 days ago; source: servicing package "
                     + re.escape(ROLLUP), out), out
    assert f"{ESU_HKCU}: ESUEligibility = 3 DeviceEnrolled, ESUEligibilityResult = 1 SUCCESS" in out
    assert f"{ESU_HKLM}: ESUEligibility = not set, ESUEligibilityResult = not set" in out
    assert "Consumer ESU component (ConsumerESUMgr.dll): present." in out
    assert "0patch agent: not installed." in out
    assert _verdict(out) == "VERDICT: OK - enrolled in Consumer ESU and patched (last cumulative update 10 days ago)."
    # The end date is data, never "today"/"days left" computed from the clock.
    assert "Consumer ESU end date (Microsoft): 2027-10-12." in out
    assert "Options: 1) upgrade to Windows 11" in out and "3) a new PC." in out
    assert "HKCU = registry hive of PC\\technik (S-1-5-21-1-2-3-1001)" in out
    assert "ESU updates: installed - build 19045.6575 is newer than 19045.6456" in out
    assert "WARNING" not in out


def test_esu_newest_installed_rollup_wins_and_superseded_or_staged_ones_are_ignored(tmp_path):
    rollups = [(ROLLUP, 112, 20.5), ("Package_for_RollupFix~31bf3856ad364e35~amd64~~19041.6500.1.1", 80, 2.5),
               ("Package_for_RollupFix~31bf3856ad364e35~amd64~~19041.6400.1.1", 112, 50.5)]
    result = _run_esu(tmp_path, rollups=rollups, hkcu=ENROLLED)
    assert "(20 days ago; source: servicing package " + ROLLUP in result.stdout


def test_esu_enrolled_via_microsoft_account_in_hklm_but_unpatched(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 50.5)], hklm={"ESUEligibility": 5, "ESUEligibilityResult": 1})
    assert f"{ESU_HKLM}: ESUEligibility = 5 MSAEnrolled" in result.stdout
    assert _verdict(result.stdout) == (
        "VERDICT: ACTION NEEDED - enrolled in Consumer ESU, but the last cumulative update is 50 days old: run Windows Update."
    )


def test_esu_not_enrolled_and_unpatched_lists_the_options(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 60.5)], hkcu={"ESUEligibility": 2, "ESUEligibilityResult": 1})
    assert result.returncode == 0
    assert "ESUEligibility = 2 Eligible (not enrolled)" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: UNPATCHED - Windows 10 without an ESU enrollment and the last "
                                              "cumulative update is 60 days old")
    assert "Options: " in result.stdout


def test_esu_exactly_45_days_is_still_patched(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 45.2)], hkcu=ENROLLED)
    assert _verdict(result.stdout).startswith("VERDICT: OK")
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 46.2)], hkcu=ENROLLED)
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED")


def test_esu_reenroll_required(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hkcu={"ESUEligibility": 4, "ESUEligibilityResult": 1})
    assert "ESUEligibility = 4 ReEnrollReq" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED - the Consumer ESU enrollment must be renewed")


NOT_ENROLLED = {"ESUEligibility": 2, "ESUEligibilityResult": 1}
LAST_PUBLIC = dict(WIN10, UBR=6456)


def test_esu_fresh_reinstall_on_the_last_public_update_is_unpatched(tmp_path):
    # A reinstall/reset/repair upgrade reinstalls the October 2025 update
    # with a fresh InstallTime - the date alone must not read as patched.
    result = _run_esu(tmp_path, cv=LAST_PUBLIC, rollups=[(ROLLUP, 112, 3.5)], hkcu=NOT_ENROLLED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ESU updates: none installed - build 19045.6456 is at or below 19045.6456" in result.stdout
    verdict = _verdict(result.stdout)
    assert verdict.startswith("VERDICT: UNPATCHED - Windows 10 without an ESU enrollment and no update newer than "
                              "the last public one (2025-10-14)"), verdict
    assert "installed only 3 days ago, but it is the public one of 2025-10-14 or older" in verdict
    assert "PATCHED -" not in verdict.replace("UNPATCHED -", "") and "key-based" not in verdict
    # Even with no ESU state at all and an older UBR, never PATCHED.
    result = _run_esu(tmp_path, cv=dict(WIN10, UBR=6093), rollups=[(ROLLUP, 112, 3.5)])
    assert _verdict(result.stdout).startswith("VERDICT: UNPATCHED")


def test_esu_enrolled_but_no_esu_update_yet(tmp_path):
    result = _run_esu(tmp_path, cv=LAST_PUBLIC, rollups=[(ROLLUP, 112, 3.5)], hkcu=ENROLLED)
    assert _verdict(result.stdout).startswith(
        "VERDICT: ACTION NEEDED - enrolled in Consumer ESU, but no ESU update is installed yet (build 19045.6456): "
        "run Windows Update.")


def test_esu_pre_22h2_never_gets_esu_updates(tmp_path):
    result = _run_esu(tmp_path, cv=dict(WIN10, CurrentBuildNumber="19044", UBR=9999), rollups=[(ROLLUP, 112, 3.5)])
    assert "ESU updates: not possible" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: UNPATCHED")


def test_esu_unreadable_ubr_with_explicit_not_enrolled_state_is_not_patched(tmp_path):
    cv = {k: v for k, v in WIN10.items() if k != "UBR"}
    result = _run_esu(tmp_path, cv=cv, rollups=[(ROLLUP, 112, 3.5)], hkcu=NOT_ENROLLED)
    assert "ESU updates: unknown - the build revision (UBR) could not be read." in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: CHECK - the ESU state says not enrolled")
    # Without an explicit not-enrolled state the date is all there is.
    result = _run_esu(tmp_path, cv=cv, rollups=[(ROLLUP, 112, 3.5)])
    assert _verdict(result.stdout).startswith("VERDICT: PATCHED - no Consumer ESU enrollment recorded here")


def test_esu_inactive_microsoft_account_asks_to_sign_in(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 59.5)], hkcu={"ESUEligibility": 13, "ESUEligibilityResult": 14})
    assert "ESUEligibility = 13 WarnInactiveMSA" in result.stdout
    assert _verdict(result.stdout).startswith(
        "VERDICT: ACTION NEEDED - the Microsoft account used for the Consumer ESU enrollment is inactive: sign in")


def test_esu_values_outside_the_public_decoding_are_unknown(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hkcu={"ESUEligibility": 99, "ESUEligibilityResult": "x"})
    assert f"{ESU_HKCU}: ESUEligibility = 99 Unknown, ESUEligibilityResult = x Unknown" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: PATCHED - no Consumer ESU enrollment recorded here, yet an "
                                              "ESU update is installed")


def test_esu_key_based_esu_is_named(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hklm={"ESUEligibility": 1, "ESUEligibilityResult": 12})
    assert "ESUEligibilityResult = 12 KEY_BASED_ESU" in result.stdout
    assert _verdict(result.stdout).endswith("(key-based ESU reported).")


def test_esu_falls_back_to_security_updates_in_wua_history(tmp_path):
    # A Defender definition update from yesterday must not count as a
    # cumulative update; a failed install neither.
    history = [(1, 2, 1.5, [DEFINITION_UPDATES]), (1, 4, 3.5, [SECURITY_UPDATES]),
               (1, 2, 20.5, [SECURITY_UPDATES]), (2, 2, 2.5, [SECURITY_UPDATES])]
    result = _run_esu(tmp_path, rollups=(), wu_history=history, hkcu=ENROLLED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("(20 days ago; source: Windows Update history - newest security update of any product, "
            "not necessarily a Windows cumulative update") in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_esu_patch_age_unknown(tmp_path):
    result = _run_esu(tmp_path, rollups=(), wu_history=None)
    assert "Last cumulative update installed: unknown" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: UNKNOWN - no Consumer ESU enrollment recorded here")
    result = _run_esu(tmp_path, rollups=(), wu_history=None, hkcu=ENROLLED)
    assert _verdict(result.stdout).startswith("VERDICT: CHECK - enrolled in Consumer ESU")


def test_esu_detects_0patch_by_service_and_uninstall_entry(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 60.5)], patch_service=True, patch_uninstall="0patch Agent")
    assert ("0patch agent: installed - service 0patchservice (Running), installed program 0patch Agent. "
            "Its micropatches cover selected vulnerabilities only") in result.stdout
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 60.5)], patch_uninstall="Some Other App")
    assert "0patch agent: not installed." in result.stdout


def test_esu_warns_when_hkcu_is_not_the_signed_in_users(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], console="PC\\zakaznik")
    assert "WARNING: the signed-in user is PC\\zakaznik, but PortableFix runs as PC\\technik" in result.stdout
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], who=None, console="PC\\zakaznik")
    assert "identity lookup failed, name unknown" in result.stdout


def test_m8_esu_reads_the_signed_in_users_hive_from_the_prelude(tmp_path):
    # The technician's HKCU says enrolled; the client's hive says eligible only.
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 60.5)], hkcu=ENROLLED,
                      user_hive={"ESUEligibility": 2, "ESUEligibilityResult": 1}, console="PC\\zakaznik")
    out = result.stdout
    assert f"User registry hive read: {CLIENT_HIVE}" in out
    assert f"{CLIENT_HIVE}\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Windows\\ConsumerESU: ESUEligibility = 2" in out
    assert "WARNING: the signed-in user" not in out and "HKCU:" not in out
    assert _verdict(out).startswith("VERDICT: UNPATCHED")


@pytest.mark.parametrize("hkcu", [ENROLLED, {"ESUEligibility": 4, "ESUEligibilityResult": 1},
                                  {"ESUEligibility": 13, "ESUEligibilityResult": 14}])
def test_m8_esu_after_the_end_date_an_enrolled_pc_is_out_of_support(tmp_path, hkcu):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hkcu=hkcu, esu_ended=True)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert _verdict(out).startswith("VERDICT: OUT OF SUPPORT - Consumer ESU ended on 2027-10-12")
    assert "Consumer ESU end date (Microsoft): 2027-10-12. It has ended" in out
    assert "Consumer ESU until" not in out and "2) commercial ESU - organisations only" in out


def test_m8_esu_after_the_end_date_a_recent_esu_update_without_enrollment_is_commercial(tmp_path):
    result = _run_esu(tmp_path, rollups=[(ROLLUP, 112, 10.5)], hklm={"ESUEligibility": 1, "ESUEligibilityResult": 12},
                      esu_ended=True)
    assert _verdict(result.stdout).startswith("VERDICT: PATCHED - no Consumer ESU enrollment recorded here")


def test_esu_missing_component_and_pre_22h2_build(tmp_path):
    result = _run_esu(tmp_path, cv=dict(WIN10, CurrentBuildNumber="19044"), rollups=[(ROLLUP, 112, 10.5)], dll=False)
    assert "Consumer ESU component (ConsumerESUMgr.dll): missing" in result.stdout
    assert "ESU needs Windows 10 22H2 (build 19045); this PC runs build 19044" in result.stdout


@pytest.mark.parametrize("cv,verdict", [
    (dict(WIN10, InstallationType="Server", CurrentBuildNumber="17763"), "VERDICT: NOT APPLICABLE - Windows Server"),
    # Server Core reports its own InstallationType; Server 2025 shares 26100.
    (dict(WIN10, InstallationType="Server Core", EditionID="ServerStandard", CurrentBuildNumber="20348"),
     "VERDICT: NOT APPLICABLE - Windows Server"),
    (dict(WIN10, InstallationType="", EditionID="ServerDatacenter", CurrentBuildNumber="26100"),
     "VERDICT: NOT APPLICABLE - Windows Server"),
    (dict(WIN10, EditionID="EnterpriseS", CurrentBuildNumber="19044"), "VERDICT: NOT APPLICABLE - Windows 10 LTSC/LTSB edition (EnterpriseS)"),
    (dict(WIN10, EditionID="IoTEnterpriseS", CurrentBuildNumber="19044"), "VERDICT: NOT APPLICABLE - Windows 10 LTSC/LTSB edition (IoTEnterpriseS)"),
    (dict(WIN10, CurrentBuildNumber="9600"), "VERDICT: NOT APPLICABLE - build 9600 is not Windows 10."),
])
def test_esu_other_editions_are_not_applicable(tmp_path, cv, verdict):
    result = _run_esu(tmp_path, cv=cv, rollups=[(ROLLUP, 112, 10.5)])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith(verdict)


def test_esu_unreadable_build_fails(tmp_path):
    result = _run_esu(tmp_path, cv=None)
    assert result.returncode == 1
    assert "the Windows build is unknown" in result.stdout


def test_esu_is_read_only_and_never_parses_localized_text():
    command = _esu_command()
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == ESU_ID)
    assert action.risk == RiskLevel.SAFE and action.preview_command is None
    for verb in ("Set-", "New-Item", "Remove-", "reg add", "Install-", "wusa", "Start-Service"):
        assert verb not in command, verb
    # KB titles, Get-HotFix dates and exception messages are localized or
    # unreliable; the only patterns are registry/package names and edition ids.
    for forbidden in ("Get-HotFix", "Win32_QuickFixEngineering", ".Title", ".Message", "Select-String", "-replace"):
        assert forbidden not in command, forbidden
    assert set(re.findall(r"-match '([^']*)'", command)) == {"^(IoT)?EnterpriseS"}
    assert set(re.findall(r"-like '([^']*)'", command)) == {"Package_for_RollupFix*", "0patch*", "Server*"}
    # ProductName says "Windows 10" on Windows 11 - the build decides.
    assert "ProductName" not in command


# Target is Windows PowerShell 5.1: the scripts must parse, and none may use
# PS7-only syntax (??, ?., ternary, &&/||) that pwsh accepts but 5.1 rejects.
PARSE_CHECKER = (
    "$s = Get-Content -Raw -Encoding UTF8 -LiteralPath $env:PFSCRIPTS_FILE | ConvertFrom-Json; "
    "foreach ($p in $s.PSObject.Properties) { $t = $null; $e = $null; "
    "$ast = [System.Management.Automation.Language.Parser]::ParseInput($p.Value, [ref]$t, [ref]$e); "
    "foreach ($x in @($e)) { if ($x) { Write-Output ('ERR ' + $p.Name + ': ' + $x.Message) } }; "
    "$ps7 = @($t | Where-Object { [string]$_.Kind -in @('QuestionQuestion','QuestionQuestionEquals','QuestionDot','QuestionLBracket','AndAnd','OrOr') }); "
    "$ps7 += @($ast.FindAll({ param($n) $n.GetType().Name -in @('TernaryExpressionAst','PipelineChainAst') }, $true)); "
    "if ($ps7.Count) { Write-Output ('ERR ' + $p.Name + ': PowerShell 7-only syntax') } }; "
    "Write-Output PARSE_DONE"
)


def test_m05_catalog_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    module = load_module(CATALOG_PATH)
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in module.actions
        for field in ("command", "undo_command", "preview_command")
        if getattr(a, field)
    }
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=dict(os.environ, PFSCRIPTS_FILE=str(scripts_file)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


# --- wu_pause_status_report -------------------------------------------------------

PAUSE_UX = "HKLM:\\SOFTWARE\\Microsoft\\WindowsUpdate\\UX\\Settings"
PAUSE_POLICY_AU = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate\\AU"


def _pause_run(table):
    from report_rig import registry_stub, run_ps

    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "wu_pause_status_report")
    return action, run_ps(action.command, [registry_stub(table)])


def test_wu_pause_status_report_is_a_read_only_registry_report():
    action, _ = _pause_run({})
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None and action.items_command is None
    for verb in ("Set-ItemProperty", "Remove-ItemProperty", "New-Item", "Start-Service", "Stop-Service"):
        assert verb not in action.command, verb


def test_wu_pause_status_report_says_paused_while_the_expiry_is_in_the_future():
    # Run under the Slovak culture (report_rig): the ISO timestamp must be parsed invariantly.
    _, result = _pause_run({PAUSE_UX: {"PauseUpdatesExpiryTime": "2999-12-31T10:00:00Z"}})
    assert result.returncode == 0, result.stderr
    assert "VERDICT: PAUSED" in result.stdout and "2999-12-31 10:00 UTC" in result.stdout


def test_wu_pause_status_report_ignores_a_past_expiry_and_an_empty_registry():
    for table in ({PAUSE_UX: {"PauseUpdatesExpiryTime": "2001-01-01T00:00:00Z"}}, {}):
        _, result = _pause_run(table)
        assert result.returncode == 0, result.stderr
        assert "VERDICT: NOT PAUSED" in result.stdout, table


def test_wu_pause_status_report_notes_a_policy_that_disables_updates_separately():
    _, result = _pause_run({PAUSE_POLICY_AU: {"NoAutoUpdate": 1}})
    assert "VERDICT: NOT PAUSED" in result.stdout
    assert "NOTE: a policy disables automatic updates" in result.stdout


# --- wu_pause_updates_7d / wu_full_reset (review group B) ---------------------------

PAUSE_NAMES = ["PauseUpdatesStartTime", "PauseUpdatesExpiryTime", "PauseFeatureUpdatesStartTime",
               "PauseFeatureUpdatesEndTime", "PauseQualityUpdatesStartTime", "PauseQualityUpdatesEndTime"]
REG_WRITE_STUBS = (
    "function Get-Item { [CmdletBinding()] param([string] $LiteralPath) if ($global:PfReg.ContainsKey($LiteralPath)) { $LiteralPath } }; "
    "function New-Item { [CmdletBinding()] param([string] $Path, [switch] $Force) $global:PfReg[$Path] = @{} }; "
    "function New-ItemProperty { [CmdletBinding()] param([string] $LiteralPath, [string] $Name, $Value, [string] $PropertyType, [switch] $Force) "
    "$global:PfReg[$LiteralPath][$Name] = $Value }; "
    "function Remove-ItemProperty { [CmdletBinding()] param([string] $LiteralPath, [string] $Name) $global:PfReg[$LiteralPath].Remove($Name) }; "
    "function Show-PfUx { $h = $global:PfReg['" + PAUSE_UX + "']; foreach ($k in @($h.Keys | Sort-Object)) { Write-Output ('UX ' + $k + '=' + $h[$k]) } }"
)
REG_NAMES = ("Get-ItemProperty", "Get-Item", "New-Item", "New-ItemProperty", "Remove-ItemProperty")


def _m05_action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _ux(stdout):
    return dict(line[3:].split("=", 1) for line in stdout.splitlines() if line.startswith("UX "))


def test_wu_pause_writes_all_six_values_seven_days_ahead_and_undo_restores_the_prior_ones(tmp_path):
    from report_rig import ps_quote, registry_stub, run_ps

    action = _m05_action("wu_pause_updates_7d")
    env = f"$env:ProgramData = {ps_quote(tmp_path)}"
    table = {PAUSE_UX: {"PauseUpdatesExpiryTime": "2020-01-01T00:00:00Z"}}
    result = run_ps(action.command + "; Show-PfUx", [env, registry_stub(table), REG_WRITE_STUBS], REG_NAMES)
    assert result.returncode == 0, result.stdout + result.stderr
    ux = _ux(result.stdout)
    assert sorted(ux) == sorted(PAUSE_NAMES)
    start, end = ux["PauseUpdatesStartTime"], ux["PauseUpdatesExpiryTime"]
    from datetime import datetime
    days = datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ")
    assert days.days == 7 and ux["PauseQualityUpdatesEndTime"] == end and ux["PauseFeatureUpdatesStartTime"] == start
    backup = json.loads((tmp_path / "PortableFix" / "wu_pause_updates_7d_backup.json").read_text(encoding="utf-8-sig"))
    assert backup["PauseUpdatesExpiryTime"] == "2020-01-01T00:00:00Z" and backup["PauseUpdatesStartTime"] is None
    paused = {PAUSE_UX: dict(ux)}
    undone = run_ps(action.undo_command + "; Show-PfUx", [env, registry_stub(paused), REG_WRITE_STUBS], REG_NAMES)
    assert undone.returncode == 0, undone.stdout + undone.stderr
    assert _ux(undone.stdout) == {"PauseUpdatesExpiryTime": "2020-01-01T00:00:00Z"}


def _reset_run(tmp_path, script, stopped=True):
    from report_rig import ps_quote, run_ps

    log = tmp_path / "calls.log"
    stubs = [
        f"$env:WINDIR = {ps_quote(tmp_path / 'Windows')}; $env:ProgramData = {ps_quote(tmp_path / 'PD')}",
        "function Get-BitsTransfer { [CmdletBinding()] param([switch] $AllUsers) [pscustomobject]@{ JobId = 1 } }",
        f"function Remove-BitsTransfer {{ [CmdletBinding()] param([Parameter(ValueFromPipeline)] $BitsJob) process {{ Add-Content {ps_quote(log)} 'bits removed' }} }}",
        f"function Stop-Service {{ [CmdletBinding()] param([string] $Name, [switch] $Force, [switch] $NoWait) Add-Content {ps_quote(log)} ('stop ' + $Name + $(if ($NoWait) {{ '' }} else {{ ' (waits)' }})) }}",
        f"function Start-Service {{ [CmdletBinding()] param([string] $Name) Add-Content {ps_quote(log)} ('start ' + $Name) }}",
        "function Get-Service { [CmdletBinding()] param([string] $Name) [pscustomobject]@{ Status = '" + ("Stopped" if stopped else "Running") + "' } }",
        "function Start-Sleep { [CmdletBinding()] param([int] $Seconds) }",
    ]
    names = ("Get-BitsTransfer", "Remove-BitsTransfer", "Stop-Service", "Start-Service", "Get-Service", "Start-Sleep")
    result = run_ps(script, stubs, names)
    calls = log.read_text(encoding="utf-8-sig").splitlines() if log.exists() else []
    if log.exists():
        log.unlink()
    return result, calls


def _make_wu_folders(tmp_path):
    sd = tmp_path / "Windows" / "SoftwareDistribution"
    cr = tmp_path / "Windows" / "System32" / "catroot2"
    for folder in (sd, cr):
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text(folder.name, encoding="utf-8")
    return sd, cr


def test_wu_full_reset_renames_both_folders_in_order_and_undo_puts_them_back(tmp_path):
    action = _m05_action("wu_full_reset")
    sd, cr = _make_wu_folders(tmp_path)
    result, calls = _reset_run(tmp_path, action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[:4] == ["bits removed", "stop wuauserv", "stop bits", "stop cryptsvc"]
    assert calls[4:] == ["start cryptsvc", "start bits", "start wuauserv"]
    assert not sd.exists() and not cr.exists()
    moved = list(sd.parent.glob("SoftwareDistribution.pf_*")) + list(cr.parent.glob("catroot2.pf_*"))
    assert [p.joinpath("keep.txt").read_text(encoding="utf-8") for p in moved] == ["SoftwareDistribution", "catroot2"]
    sd.mkdir()  # Windows recreated it after the reset
    undone, _ = _reset_run(tmp_path, action.undo_command)
    assert undone.returncode == 0, undone.stdout + undone.stderr
    assert (sd / "keep.txt").exists() and (cr / "keep.txt").exists()
    assert len(list(sd.parent.glob("SoftwareDistribution.pf_undone_*"))) == 1


def test_wu_full_reset_renames_nothing_when_the_services_do_not_stop(tmp_path):
    sd, cr = _make_wu_folders(tmp_path)
    result, calls = _reset_run(tmp_path, _m05_action("wu_full_reset").command, stopped=False)
    assert result.returncode == 1 and "nothing was renamed" in result.stdout
    assert sd.exists() and cr.exists() and "start wuauserv" in calls


def test_wu_full_reset_never_waits_without_limit_for_a_stop_and_has_a_hard_cap():
    # Review 2 M2-7: Stop-Service without -NoWait loops for as long as a
    # service hangs in StopPending; the stub logs "(waits)" for that call.
    action = _m05_action("wu_full_reset")
    assert action.hard_cap_sec == 1800
    for script in (action.command, action.undo_command):
        assert "Stop-Service -Name $s -Force -NoWait" in script


def _pause_with(tmp_path, values, backup=None):
    from report_rig import ps_quote, registry_stub, run_ps

    bk = tmp_path / "PortableFix" / "wu_pause_updates_7d_backup.json"
    if backup is not None:
        bk.parent.mkdir(parents=True, exist_ok=True)
        bk.write_text(json.dumps(backup), encoding="utf-8")
    env = f"$env:ProgramData = {ps_quote(tmp_path)}"
    result = run_ps(_m05_action("wu_pause_updates_7d").command + "; Show-PfUx",
                    [env, registry_stub({PAUSE_UX: values}), REG_WRITE_STUBS], REG_NAMES)
    assert result.returncode == 0, result.stdout + result.stderr
    return result, (json.loads(bk.read_text(encoding="utf-8-sig")) if bk.exists() else None)


def test_wu_pause_never_shortens_a_longer_pause(tmp_path):
    # Review 2 M2-18.
    from datetime import datetime, timedelta, timezone

    far = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    result, backup = _pause_with(tmp_path, {"PauseUpdatesExpiryTime": far})
    assert "nothing was changed" in result.stdout
    assert "Windows updates paused until" not in result.stdout  # exits before any registry write
    # a run that changes nothing records an undo step too: it must put back this pause, not an old visit's values
    assert backup["PauseUpdatesExpiryTime"] == far


def test_wu_pause_run_again_while_paused_keeps_the_original_backup(tmp_path):
    # Review 2 M2-6: the second run must not save its own pause as "prior".
    from datetime import datetime, timedelta, timezone

    soon = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    original = {n: None for n in PAUSE_NAMES}
    result, backup = _pause_with(tmp_path, {"PauseUpdatesExpiryTime": soon}, backup=original)
    assert "kept for undo" in result.stdout
    wrote = backup.pop("Wrote")
    assert backup == original
    assert _ux(result.stdout)["PauseUpdatesExpiryTime"] == wrote != soon  # extended to 7 days


def test_wu_pause_run_on_a_later_day_keeps_the_original_while_the_pause_is_still_ours(tmp_path):
    # A backup older than the visit was replaced by PortableFix's own pause values.
    bk = tmp_path / "PortableFix" / "wu_pause_updates_7d_backup.json"
    first, backup = _pause_with(tmp_path, {"PauseUpdatesExpiryTime": "2020-01-01T00:00:00Z"})
    ours = _ux(first.stdout)
    assert backup["Wrote"] == ours["PauseUpdatesExpiryTime"]
    stamp = bk.stat().st_mtime - 13 * 3600
    os.utime(bk, (stamp, stamp))
    result, backup = _pause_with(tmp_path, ours)
    assert "kept for undo" in result.stdout
    assert backup["PauseUpdatesExpiryTime"] == "2020-01-01T00:00:00Z" and backup["PauseUpdatesStartTime"] is None
    # ... but not when somebody set another pause meanwhile: that one is the state to go back to
    os.utime(bk, (stamp, stamp))
    theirs = dict(ours, PauseUpdatesExpiryTime="2099-01-01T00:00:00Z")
    result, backup = _pause_with(tmp_path, theirs)
    assert "kept for undo" not in result.stdout
    assert backup["PauseUpdatesExpiryTime"] == "2099-01-01T00:00:00Z" and backup["Wrote"] == ""


# --- WP1: failure code triage, safeguard holds, policy leftovers -----------
#
# The commands run against a fake registry (a hashtable behind
# Get-ItemProperty / Get-ChildItem / Test-Path / Remove-Item) and stubbed
# event log, dsregcmd, CIM and reg.exe; the guard exits 97 unless every name
# resolves to the stub, so nothing on the host is read or changed.

WP1_POLICY = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate"
WP1_APPCOMPAT = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\AppCompatFlags"
WP1_REG_NAMES = ["Get-ItemProperty", "Get-ChildItem", "Test-Path", "Remove-Item"]
WP1_MANAGED_NAMES = ["dsregcmd.exe", "Get-CimInstance", "reg.exe"]


def _wp1_action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _wp1_registry_stubs(registry: dict) -> list:
    """registry: {"HKLM:\\...\\Key": {value: data}}; lookups ignore case."""
    data = _ps_quote(json.dumps(registry))
    return [
        "$global:PFREG = @{}; foreach ($k in @((ConvertFrom-Json " + data + ").PSObject.Properties)) { "
        "$h = [ordered]@{}; foreach ($v in @($k.Value.PSObject.Properties)) { $h[$v.Name] = $v.Value }; $global:PFREG[$k.Name] = $h }",
        "function Get-ItemProperty { [CmdletBinding()] param([string]$LiteralPath, [string]$Name) "
        "$h = $global:PFREG[$LiteralPath]; if ($null -eq $h) { return }; if ($Name -and -not $h.Contains($Name)) { return }; [pscustomobject]$h }",
        "function Get-ChildItem { [CmdletBinding()] param([string]$LiteralPath) $pre = $LiteralPath + '\\'; "
        "foreach ($k in @($global:PFREG.Keys)) { if ($k.StartsWith($pre, [StringComparison]::OrdinalIgnoreCase) -and -not $k.Substring($pre.Length).Contains('\\')) "
        "{ [pscustomobject]@{ PSChildName = $k.Substring($pre.Length); PSPath = $k } } } }",
        "function Test-Path { [CmdletBinding()] param([string]$LiteralPath) if ($LiteralPath -like 'HKLM:*') { return $global:PFREG.ContainsKey($LiteralPath) }; "
        "Microsoft.PowerShell.Management\\Test-Path -LiteralPath $LiteralPath }",
        "function Remove-Item { [CmdletBinding()] param([string]$LiteralPath, [switch]$Recurse, [switch]$Force) if ($LiteralPath -like 'HKLM:*') { "
        "foreach ($k in @($global:PFREG.Keys)) { if (($k -eq $LiteralPath) -or $k.StartsWith($LiteralPath + '\\', [StringComparison]::OrdinalIgnoreCase)) { $global:PFREG.Remove($k) } }; return }; "
        "Microsoft.PowerShell.Management\\Remove-Item -LiteralPath $LiteralPath -Force }",
    ]


def _wp1_managed_stubs(log: Path, entra=False, domain=False) -> list:
    lg = _ps_quote(str(log))
    return [
        "function dsregcmd.exe { '+------+'; ' Stav zariadenia'; ('             AzureAdJoined : ' + " + ("'YES'" if entra else "'NO'") + "); "
        "'          EnterpriseJoined : NO'; '              DomainJoined : NO' }",
        "function Get-CimInstance { [CmdletBinding()] param($ClassName) [pscustomobject]@{ PartOfDomain = " + ("$true" if domain else "$false") + " } }",
        "function reg.exe { Add-Content -LiteralPath " + lg + " -Value ('reg ' + ($args -join ' ')); "
        "if ($args[0] -eq 'export') { Set-Content -LiteralPath $args[2] -Encoding Unicode -Value 'Windows Registry Editor Version 5.00', '', "
        "'[HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate]', '\"WUServer\"=\"[http://wsus]\"', '', "
        "'[HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate\\AU]', '\"NoAutoUpdate\"=dword:00000001', '' }; $global:LASTEXITCODE = 0 }",
    ]


def _wp1_run(stubs: list, names: list, script: str, extra_env=None):
    guard = (
        "foreach ($n in " + ", ".join(_ps_quote(n) for n in names) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    env_lines = [f"$env:{k} = {_ps_quote(v)}" for k, v in (extra_env or {}).items()]
    full = "; ".join(["[Console]::OutputEncoding=[Text.Encoding]::UTF8"] + env_lines + stubs + [guard, helpers_for(script) + script])
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full],
        env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system lookup was not stubbed - refusing to run the real one"
    return result


def _wp1_verdict(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


# wu_failure_code_triage --------------------------------------------------------

TRIAGE_MAP = {
    "0x80073712": "dism_restorehealth",
    "0x800F081F": "dism_restorehealth_from_source",
    "0x800f0831": "inplace_repair_readiness",
    "0x800f0922": "boot_esp_free_space_report",
    "0x80070643": "boot_winre_status",
    "0x80240022": "wu_full_reset",
    "0x80070005": "wu_policy_leftovers_report",
    "0x80004005": "windows-update-error-reference",
}


def _run_triage(events: list, operational_only=False):
    """events: (code, days_ago, via_xml). The System log answers unless
    operational_only; the event text is localized on purpose."""
    made = []
    for code, days, via_xml in events:
        if via_xml:
            made.append(f"(New-PfEv '' {days} '{code}')")
        else:
            made.append(f"(New-PfEv '{code}' {days} '')")
    stubs = [
        "function New-PfEv($code, $days, $xmlCode) { $o = [pscustomobject]@{ TimeCreated = (Get-Date).AddDays(-$days); "
        "Message = 'Zlyhanie inštalácie: Systém Windows nemohol nainštalovať aktualizáciu.'; "
        "Properties = @([pscustomobject]@{ Value = 'Aktualizácia KB5099999' }, [pscustomobject]@{ Value = $code }); X = $xmlCode }; "
        "$o | Add-Member ScriptMethod ToXml { if (-not $this.X) { throw 'bez XML' }; "
        "'<Event><EventData><Data Name=\"updateTitle\">KB</Data><Data Name=\"errorCode\">' + $this.X + '</Data></EventData></Event>' }; $o }",
        "function Get-WinEvent { [CmdletBinding()] param($FilterHashtable) "
        f"$want = $(if (${'true' if operational_only else 'false'}) {{ 'Microsoft-Windows-WindowsUpdateClient/Operational' }} else {{ 'System' }}); "
        "if ($FilterHashtable.LogName -ne $want -or $FilterHashtable.Id -ne 20) { throw 'Nenašli sa žiadne udalosti.' }; "
        + (", ".join(made) if made else "throw 'Nenašli sa žiadne udalosti.'") + " }",
    ]
    return _wp1_run(stubs, ["Get-WinEvent"], _wp1_action("wu_failure_code_triage").command)


def test_triage_maps_every_code_to_its_next_action():
    events = [(code, i + 1, False) for i, code in enumerate(TRIAGE_MAP)]
    result = _run_triage(events)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = {line.split(":", 1)[0]: line for line in result.stdout.splitlines() if line.startswith("0x")}
    for code, target in TRIAGE_MAP.items():
        assert target in lines[code.lower()], (code, lines.get(code.lower()))
    assert _wp1_verdict(result.stdout).startswith("VERDICT: FAILURES FOUND - 8 failed install(s) with 8 error code(s)")


def test_triage_groups_by_code_reads_xml_event_data_and_falls_back_to_operational_log():
    events = [("0x80073712", 2, True), ("0x80073712", 5, False), ("0x800f0922", 9, True)]
    result = _run_triage(events, operational_only=True)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout.splitlines()
    first = next(line for line in out if line.startswith("0x"))
    assert first.startswith("0x80073712: 2 failed install(s), last on ")
    assert any(line.startswith("0x800f0922: 1 failed install(s)") for line in out)


def test_triage_without_failures_is_ok():
    result = _run_triage([])
    assert result.returncode == 0
    assert _wp1_verdict(result.stdout).startswith("VERDICT: OK")


def test_triage_names_only_existing_actions_and_never_parses_the_message():
    from portablefix.module_engine import load_all_modules

    modules, errors = load_all_modules(CATALOG_PATH.parent.parent)
    assert errors == []
    known = {a.id for m in modules for a in m.actions}
    command = _wp1_action("wu_failure_code_triage").command
    named = set(re.findall(r"\b(?:wu|dism|boot|inplace)_[a-z0-9_]+\b", command))
    assert named and named <= known, named - known
    assert ".Message" not in command


# wu_safeguard_hold_report ------------------------------------------------------

def _run_hold(registry: dict):
    return _wp1_run(_wp1_registry_stubs(registry), WP1_REG_NAMES, _wp1_action("wu_safeguard_hold_report").command)


def test_hold_with_a_safeguard_id_is_reported_with_the_release_health_lookup():
    result = _run_hold({
        WP1_APPCOMPAT + "\\Appraiser\\GWX": {"GStatus": 0},
        WP1_APPCOMPAT + "\\TargetVersionUpgradeExperienceIndicators\\GE25H2": {"GStatus": 0, "GatedBlockId": "59739237", "GatedBlockReason": "Other"},
        WP1_APPCOMPAT + "\\TargetVersionUpgradeExperienceIndicators\\NI23H2": {"GStatus": 2, "GatedBlockId": "None"},
    })
    assert result.returncode == 0, result.stdout + result.stderr
    verdict = _wp1_verdict(result.stdout)
    assert verdict.startswith("VERDICT: HOLD") and "GE25H2: safeguard ID 59739237" in verdict
    assert "NI23H2" not in verdict and "release-health" in verdict and "outdated" in verdict
    assert "Opt" not in result.stdout and "DisableWUfBSafeguards" not in result.stdout


def test_hold_gwx_only_without_an_id():
    result = _run_hold({WP1_APPCOMPAT + "\\Appraiser\\GWX": {"GStatus": 0}})
    assert "safeguard ID not recorded" in _wp1_verdict(result.stdout)


def test_hold_target_version_policy_is_pinned():
    result = _run_hold({
        WP1_APPCOMPAT + "\\Appraiser\\GWX": {"GStatus": 2},
        WP1_POLICY: {"TargetReleaseVersion": 1, "TargetReleaseVersionInfo": "24H2", "ProductVersion": "Windows 11"},
    })
    assert _wp1_verdict(result.stdout).startswith("VERDICT: PINNED BY POLICY - the Windows Update policy keeps this PC on Windows 11 24H2")


def test_hold_nothing_recorded_is_no_block():
    result = _run_hold({WP1_APPCOMPAT + "\\Appraiser\\GWX": {"GStatus": 2}})
    assert _wp1_verdict(result.stdout).startswith("VERDICT: NO BLOCK FOUND")


# wu_policy_leftovers_report / wu_policy_leftovers_clear ------------------------

LEFTOVERS = {
    WP1_POLICY: {"WUServer": "http://wsus.old.local:8530", "DisableWindowsUpdateAccess": 1},
    WP1_POLICY + "\\AU": {"NoAutoUpdate": 1, "UseWUServer": 1},
}
MDM_ENROLLED = {"HKLM:\\SOFTWARE\\Microsoft\\Enrollments\\{6c4b2e4a-0000-4000-8000-000000000001}": {"ProviderID": "MS DM Server"}}


def _run_policy(action_field: str, action_id: str, tmp_path, registry: dict, entra=False, domain=False):
    log = tmp_path / "reg_calls.log"
    if not log.exists():
        log.write_text("", encoding="utf-8")
    stubs = _wp1_registry_stubs(registry) + _wp1_managed_stubs(log, entra=entra, domain=domain)
    script = getattr(_wp1_action(action_id), action_field)
    result = _wp1_run(stubs, WP1_REG_NAMES + WP1_MANAGED_NAMES, script, extra_env={"ProgramData": str(tmp_path / "pd")})
    return result, log.read_text(encoding="utf-8-sig").splitlines()


def test_policy_report_leftovers_on_a_home_pc(tmp_path):
    result, _ = _run_policy("command", "wu_policy_leftovers_report", tmp_path, LEFTOVERS)
    assert result.returncode == 0, result.stdout + result.stderr
    for line in ("WUServer = http://wsus.old.local:8530", "NoAutoUpdate = 1", "UseWUServer = 1"):
        assert line in result.stdout
    assert _wp1_verdict(result.stdout).startswith("VERDICT: LEFTOVER POLICY ON A HOME PC - 4 Windows Update policy value(s)")


@pytest.mark.parametrize("entra, domain, extra", [(True, False, {}), (False, True, {}), (False, False, MDM_ENROLLED)])
def test_policy_report_managed_pc_is_left_alone(tmp_path, entra, domain, extra):
    result, _ = _run_policy("command", "wu_policy_leftovers_report", tmp_path, {**LEFTOVERS, **extra}, entra=entra, domain=domain)
    assert _wp1_verdict(result.stdout).startswith("VERDICT: MANAGED")


def test_policy_built_in_enrollments_are_not_management(tmp_path):
    built_in = {
        f"HKLM:\\SOFTWARE\\Microsoft\\Enrollments\\{{6c4b2e4a-0000-4000-8000-00000000000{n}}}": {"ProviderID": name}
        for n, name in enumerate(("Local Authority", "Cloud Authority", "Deploy Authority"), start=2)
    }
    result, _ = _run_policy("command", "wu_policy_leftovers_report", tmp_path, {**LEFTOVERS, **built_in})
    assert _wp1_verdict(result.stdout).startswith("VERDICT: LEFTOVER POLICY ON A HOME PC")
    result, _ = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, {**LEFTOVERS, **built_in})
    assert result.returncode == 0 and "Removed the Windows Update policy key" in result.stdout


def test_policy_report_without_values_is_no_policy(tmp_path):
    result, _ = _run_policy("command", "wu_policy_leftovers_report", tmp_path, {})
    assert _wp1_verdict(result.stdout).startswith("VERDICT: NO POLICY")


@pytest.mark.parametrize("entra, domain, extra", [(True, False, {}), (False, True, {}), (False, False, MDM_ENROLLED)])
def test_policy_clear_refuses_on_a_managed_pc(tmp_path, entra, domain, extra):
    for field in ("preview_command", "command"):
        result, calls = _run_policy(field, "wu_policy_leftovers_clear", tmp_path, {**LEFTOVERS, **extra}, entra=entra, domain=domain)
        assert calls == []
    assert result.returncode == 1 and "refusing" in result.stdout and "Nothing was changed" in result.stdout
    assert not (tmp_path / "pd").exists()


def test_policy_clear_backs_up_removes_and_undo_imports_the_backup(tmp_path):
    result, calls = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, LEFTOVERS)
    assert result.returncode == 0, result.stdout + result.stderr
    backups = list((tmp_path / "pd" / "PortableFix" / "wu_policy_backup").glob("WindowsUpdate_*.reg"))
    assert len(backups) == 1
    assert calls == [f"reg export HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows\\WindowsUpdate {backups[0]} /y"]
    assert "Removed the Windows Update policy key" in result.stdout

    result, calls = _run_policy("undo_command", "wu_policy_leftovers_clear", tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[-1] == f"reg import {backups[0]}"
    assert not (backups[0].parent / "last_backup.json").exists()


@pytest.mark.parametrize("header, extra", [
    ("Windows Registry Editor Version 5.00", "[HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run]"),
    ("Windows Registry Editor Version 5.00", "  [HKEY_CURRENT_USER\\Software\\Test]"),
    ("Windows Registry Editor Version 5.00", f"[{WP1_POLICY.replace('HKLM:', 'HKEY_LOCAL_MACHINE')}Other]"),
    ("Windows Registry Editor Version 5.00", f"[-{WP1_POLICY.replace('HKLM:', 'HKEY_LOCAL_MACHINE')}]"),
    ("REGEDIT4", ""),
])
def test_policy_undo_refuses_a_backup_with_other_keys(tmp_path, header, extra):
    _run_policy("command", "wu_policy_leftovers_clear", tmp_path, LEFTOVERS)
    folder = tmp_path / "pd" / "PortableFix" / "wu_policy_backup"
    backup = next(folder.glob("WindowsUpdate_*.reg"))
    text = backup.read_text(encoding="utf-16").replace("Windows Registry Editor Version 5.00", header)
    backup.write_text(text + extra + "\n", encoding="utf-16")
    result, calls = _run_policy("undo_command", "wu_policy_leftovers_clear", tmp_path, {})
    assert result.returncode != 0 and "not imported, nothing changed" in result.stdout, result.stdout + result.stderr
    assert not [c for c in calls if c.startswith("reg import")]
    assert (folder / "last_backup.json").exists()


def test_policy_clear_without_a_policy_key_changes_nothing(tmp_path):
    result, calls = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, {})
    assert result.returncode == 0 and "nothing to remove" in result.stdout and calls == []


@pytest.mark.parametrize("age_hours, imported", [(1, True), (13, False)])
def test_policy_undo_never_imports_the_backup_of_an_earlier_visit(tmp_path, age_hours, imported):
    _run_policy("command", "wu_policy_leftovers_clear", tmp_path, LEFTOVERS)
    folder = tmp_path / "pd" / "PortableFix" / "wu_policy_backup"
    record = folder / "last_backup.json"
    stamp = record.stat().st_mtime - age_hours * 3600
    os.utime(record, (stamp, stamp))
    result, _ = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, {})  # no key: exit 0, so undo is recorded
    assert result.returncode == 0 and "nothing to remove" in result.stdout, result.stdout + result.stderr
    result, calls = _run_policy("undo_command", "wu_policy_leftovers_clear", tmp_path, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(c.startswith("reg import") for c in calls) == imported
    assert len(list(folder.glob("WindowsUpdate_*.reg"))) == 1  # the export itself is kept


def test_policy_clear_is_out_of_select_all():
    assert _wp1_action("wu_policy_leftovers_clear").exclude_from_select_all


def test_wu_full_reset_run_again_still_undoes_to_the_original_folders(tmp_path):
    # Review 3 M2/M3: run 2 renames the folders Windows recreated after run 1.
    action = _m05_action("wu_full_reset")
    sd, cr = _make_wu_folders(tmp_path)
    first, _ = _reset_run(tmp_path, action.command)
    assert first.returncode == 0, first.stdout + first.stderr
    sd.mkdir()
    cr.mkdir()
    later = "function Get-Date { param($Format) '20990101_000000' }; "  # another second than run 1
    second, _ = _reset_run(tmp_path, later + action.command)
    assert second.returncode == 0, second.stdout + second.stderr
    undone, _ = _reset_run(tmp_path, action.undo_command)
    assert undone.returncode == 0, undone.stdout + undone.stderr
    assert (sd / "keep.txt").exists() and (cr / "keep.txt").exists()
    assert not (tmp_path / "PD" / "PortableFix" / "wu_full_reset_backup.json").exists()


def test_policy_clear_run_again_keeps_the_first_backup_for_undo(tmp_path):
    result, _ = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, LEFTOVERS)
    assert result.returncode == 0, result.stdout + result.stderr
    folder = tmp_path / "pd" / "PortableFix" / "wu_policy_backup"
    first = next(folder.glob("WindowsUpdate_*.reg"))
    renamed = first.rename(folder / "WindowsUpdate_20200101_000000.reg")  # not the same second as run 2
    (folder / "last_backup.json").write_text(json.dumps({"Backup": renamed.name}), encoding="utf-8")
    result, _ = _run_policy("command", "wu_policy_leftovers_clear", tmp_path, LEFTOVERS)
    assert result.returncode == 0 and "kept for undo" in result.stdout, result.stdout + result.stderr
    result, calls = _run_policy("undo_command", "wu_policy_leftovers_clear", tmp_path, {})
    assert calls[-1] == f"reg import {renamed}", result.stdout + result.stderr

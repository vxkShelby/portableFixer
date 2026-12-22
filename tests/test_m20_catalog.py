import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m20_software_updates" / "actions.yaml"


def test_m20_catalog_loads_5_actions_in_winget_category():
    # winget_list_outdated/winget_update_all were retired in favor of the
    # dynamic per-package update panel (portablefix/winget_updates.py) -
    # this catalog now only covers the actions that stayed static one-liners.
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m20_software_updates"
    assert module.category == ModuleCategory.WINGET
    assert len(module.actions) == 5


def test_m20_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "winget_list_installed", "winget_export_installed", "winget_source_list",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {"winget_source_reset", "winget_app_installer_repair"}
    assert RiskLevel.DESTRUCTIVE not in by_risk
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m20_catalog_no_action_has_undo():
    # winget upgrade/source reset have no generic downgrade/restore path -
    # none of these are undoable.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.undo_command is None, action.id


def test_m20_catalog_every_action_guards_missing_winget():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        if action.id == "winget_app_installer_repair":
            continue  # it is the repair for a missing winget
        assert "Get-Command winget" in action.command, action.id


def test_m20_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "winget_list_installed", "winget_export_installed",
        "winget_source_list", "winget_source_reset", "winget_app_installer_repair",
    }


# --- winget_app_installer_repair (review group H) ---------------------------------

ME = "S-1-5-21-1-2-3-1001"


def _run_repair(tmp_path, *, user_sid=ME, installed=True, winget_exit=0):
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    pkg = tmp_path / "Microsoft.DesktopAppInstaller_1.26"
    pkg.mkdir()
    (pkg / "AppxManifest.xml").write_text("<Package/>", encoding="utf-8")
    log = tmp_path / "calls.log"
    rows = f"[pscustomobject]@{{ Version = '1.26.0.0'; InstallLocation = '{pkg}' }}" if installed else ""
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "winget_app_installer_repair").command
    identity = "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"
    assert identity in command
    command = command.replace(identity, f"'{ME}'")
    stubs = (
        f"$__pfUserSid = '{user_sid}'; "
        f"function Get-AppxPackage {{ [CmdletBinding()] param([string]$Name, [switch]$AllUsers) Add-Content -Path '{log}' -Value ('get ' + $AllUsers); {rows} }}; "
        f"function Add-AppxPackage {{ [CmdletBinding()] param([switch]$DisableDevelopmentMode, [string]$Register) Add-Content -Path '{log}' -Value ('register ' + $Register) }}; "
        f"function winget.exe {{ Add-Content -Path '{log}' -Value 'winget'; 'v1.9.25200'; $global:LASTEXITCODE = {winget_exit} }}; "
        "function Start-Sleep { }; "
        "foreach ($n in 'Get-AppxPackage', 'Add-AppxPackage', 'winget.exe', 'Start-Sleep') { "
        "if ((Get-Command $n).CommandType -ne 'Function') { exit 97 } }; "
    )
    result = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", stubs + command],
                            capture_output=True, text=True, timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode != 97
    calls = log.read_text(encoding="utf-8-sig").splitlines() if log.exists() else []
    return result, calls, pkg


def test_app_installer_repair_registers_and_checks_the_winget_exit_code(tmp_path):
    result, calls, pkg = _run_repair(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"register {pkg}\\AppxManifest.xml" in calls and "winget" in calls
    assert "VERDICT: OK - winget works (version v1.9.25200)" in result.stdout
    (tmp_path / "b").mkdir()
    failed, _, _ = _run_repair(tmp_path / "b", winget_exit=-1978335231)
    assert failed.returncode == 1 and "VERDICT: FAILED" in failed.stdout


def test_app_installer_repair_refuses_for_another_account_and_when_not_installed(tmp_path):
    other, calls, _ = _run_repair(tmp_path, user_sid="S-1-5-21-1-2-3-1002")
    assert other.returncode == 1 and "REFUSED" in other.stdout and calls == []
    (tmp_path / "b").mkdir()
    missing, calls, _ = _run_repair(tmp_path / "b", installed=False)
    assert missing.returncode == 1 and "aka.ms/getwinget" in missing.stdout
    assert not any(c.startswith("register") for c in calls)


def test_m20_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m20_catalog_export_installed_locks_down_its_output_folder():
    # winget_export_installed writes a package manifest under the shared
    # ProgramData folder - the central prelude (backup_acl.HARDEN_PS) locks
    # it to SYSTEM/Administrators; no per-action icacls re-grants the user.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "winget_export_installed")
    command = action.command
    assert "icacls" not in command and "$env:USERNAME" not in command
    assert build_execution_plan(command, dry_run=False).argv[-1].startswith(HARDEN_PS)


def test_m20_catalog_source_reset_exit_code_reflects_actual_result():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "winget_source_reset")
    assert "$LASTEXITCODE" in action.command
    assert "exit 1" in action.command

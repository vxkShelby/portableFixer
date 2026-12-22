"""Review M6: fixed-name undo backups. A second run in the same visit
(backup younger than 12 h) keeps the backup when the setting already has
the value the action sets, so undo restores the state from before the first
run; an older backup is replaced; a successful undo deletes the backup.
Behaviour runs live in test_m14/m15/m19_catalog.py; this pins every action
that follows the convention."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.module_engine import load_module

MODULES = Path(__file__).resolve().parent.parent / "Modules"
FRESH = "((Get-Item -LiteralPath $bk -EA SilentlyContinue).LastWriteTime -gt (Get-Date).AddHours(-12))"
CONSUME = "Remove-Item -LiteralPath $bk -Force -EA SilentlyContinue"

# module, action, text that writes the backup, text in undo that restores
ACTIONS = [
    ("m08_security", "hard_firewall_enable_all", "Export-Csv -Path $bk", "Set-NetFirewallProfile -Name"),
    ("m08_security", "hard_smartscreen_default", "Set-Content -Path $bk", "Set-ItemProperty -Path $k"),
    ("m13_debloat", "debloat_disable_diagtrack", "Set-Content -Path $bk", "Set-Service -Name $n"),
    ("m13_debloat", "debloat_disable_ceip_tasks", "Set-Content -Path $bk", "Enable-ScheduledTask"),
    ("m14_printing", "print_remove_offline_printers", "Set-Content -Path $bk", "Add-Printer"),
    ("m15_boot_platform", "boot_enable_f8_legacy_recovery", "Set-Content -Path $bk", "bootmenupolicy $b.BootMenuPolicy"),
    ("m15_boot_platform", "boot_clear_safe_mode_flag", "Set-Content -Path $bk", "safeboot $b.SafeBoot"),
    ("m15_boot_platform", "boot_winre_enable", "Set-Content -Path $bk", "reagentc.exe /disable"),
    ("m18_user_backup", "system_protection_enable", "Set-Content -Path $bk", "Disable-ComputerRestore"),
    ("m19_win_features", "feature_enable_dotnet35", "Set-Content -Path $bk", "Disable-WindowsOptionalFeature"),
    ("m19_win_features", "feature_enable_sandbox", "Set-Content -Path $bk", "Disable-WindowsOptionalFeature"),
    ("m19_win_features", "feature_disable_powershell_v2", "Set-Content -Path $bk", "Enable-WindowsOptionalFeature"),
]


def _action(module, action_id):
    return next(a for a in load_module(MODULES / module / "actions.yaml").actions if a.id == action_id)


@pytest.mark.parametrize("module, action_id, write, restore", ACTIONS)
def test_backup_is_reused_only_within_the_visit_and_consumed_by_undo(module, action_id, write, restore):
    action = _action(module, action_id)
    command, undo = action.command, action.undo_command
    # never "write once, keep forever" again
    assert "if (-not (Test-Path $bk))" not in command
    assert FRESH in command and command.index(FRESH) < command.index(write)
    if action_id != "print_remove_offline_printers":  # merges instead (as print_reset_print_system)
        assert "the backup saved earlier in this visit is kept for undo" in command
    # deleted only after the restore ran (a failed restore exits 1 first)
    assert CONSUME in undo and undo.rindex(CONSUME) > undo.index(restore)


def test_no_catalog_undo_exits_0_early():
    # undo.ps1 concatenates the recorded undo steps into one script, so an
    # `exit 0` in one step ("nothing to restore") skipped every step after it.
    # A step that has nothing to do returns from its own `& { }` block instead.
    for actions_yaml in sorted(MODULES.glob("*/actions.yaml")):
        for action in load_module(actions_yaml).actions:
            undo = action.undo_command or ""
            assert not re.search(r"\bexit\s+0\b", undo, re.IGNORECASE), action.id


@pytest.mark.parametrize("module, action_id", [
    ("m14_printing", "print_remove_offline_printers"),
    ("m15_boot_platform", "boot_enable_f8_legacy_recovery"),
])
def test_undo_without_a_backup_does_not_skip_the_later_undo_steps(module, action_id, tmp_path):
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell not available")
    undo = _action(module, action_id).undo_command
    # As in undo.ps1: steps one after another in one script. ProgramData is
    # redirected to an empty folder, so there is no backup to restore.
    script = tmp_path / "undo.ps1"
    script.write_text(
        "\n".join([f"$env:ProgramData = '{tmp_path}'", undo, "Write-Output 'LATER STEP RAN'"]) + "\n",
        encoding="utf-8-sig",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "No backup found - nothing to restore." in result.stdout, result.stdout + result.stderr
    assert "LATER STEP RAN" in result.stdout, result.stdout + result.stderr
    assert result.returncode == 0


def test_no_per_item_undo_exits():
    # items.undo_step wraps each item in `& { try { ... } catch { FAILED ... } }`:
    # a throw is reported for that item, but `exit` would end all of undo.ps1.
    for actions_yaml in sorted(MODULES.glob("*/actions.yaml")):
        for action in load_module(actions_yaml).actions:
            if action.items_command:
                assert not re.search(r"(^|[;{}])\s*exit\b", action.undo_command or "", re.IGNORECASE), action.id


def test_failed_item_undo_does_not_skip_the_later_undo_steps(tmp_path):
    from portablefix import items as items_mod

    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell not available")
    undo = _action("m18_user_backup", "backup_restore_from_other_pc").undo_command
    missing = str(tmp_path / "PortableFix" / "RestoreFromOtherPC" / "gone.csv")
    script = tmp_path / "undo.ps1"
    script.write_text("\n".join([
        f"$env:ProgramData = '{tmp_path}'",
        # no target profile -> refused
        items_mod.undo_step("backup_restore_from_other_pc", undo, "A", {"List": missing}),
        # profile known, but the list of restored files is gone
        items_mod.undo_step(
            "backup_restore_from_other_pc", undo, "B", {"List": missing},
            user_prelude=f"$__pfUserProfile = '{tmp_path}'; $__pfUserHive = 'HKCU:'; ",
        ),
        "Write-Output 'LATER STEP RAN'",
    ]) + "\n", encoding="utf-8-sig")
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = result.stdout + result.stderr
    assert "FAILED to restore A (" in result.stdout and "profile folder could not be determined" in result.stdout, out
    assert "FAILED to restore B (" in result.stdout and "is missing - nothing was removed." in result.stdout, out
    assert "LATER STEP RAN" in result.stdout, out
    assert result.returncode == 0, out

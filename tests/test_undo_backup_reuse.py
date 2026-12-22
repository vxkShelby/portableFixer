"""Review M6: fixed-name undo backups. A second run in the same visit
(backup younger than 12 h) keeps the backup when the setting already has
the value the action sets, so undo restores the state from before the first
run; an older backup is replaced; a successful undo deletes the backup.
Behaviour runs live in test_m14/m15/m19_catalog.py; this pins every action
that follows the convention."""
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

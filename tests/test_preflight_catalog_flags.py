"""P-9: the catalog's needs_internet / bitlocker_sensitive flags, and the rule
that no command ever puts a BitLocker recovery password into its output."""

import re
from pathlib import Path

from portablefix.module_engine import load_all_modules

MODULES_DIR = Path(__file__).resolve().parent.parent / "Modules"

INTERNET_MARKERS = re.compile(r"winget |Start-BitsTransfer|Invoke-WebRequest|/RestoreHealth", re.IGNORECASE)
# m21 pawnio_install belongs to another work item and is flagged there.
NOT_YET_FLAGGED = {"pawnio_install"}
# Names winget in its output text, but only re-registers a local package and
# runs winget --version (review 2 M2-14).
LOCAL_ONLY = {"winget_app_installer_repair"}
# Ways a command can read the numerical recovery password itself (not just
# the protector type name or its ID): the property, the WMI method, the
# cmdlet output of `manage-bde -protectors -get`, or a selected column.
RECOVERY_PASSWORD_READS = re.compile(
    r"\.RecoveryPassword\b"
    r"|GetKeyProtectorNumericalPassword"
    r"|manage-bde(?:\.exe)?\b[^;|\"]*-protectors\b[^;|\"]*-get\b"
    r"|(?:Select-Object|Format-List|Format-Table|ExpandProperty)[^;|]*\bRecoveryPassword\b",
    re.IGNORECASE,
)


def _actions():
    modules, errors = load_all_modules(MODULES_DIR)
    assert errors == []
    return [action for module in modules for action in module.actions]


def _commands(action):
    return [c for c in (action.command, action.preview_command, action.undo_command, action.items_command,
                        action.check_command, action.cleanup_command) if c]


def test_every_action_that_downloads_or_uses_winget_needs_internet():
    missing = []
    for action in _actions():
        command = action.command
        if action.id in NOT_YET_FLAGGED | LOCAL_ONLY or not INTERNET_MARKERS.search(command):
            continue
        # /RestoreHealth with /LimitAccess repairs from a local source only.
        if {m.lower() for m in INTERNET_MARKERS.findall(command)} == {"/restorehealth"} and "/LimitAccess" in command:
            continue
        if not action.needs_internet:
            missing.append(action.id)
    assert missing == []


def test_flags_are_set_where_the_proposal_puts_them():
    by_id = {a.id: a for a in _actions()}
    for action_id in ("dism_restorehealth", "drv_install_updates", "online_speed_test", "office_online_repair",
                      "sec_defender_update", "msert_scan", "winget_source_reset", "wu_trigger_detection"):
        assert by_id[action_id].needs_internet, action_id
    for action_id in ("boot_clear_safe_mode_flag", "boot_enable_f8_legacy_recovery", "boot_winre_enable",
                      "drv_install_updates", "sec_defender_offline_scan"):
        assert by_id[action_id].bitlocker_sensitive, action_id
    assert not by_id["dism_restorehealth_from_source"].needs_internet
    assert by_id["feature_enable_dotnet35"].needs_internet  # review 2 M2-14
    assert not any(by_id[i].needs_internet for i in LOCAL_ONLY)
    # The suspend action is the remedy, not a risk.
    assert not by_id["boot_bitlocker_suspend_once"].bitlocker_sensitive


def test_no_command_reads_a_recovery_password_into_its_output():
    offenders = [a.id for a in _actions() if any(RECOVERY_PASSWORD_READS.search(c) for c in _commands(a))]
    assert offenders == []


def test_recovery_password_pattern_catches_the_known_ways_to_print_it():
    for bad in ("$v.KeyProtector | % { $_.RecoveryPassword }",
                "manage-bde -protectors -get C:",
                "Invoke-CimMethod -MethodName GetKeyProtectorNumericalPassword",
                "$v.KeyProtector | Select-Object KeyProtectorId,RecoveryPassword"):
        assert RECOVERY_PASSWORD_READS.search(bad), bad
    # The protector type name and its ID are fine (m18 backup_bitlocker_state).
    assert not RECOVERY_PASSWORD_READS.search("Where-Object { [string]$_.KeyProtectorType -eq 'RecoveryPassword' }")

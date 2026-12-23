"""Review M6: fixed-name undo backups. A second run in the same visit
(backup younger than 12 h) keeps the first saved values, so undo restores the
state from before the first run; an older backup is replaced, except in the
STATE_MODULES; a successful undo deletes the backup. Behaviour runs live in the test_mXX_catalog.py files;
this pins every action that writes such a backup."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.module_engine import load_module
from report_rig import ps_quote, registry_stub, run_ps

MODULES = Path(__file__).resolve().parent.parent / "Modules"
# These compare the current state instead of the backup's age: a backup of any
# age is kept while the PC still is as the action left it.
STATE_MODULES = {"m13_debloat", "m14_printing", "m18_user_backup", "m19_win_features"}
# `$bk = "...\\name.json"`, with or without the user's SID in the name; a name
# built from a timestamp is a new file on every run and does not match.
FIXED_NAME = re.compile(r"\$(\w+) = [^;]*?['\"\\](\w+?)(?:_\$sid|_\$\(\$wu\.Sid\))?\.(?:json|csv|txt)['\"]")
PER_USER = {"sec_restore_taskmgr_regedit", "storage_sense_enable", "office_com_addin_disable_all_thirdparty"}


def _fixed_name_backups():
    """(module, action, variable) of every fixed-name file under ProgramData
    that a command writes and its undo reads - taken from the catalog, so a
    new one cannot be forgotten here."""
    for actions_yaml in sorted(MODULES.glob("*/actions.yaml")):
        for action in load_module(actions_yaml).actions:
            for var, name in FIXED_NAME.findall(action.command or ""):
                if name in (action.undo_command or ""):
                    yield actions_yaml.parent.name, action.id, var


ACTIONS = list(_fixed_name_backups())


def _action(module, action_id):
    return next(a for a in load_module(MODULES / module / "actions.yaml").actions if a.id == action_id)


def test_the_catalog_scan_finds_the_fixed_name_backups():
    assert len(ACTIONS) >= 35
    assert PER_USER | {"hard_defender_clear_exclusions", "boot_winre_enable"} <= {a for _, a, _ in ACTIONS}


@pytest.mark.parametrize("module, action_id, var", ACTIONS)
def test_backup_is_reused_only_within_the_visit_and_consumed_by_undo(module, action_id, var):
    action = _action(module, action_id)
    command, undo = action.command, action.undo_command
    # Review 3 M3: Test-PfFresh (ps_helpers) - UTC, a timestamp in the future is not fresh.
    fresh = f"Test-Path -LiteralPath ${var}" if module in STATE_MODULES else f"Test-PfFresh ${var}"
    write = re.search(r"(?:Set-Content|Export-Csv) -(?:Literal)?Path \$" + var + r"\b", command)
    assert write and fresh in command and command.index(fresh) < write.start()
    assert "AddHours(-12)" not in command
    if action_id != "print_reset_print_system":  # its undo keeps the backup on purpose
        assert re.search(r"Remove-Item -LiteralPath \$\w+ -Force|\[IO\.File\]::Delete\(\$", undo)


@pytest.mark.parametrize("action_id", sorted(PER_USER))
def test_per_user_backups_carry_the_sid_and_undo_still_reads_the_old_name(action_id):
    module = next(m for m, a, _ in ACTIONS if a == action_id)
    action = _action(module, action_id)
    assert re.search(r"_backup_\$(sid|\(\$wu\.Sid\))\.json", action.command)
    assert re.search(r"_backup_\$(sid|\(\$wu\.Sid\))\.json", action.undo_command)
    assert re.search(r"_backup\.json", action.undo_command)


def test_fresh_means_the_last_12_hours_and_never_the_future(tmp_path):
    hours = {"now": 0, "old": -13, "dst": -11.5, "ahead": 1, "year_ahead": 24 * 365}
    for name, offset in hours.items():
        path = tmp_path / name
        path.write_text("{}", encoding="utf-8")
        stamp = path.stat().st_mtime + offset * 3600
        os.utime(path, (stamp, stamp))
    script = "; ".join(f"Write-Output ('{n}=' + (Test-PfFresh {ps_quote(tmp_path / n)}))" for n in [*hours, "missing"])
    result = run_ps(script, names=("Get-ItemProperty",), stubs=[registry_stub({})])
    assert dict(line.split("=") for line in result.stdout.split()) == {
        "now": "True", "old": "False", "dst": "True", "ahead": "False", "year_ahead": "False", "missing": "False",
    }, result.stdout + result.stderr


def test_no_catalog_undo_command_exits():
    # Review3 H1: undo.ps1 runs every step inside `& { try { ... } catch { FAILED ... } }`
    # (undo.create_undo_script, items.undo_step). A throw is reported for that
    # step and the older steps still run; `exit` - `exit 1` on a failure or
    # `exit 0` for "nothing to restore" - ended all of undo.ps1 instead, so
    # every step after it was skipped without a word. New undo commands must
    # report a failure with `throw`, and return early with `return`.
    for actions_yaml in sorted(MODULES.glob("*/actions.yaml")):
        for action in load_module(actions_yaml).actions:
            undo = action.undo_command or ""
            assert not re.search(r"(^|[;{}])\s*exit\b", undo, re.IGNORECASE), action.id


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

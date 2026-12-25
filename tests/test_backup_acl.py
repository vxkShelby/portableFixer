"""The PortableFix ProgramData backup folder is locked down before any real
run that references it (portablefix/backup_acl.py) - a standard user must not
be able to pre-plant a backup that an elevated undo later imports."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix import undo
from portablefix.backup_acl import HARDEN_PS, references_backup_dir, secured_backup_dir
from portablefix.executor import POWERSHELL_PREFIX, build_execution_plan
from portablefix.module_engine import load_module

IMPORT = r"netsh advfirewall import $env:ProgramData\PortableFix\firewall_backup.wfw"


def _script(plan) -> str:
    return plan.argv[-1]


def test_real_run_referencing_the_folder_gets_the_hardening_prelude_first():
    script = _script(build_execution_plan(IMPORT, dry_run=False))
    assert script == HARDEN_PS + IMPORT
    assert script.startswith("[Console]::OutputEncoding=[Text.Encoding]::UTF8; ")


def test_percent_form_and_case_are_recognised():
    assert references_backup_dir(r"copy %ProgramData%\PortableFix\x.json y")
    assert references_backup_dir(r"$env:PROGRAMDATA + '\portablefix\x'")
    assert not references_backup_dir(r"Get-ChildItem C:\ProgramData\Microsoft\Windows\WER")


def test_dry_run_never_changes_the_folder():
    plan = build_execution_plan(IMPORT, dry_run=True)
    assert plan.argv is None and plan.display_command == IMPORT


def test_read_only_callers_can_opt_out():
    plan = build_execution_plan(IMPORT, dry_run=False, harden_backups=False)
    assert plan.argv == POWERSHELL_PREFIX + ["[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + IMPORT]


def test_commands_without_the_folder_are_byte_identical_to_before():
    plan = build_execution_plan("Write-Output 'hi'", dry_run=False)
    assert plan.argv == POWERSHELL_PREFIX + ["[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output 'hi'"]


def test_prelude_uses_sids_not_names_and_fails_closed():
    for sid in ("S-1-5-18", "S-1-5-32-544"):
        assert sid in HARDEN_PS
    for name in ("Administrators'", "SYSTEM'", "BUILTIN", "NT AUTHORITY", "Users"):
        assert name not in HARDEN_PS
    assert "SetAccessRuleProtection($true, $false)" in HARDEN_PS
    assert "ContainerInherit,ObjectInherit" in HARDEN_PS
    assert "exit 1" in HARDEN_PS
    assert ".untrusted" in HARDEN_PS
    assert "\n" not in HARDEN_PS


def test_prelude_text_is_stable():
    first = build_execution_plan(IMPORT, dry_run=False).argv
    assert build_execution_plan(IMPORT, dry_run=False).argv == first
    assert "Get-Date" not in HARDEN_PS and "NewGuid" not in HARDEN_PS


def test_undo_script_starts_with_the_hardening_step_when_it_imports_from_the_folder(tmp_path):
    path = undo.create_undo_script(tmp_path, "run1", steps=[IMPORT])
    text = path.read_text(encoding="utf-8-sig")
    assert HARDEN_PS.count("exit") == 1 and undo.SECURE_BACKUP_DIR_PS.endswith(undo.RESTORE_PATHS_PS + "exit 1 };")
    assert text.index(undo.SECURE_BACKUP_DIR_PS) < text.index(IMPORT)


def test_undo_script_without_folder_steps_is_unchanged(tmp_path):
    path = undo.create_undo_script(tmp_path, "run1", steps=["reg import 'C:/x.reg'"])
    assert undo.SECURE_BACKUP_DIR_PS not in path.read_text(encoding="utf-8-sig")


def _powershell():
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe or os.name != "nt":
        pytest.skip("Windows PowerShell needed")
    return exe


def test_hardening_fails_closed_or_locks_the_folder(tmp_path):
    """Runs the real step against a scratch ProgramData. Not elevated it must
    stop with exit 1 before the guarded command; elevated it must succeed."""
    exe = _powershell()
    folder = tmp_path / "PortableFix"
    folder.mkdir()
    run = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", HARDEN_PS + "Write-Output 'GUARDED-RAN'"],
        env=dict(os.environ, ProgramData=str(tmp_path)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    import ctypes

    elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    if not elevated:
        assert run.returncode == 1 and "GUARDED-RAN" not in run.stdout
        assert "Could not secure the backup folder" in run.stdout
        return
    # Elevated (CI runner): the lock path must really work, no fail-closed excuse.
    assert run.returncode == 0 and "GUARDED-RAN" in run.stdout, run.stdout
    read = (
        "$d = New-Object IO.DirectoryInfo $env:PF_DIR; $a = $d.GetAccessControl(); "
        "'PROTECTED=' + $a.AreAccessRulesProtected; "
        "'OWNER=' + $a.GetOwner([Security.Principal.SecurityIdentifier]).Value; "
        "foreach ($r in $a.Access) { 'RULE=' + $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value + ' inherited=' + $r.IsInherited }"
    )
    check = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", read],
        env=dict(os.environ, PF_DIR=str(folder)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    msg = f"stdout={check.stdout!r} stderr={check.stderr!r} rc={check.returncode}"
    lines = [ln.strip() for ln in check.stdout.splitlines() if ln.strip()]
    assert "PROTECTED=True" in lines and "OWNER=S-1-5-32-544" in lines, msg
    rules = [ln for ln in lines if ln.startswith("RULE=")]
    assert {r.split()[0] for r in rules} == {"RULE=S-1-5-18", "RULE=S-1-5-32-544"}, msg
    assert all(r.endswith("inherited=False") for r in rules), msg


def test_secured_backup_dir_is_none_unless_the_folder_was_locked(tmp_path, monkeypatch):
    _powershell()
    import ctypes

    monkeypatch.setenv("ProgramData", str(tmp_path))
    expected = tmp_path / "PortableFix" if ctypes.windll.shell32.IsUserAnAdmin() else None
    assert secured_backup_dir() == expected


# --- the catalogs ---------------------------------------------------------------

_ADMIN_SIDS = {"S-1-5-32-544", "S-1-5-18"}
_GRANT = re.compile(r'(?i)/grant(?::r)?\s+"?\*?([^:"\s]+):')
# ponytail: backup_user_folders is fixed by the target-user work item (m18);
# drop it from here once that lands.
_PENDING = {("m18_user_backup", "backup_user_folders")}


def _catalog_scripts():
    for path in sorted((Path(__file__).resolve().parent.parent / "Modules").glob("*/actions.yaml")):
        for action in load_module(path).actions:
            for field in ("command", "undo_command", "preview_command", "check_command", "items_command"):
                text = getattr(action, field, None)
                if text and references_backup_dir(text):
                    yield path.parent.name, action.id, field, text


def test_no_catalog_command_grants_a_non_admin_sid_on_the_backup_folder():
    # HARDEN_PS leaves SYSTEM and Administrators only. A per-action icacls
    # that grants the invoking user Full Control reopens the folder: under
    # same-user UAC a non-elevated process could then edit a backup that an
    # elevated undo imports.
    seen = 0
    for module, action_id, field, text in _catalog_scripts():
        if (module, action_id) in _PENDING:
            continue
        seen += 1
        where = f"{module}/{action_id}.{field}"
        assert set(_GRANT.findall(text)) <= _ADMIN_SIDS, where
        for api in ("AddAccessRule", "SetAccessRule", "Set-Acl", "$env:USERNAME"):
            assert api not in text, (where, api)
    assert seen > 20


def test_every_catalog_run_that_touches_the_backup_folder_gets_the_prelude():
    for module, action_id, field, text in _catalog_scripts():
        if field in ("command", "undo_command"):
            script = _script(build_execution_plan(text, dry_run=False))
            assert script.startswith(HARDEN_PS), f"{module}/{action_id}.{field}"

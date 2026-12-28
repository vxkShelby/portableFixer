import base64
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

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m15_boot_platform" / "actions.yaml"


def test_m15_catalog_loads_13_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m15_boot_platform"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 13


def test_m15_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "boot_bcd_report",
        "boot_tpm_status",
        "boot_bitlocker_status",
        "boot_safe_mode_status",
        "boot_secureboot_ca2023_status",
        "boot_winre_status",
        "boot_esp_free_space_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "boot_clear_safe_mode_flag",
        "boot_enable_f8_legacy_recovery",
        "boot_winre_enable",
        "boot_bitlocker_suspend_once",
        "boot_secureboot_ca2023_task_repair",
        "bitlocker_prevent_auto_encryption",
    }
    assert RiskLevel.DESTRUCTIVE not in by_risk
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m15_catalog_reversible_actions_have_undo():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for undoable in ("boot_enable_f8_legacy_recovery", "boot_clear_safe_mode_flag", "boot_winre_enable",
                     "boot_bitlocker_suspend_once", "boot_secureboot_ca2023_task_repair"):
        assert by_id[undoable].undo_command is not None, undoable
    for not_undoable in (
        "boot_bcd_report",
        "boot_tpm_status",
        "boot_bitlocker_status",
        "boot_safe_mode_status",
        "boot_secureboot_ca2023_status",
        "boot_winre_status",
        "boot_esp_free_space_report",
    ):
        assert by_id[not_undoable].undo_command is None, not_undoable
    # ops: undo is generated from the captured state.
    assert by_id["bitlocker_prevent_auto_encryption"].has_undo


def test_m15_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "boot_winre_enable",
        "boot_bcd_report",
        "boot_tpm_status",
        "boot_bitlocker_status",
        "boot_safe_mode_status",
        "boot_clear_safe_mode_flag",
        "boot_enable_f8_legacy_recovery",
        "boot_secureboot_ca2023_status",
        "boot_winre_status",
        "boot_bitlocker_suspend_once",
        "boot_esp_free_space_report",
        "boot_secureboot_ca2023_task_repair",
        "bitlocker_prevent_auto_encryption",
    }


def test_m15_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m15_catalog_clear_safe_mode_flag_does_not_overwrite_backup_on_second_run():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "boot_clear_safe_mode_flag")
    # Behaviour: test_boot_flag_rerun_keeps_the_visits_backup_and_replaces_a_stale_one.
    assert "if (Test-PfFresh $bk) {" in action.command


def test_m15_catalog_clear_safe_mode_flag_locks_down_its_backup_folder():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "boot_clear_safe_mode_flag")
    # The central prelude (backup_acl.HARDEN_PS) locks the folder to
    # SYSTEM/Administrators; no per-action icacls re-grants the invoking user.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    assert "icacls" not in action.command and "$env:USERNAME" not in action.command
    assert build_execution_plan(action.command, dry_run=False).argv[-1].startswith(HARDEN_PS)


# --- G07 / G18: Secure Boot 2023 certificates and WinRE readiness ----------
#
# Both commands run below in PowerShell against stubbed tools: every cmdlet
# or executable they touch is shadowed by a function (functions win command
# lookup) and the script exits 97 unless each name really resolves to the
# stub, so a test run never queries the host's firmware or recovery setup.
# The stubbed native tools answer with Slovak labels on purpose - a command
# that keyed off English text would fail.

STUB_GUARD_EXIT = 97
SB_ID = "boot_secureboot_ca2023_status"
WINRE_ID = "boot_winre_status"
WINRE_GUID = "{3c9a8e1d-5b7f-11ef-9c2a-a4bb6d0e1f22}"
ZERO_GUID = "{00000000-0000-0000-0000-000000000000}"
WINRE_PATH = "\\\\?\\GLOBALROOT\\device\\harddisk0\\partition4\\Recovery\\WindowsRE"
SECUREBOOT_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\SecureBoot"


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ps_bytes(data: bytes) -> str:
    return f"[Convert]::FromBase64String('{base64.b64encode(data).decode()}')"


def _run_ps(stubs: list, stubbed_names: list, command: str, extra_env=None):
    guard = (
        "foreach ($n in " + ", ".join(_ps_quote(n) for n in stubbed_names) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    # The redirected variables are set inside the script, not in the child's
    # environment: Windows PowerShell cannot even start ("Loading managed
    # Windows PowerShell failed with error 8009001d") with a fake SystemRoot.
    env_lines = [f"$env:{name} = {_ps_quote(value)}" for name, value in (extra_env or {}).items()]
    script = "; ".join(
        ["[Console]::OutputEncoding=[Text.Encoding]::UTF8"] + env_lines + stubs + [guard, helpers_for(command) + command]
    )
    env = dict(os.environ)
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system tool was not stubbed - refusing to run the real one"
    return result


def _verdict(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


# --- boot_clear_safe_mode_flag / boot_enable_f8_legacy_recovery -------------

def _bcd_stubs(tmp_path, enum_lines=(), set_exit=0):
    """bcdedit prints `enum_lines` (localized labels on purpose) for /enum
    and logs /set and /deletevalue; icacls is a logging no-op."""
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    lg = _ps_quote(str(log))
    lines = "; ".join(_ps_quote(line) for line in enum_lines) or "''"
    return log, [
        "function bcdedit.exe { "
        f"Add-Content -Path {lg} -Value ('bcdedit ' + ($args -join ' ')); "
        f"if ($args[0] -eq '/enum') {{ 'Identifikátor {{current}}'; {lines}; $global:LASTEXITCODE = 0 }} "
        f"else {{ $global:LASTEXITCODE = {set_exit} }} }}",
        f"function icacls {{ Add-Content -Path {lg} -Value ('icacls ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }}",
    ]


BCD_NAMES = ["bcdedit.exe", "icacls"]


def _bcd_calls(log):
    return [c for c in log.read_text(encoding="utf-8-sig").splitlines() if c.startswith("bcdedit ")]


def test_clear_safe_mode_flag_with_no_flag_is_nothing_to_clear(tmp_path):
    # bcdedit /deletevalue of an absent element fails, and the catch-all
    # message blamed privileges for a flag that was never there.
    program_data = tmp_path / "ProgramData"
    log, stubs = _bcd_stubs(tmp_path, enum_lines=("description  Windows 11",), set_exit=1)
    result = _run_ps(stubs, BCD_NAMES, _action("boot_clear_safe_mode_flag").command,
                     extra_env={"ProgramData": str(program_data)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No safeboot flag set - nothing to clear." in result.stdout
    assert _bcd_calls(log) == ["bcdedit /enum {current}"]


def test_clear_safe_mode_flag_still_clears_a_set_flag(tmp_path):
    program_data = tmp_path / "ProgramData"
    log, stubs = _bcd_stubs(tmp_path, enum_lines=("safeboot                Minimal",))
    result = _run_ps(stubs, BCD_NAMES, _action("boot_clear_safe_mode_flag").command,
                     extra_env={"ProgramData": str(program_data)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Safe Mode flag cleared" in result.stdout
    assert _bcd_calls(log) == ["bcdedit /enum {current}", "bcdedit /deletevalue {current} safeboot"]
    backup = json.loads((program_data / "PortableFix" / "safe_mode_backup.json").read_text(encoding="utf-8-sig"))
    assert backup == {"SafeBoot": "Minimal"}


def test_f8_legacy_recovery_records_the_prior_policy_and_undo_restores_it(tmp_path):
    # Undo set bootmenupolicy standard unconditionally - a PC that was
    # already on legacy before the action got changed by the undo.
    action = _action("boot_enable_f8_legacy_recovery")
    program_data = tmp_path / "ProgramData"
    log, stubs = _bcd_stubs(tmp_path, enum_lines=("bootmenupolicy          Legacy",))
    result = _run_ps(stubs, BCD_NAMES, action.command, extra_env={"ProgramData": str(program_data)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _bcd_calls(log) == ["bcdedit /enum {current}", "bcdedit /set {current} bootmenupolicy legacy"]
    backup = json.loads((program_data / "PortableFix" / "bootmenupolicy_backup.json").read_text(encoding="utf-8-sig"))
    assert backup == {"BootMenuPolicy": "Legacy"}
    # a second run in the same visit keeps the first backup
    log, stubs = _bcd_stubs(tmp_path, enum_lines=("bootmenupolicy          Legacy",))
    again = _run_ps(stubs, BCD_NAMES, action.command, extra_env={"ProgramData": str(program_data)})
    assert "kept for undo" in again.stdout
    assert json.loads((program_data / "PortableFix" / "bootmenupolicy_backup.json").read_text(encoding="utf-8-sig")) == backup
    log, stubs = _bcd_stubs(tmp_path)
    undo = _run_ps(stubs, BCD_NAMES, action.undo_command, extra_env={"ProgramData": str(program_data)})
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert _bcd_calls(log) == ["bcdedit /set {current} bootmenupolicy legacy"]
    assert "restored to Legacy" in undo.stdout


def _age(path: Path, hours: float) -> None:
    stamp = path.stat().st_mtime - hours * 3600
    os.utime(path, (stamp, stamp))


@pytest.mark.parametrize("action_id, backup_name, first, then, saved", [
    ("boot_enable_f8_legacy_recovery", "bootmenupolicy_backup.json", "bootmenupolicy          Standard",
     "bootmenupolicy          Legacy", {"BootMenuPolicy": "Standard"}),
    ("boot_clear_safe_mode_flag", "safe_mode_backup.json", "safeboot                Network",
     "description  Windows 11", {"SafeBoot": "Network"}),
])
def test_boot_flag_rerun_keeps_the_visits_backup_and_replaces_a_stale_one(
        tmp_path, action_id, backup_name, first, then, saved):
    # Review M6: the backup was written once and never refreshed or consumed,
    # so undo on a later visit restored the state from an old visit.
    action = _action(action_id)
    env = {"ProgramData": str(tmp_path / "ProgramData")}
    bk = tmp_path / "ProgramData" / "PortableFix" / backup_name
    _, stubs = _bcd_stubs(tmp_path, enum_lines=(first,))
    assert _run_ps(stubs, BCD_NAMES, action.command, extra_env=env).returncode == 0
    _, stubs = _bcd_stubs(tmp_path, enum_lines=(then,))
    again = _run_ps(stubs, BCD_NAMES, action.command, extra_env=env)
    assert again.returncode == 0 and "kept for undo" in again.stdout, again.stdout + again.stderr
    assert json.loads(bk.read_text(encoding="utf-8-sig")) == saved
    # a successful undo consumes the backup
    _, stubs = _bcd_stubs(tmp_path)
    undo = _run_ps(stubs, BCD_NAMES, action.undo_command, extra_env=env)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert not bk.exists()
    # a backup from an earlier visit (> 12 h) is replaced, not reused
    _, stubs = _bcd_stubs(tmp_path, enum_lines=(first,))
    _run_ps(stubs, BCD_NAMES, action.command, extra_env=env)
    _age(bk, 13)
    _, stubs = _bcd_stubs(tmp_path, enum_lines=(then,))
    stale = _run_ps(stubs, BCD_NAMES, action.command, extra_env=env)
    assert "kept for undo" not in stale.stdout
    assert json.loads(bk.read_text(encoding="utf-8-sig")) != saved


def test_f8_legacy_recovery_undo_removes_a_policy_that_was_not_set_before(tmp_path):
    action = _action("boot_enable_f8_legacy_recovery")
    program_data = tmp_path / "ProgramData"
    log, stubs = _bcd_stubs(tmp_path, enum_lines=("description  Windows 11",))
    result = _run_ps(stubs, BCD_NAMES, action.command, extra_env={"ProgramData": str(program_data)})
    assert result.returncode == 0, result.stdout + result.stderr
    log, stubs = _bcd_stubs(tmp_path)
    undo = _run_ps(stubs, BCD_NAMES, action.undo_command, extra_env={"ProgramData": str(program_data)})
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert _bcd_calls(log) == ["bcdedit /deletevalue {current} bootmenupolicy"]


def test_f8_legacy_recovery_undo_without_a_backup_changes_nothing(tmp_path):
    log, stubs = _bcd_stubs(tmp_path)
    undo = _run_ps(stubs, BCD_NAMES, _action("boot_enable_f8_legacy_recovery").undo_command,
                   extra_env={"ProgramData": str(tmp_path / "ProgramData")})
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert _bcd_calls(log) == []


# Firmware db/KEK as Get-SecureBootUEFI returns them: EFI signature lists
# holding DER certificates, where the subject CN is plain ASCII between
# binary fields. The UTF-16LE variant covers the second encoding searched.
def _esl(*subjects: str, utf16: bool = False) -> bytes:
    out = b"\xa1\x59\xc0\xa5\xe4\x94\xa7\x4a\x87\xb5\xab\x15\x5c\x2b\xf0\x72"
    for subject in subjects:
        out += b"\x30\x82\x05\x13\x06\x03\x55\x04\x03\x13"
        out += subject.encode("utf-16-le") if utf16 else subject.encode("ascii")
        out += b"\x00\xff"
    return out


DB_2011 = _esl("Microsoft Windows Production PCA 2011", "Microsoft Corporation UEFI CA 2011")
DB_2023 = _esl("Microsoft Windows Production PCA 2011", "Windows UEFI CA 2023", "Microsoft UEFI CA 2023")
KEK_2011 = _esl("Microsoft Corporation KEK CA 2011")
KEK_2023 = _esl("Microsoft Corporation KEK CA 2011", "Microsoft Corporation KEK 2K CA 2023")
UPDATED = {"UEFICA2023Status": "Updated", "WindowsUEFICA2023Capable": 2}


def _run_secureboot(tmp_path, confirm="on", db=DB_2023, kek=KEK_2023, firmware_denied=False,
                    state=None, servicing=None, root=None, issuer="CN=Windows UEFI CA 2023, O=Microsoft Corporation"):
    """confirm: 'on' | 'off' | 'unsupported' | 'unsupported_fqid' | 'denied'. state/servicing/root:
    registry values under SecureBoot\\State, SecureBoot\\Servicing and
    SecureBoot (None = key absent)."""
    def reg(values):
        if values is None:
            return "$null"
        return "[pscustomobject]@{ " + "; ".join(
            f"{k} = {v if isinstance(v, int) else _ps_quote(v)}" for k, v in values.items()
        ) + " }"

    denied = "throw [System.UnauthorizedAccessException]::new('Prístup bol odmietnutý.')"
    confirm_body = {
        "on": "$true",
        "off": "$false",
        # Legacy BIOS: the real cmdlet throws "Cmdlet not supported on this
        # platform" as a PlatformNotSupportedException (localized message).
        "unsupported": "throw [System.PlatformNotSupportedException]::new('Rutina cmdlet nie je na tejto platforme podporovaná.')",
        # Same case when the error surfaces only through its error id, with
        # a generic exception type.
        "unsupported_fqid": "$PSCmdlet.ThrowTerminatingError([System.Management.Automation.ErrorRecord]::new("
        "[System.InvalidOperationException]::new('Nepodporované.'), "
        "'NotSupported,Microsoft.SecureBoot.Commands.ConfirmSecureBootUefiCommand', "
        "[System.Management.Automation.ErrorCategory]::NotImplemented, $null))",
        "denied": denied,
    }[confirm]
    firmware = denied if firmware_denied else (
        f"if ($Name -eq 'db') {{ [pscustomobject]@{{ Bytes = {_ps_bytes(db)} }} }} "
        f"elseif ($Name -eq 'KEK') {{ [pscustomobject]@{{ Bytes = {_ps_bytes(kek)} }} }} "
        "else { throw 'Premenná neexistuje.' }"
    )
    stubs = [
        f"function Confirm-SecureBootUEFI {{ [CmdletBinding()] param() {confirm_body} }}",
        f"function Get-SecureBootUEFI {{ [CmdletBinding()] param([string] $Name) {firmware} }}",
        "function Get-ItemProperty { [CmdletBinding()] param([string] $Path) "
        f"switch ($Path) {{ {_ps_quote(SECUREBOOT_KEY)} {{ {reg(root)} }} "
        f"{_ps_quote(SECUREBOOT_KEY + chr(92) + 'Servicing')} {{ {reg(servicing)} }} "
        f"{_ps_quote(SECUREBOOT_KEY + chr(92) + 'State')} {{ {reg(state)} }} }} }}",
        "function Get-AuthenticodeSignature { [CmdletBinding()] param([string] $FilePath) "
        f"[pscustomobject]@{{ SignerCertificate = [pscustomobject]@{{ Issuer = {_ps_quote(issuer)} }} }} }}",
    ]
    names = ["Confirm-SecureBootUEFI", "Get-SecureBootUEFI", "Get-ItemProperty", "Get-AuthenticodeSignature"]
    return _run_ps(stubs, names, _action(SB_ID).command, extra_env={"SystemRoot": str(tmp_path / "Windows")})


@pytest.mark.parametrize("confirm", ["unsupported", "unsupported_fqid"])
def test_secureboot_legacy_bios_is_not_applicable(tmp_path, confirm):
    result = _run_secureboot(tmp_path, confirm=confirm)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Secure Boot: unsupported" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: NOT APPLICABLE - legacy BIOS")


def test_secureboot_off_is_not_applicable(tmp_path):
    result = _run_secureboot(tmp_path, confirm="off")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Secure Boot: off" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: NOT APPLICABLE - Secure Boot is turned off")


def test_secureboot_certs_present_and_boot_manager_switched_is_ok(tmp_path):
    result = _run_secureboot(tmp_path, servicing=UPDATED, root={"AvailableUpdates": 0})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "db - Windows UEFI CA 2023: present" in result.stdout
    assert "db - Microsoft UEFI CA 2023: present" in result.stdout
    assert "KEK - Microsoft Corporation KEK 2K CA 2023: present" in result.stdout
    assert "UEFICA2023Status: Updated" in result.stdout
    assert "WindowsUEFICA2023Capable: 2" in result.stdout
    assert "AvailableUpdates: 0x0000" in result.stdout
    assert "signed by: CN=Windows UEFI CA 2023" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_secureboot_finds_certificate_names_stored_as_utf16(tmp_path):
    # Odd leading byte: the UTF-16 text sits at an odd offset in the buffer.
    result = _run_secureboot(
        tmp_path,
        db=b"\x01" + _esl("Windows UEFI CA 2023", utf16=True),
        kek=_esl("Microsoft Corporation KEK 2K CA 2023", utf16=True),
        servicing=UPDATED,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_secureboot_missing_certs_needs_action_before_pca_2011_expiry(tmp_path):
    result = _run_secureboot(
        tmp_path, db=DB_2011, kek=KEK_2011,
        servicing={"UEFICA2023Status": "NotStarted", "UEFICA2023Error": 0},
        root={"AvailableUpdates": 0x5944},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    verdict = _verdict(result.stdout)
    assert verdict.startswith("VERDICT: ACTION NEEDED")
    assert "2026-10-19" in verdict
    assert "db - Windows UEFI CA 2023: MISSING" in result.stdout
    assert "KEK - Microsoft Corporation KEK 2K CA 2023: MISSING" in result.stdout
    assert "Windows UEFI CA 2023 is missing from the firmware db." in result.stdout
    assert "PC maker has to supply a BIOS/UEFI update" in result.stdout
    assert "AvailableUpdates: 0x5944" in result.stdout
    assert "Certificate updates are queued" in result.stdout
    assert "reported an error" not in result.stdout


def test_secureboot_db_updated_but_kek_missing_is_not_ok(tmp_path):
    # The typical stuck machine: Windows added the db certificate and even
    # switched the boot manager, but the PC maker never shipped the new KEK.
    result = _run_secureboot(tmp_path, db=DB_2023, kek=KEK_2011, servicing=UPDATED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED")
    assert "KEK 2K CA 2023 is missing from KEK" in result.stdout
    assert "not yet booting with the 2023-signed boot manager" not in result.stdout


def test_secureboot_certs_present_but_boot_manager_not_switched_needs_action(tmp_path):
    result = _run_secureboot(
        tmp_path,
        # REG_DWORD above 0x7FFFFFFF arrives as a negative Int32.
        servicing={"UEFICA2023Status": "InProgress", "WindowsUEFICA2023Capable": 1,
                   "UEFICA2023Error": -2147024891, "UEFICA2023ErrorEvent": 1795},
        issuer="CN=Microsoft Windows Production PCA 2011, O=Microsoft Corporation",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED")
    assert "signed by: CN=Microsoft Windows Production PCA 2011" in result.stdout
    assert "not yet booting with the 2023-signed boot manager" in result.stdout
    assert "UEFICA2023Error: 0x80070005, UEFICA2023ErrorEvent: 1795" in result.stdout
    assert "reported an error" in result.stdout


def test_secureboot_not_elevated_falls_back_to_registry(tmp_path):
    # Confirm-SecureBootUEFI and Get-SecureBootUEFI need administrator rights;
    # the SecureBoot\State and Servicing registry values do not.
    result = _run_secureboot(
        tmp_path, confirm="denied", firmware_denied=True, state={"UEFISecureBootEnabled": 1}, servicing=UPDATED,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Secure Boot: on" in result.stdout
    assert "db/KEK: cannot be read" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_secureboot_not_elevated_and_not_updated_needs_action(tmp_path):
    result = _run_secureboot(
        tmp_path, confirm="denied", firmware_denied=True, state={"UEFISecureBootEnabled": 1},
        servicing={"UEFICA2023Status": "NotStarted"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED")


def test_secureboot_not_elevated_and_switched_but_not_updated_explains_why(tmp_path):
    # Capable=2 alone does not prove the KEK 2023 certificate is present, so
    # the verdict stays ACTION NEEDED - but it must name a reason.
    result = _run_secureboot(
        tmp_path, confirm="denied", firmware_denied=True, state={"UEFISecureBootEnabled": 1},
        servicing={"WindowsUEFICA2023Capable": 2},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED")
    assert " - db/KEK could not be checked without administrator rights" in result.stdout
    assert "not yet booting with the 2023-signed boot manager" not in result.stdout


def test_secureboot_not_elevated_and_registry_off_is_not_applicable(tmp_path):
    result = _run_secureboot(tmp_path, confirm="denied", state={"UEFISecureBootEnabled": 0})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: NOT APPLICABLE")


def test_secureboot_state_unreadable_fails_the_check(tmp_path):
    result = _run_secureboot(tmp_path, confirm="denied", state=None)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Could not determine the Secure Boot state" in result.stdout
    assert "VERDICT" not in result.stdout


def test_secureboot_firmware_unreadable_without_servicing_state_fails_the_check(tmp_path):
    result = _run_secureboot(tmp_path, firmware_denied=True, servicing=None)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "VERDICT" not in result.stdout


# --- WinRE -----------------------------------------------------------------

def _reagent_xml(state: int) -> str:
    location = "\\Recovery\\WindowsRE" if state else ""
    return (
        "<?xml version='1.0' encoding='utf-8' standalone='yes'?>\n"
        "<WindowsRE version=\"2.0\">\n"
        f"  <WinreBCD id=\"{WINRE_GUID if state else ZERO_GUID}\"/>\n"
        f"  <WinreLocation path=\"{location}\" id=\"0\" offset=\"0\" guid=\"{ZERO_GUID}\"/>\n"
        f"  <ImageLocation path=\"\" id=\"0\" offset=\"0\" guid=\"{ZERO_GUID}\"/>\n"
        f"  <InstallState state=\"{state}\"/>\n"
        "</WindowsRE>\n"
    )


def _reagentc_info(enabled: bool) -> list:
    # Slovak labels on purpose: only the device path and the GUID may be used.
    return [
        "Konfigurácia prostredia Windows Recovery Environment (Windows RE) a obnovenia systému:",
        "",
        f"    Stav prostredia Windows RE:         {'Povolené' if enabled else 'Zakázané'}",
        f"    Umiestnenie prostredia Windows RE:  {WINRE_PATH if enabled else ''}",
        f"    Identifikátor BCD:                  {(WINRE_GUID if enabled else ZERO_GUID)[1:-1]}",
        "    Umiestnenie obrazu obnovenia:",
        "    Index obrazu obnovenia:             0",
        "REAGENTC.EXE: Operácia bola úspešná.",
    ]


QMR_XML = (
    "<?xml version='1.0' encoding='utf-8'?>\n\n<WindowsRE>\n    <WifiCredential>\n"
    "        <Wifi ssid=\"KlientWiFi\" password=\"TajneHeslo123\" />\n    </WifiCredential>\n"
    "    <CloudRemediation state=\"1\" />\n"
    "    <AutoRemediation state=\"0\" totalwaittime=\"2400\" waitinterval=\"120\"/>\n</WindowsRE>\n\n"
    "REAGENTC.EXE: Operácia bola úspešná.\n"
)


def _run_winre(tmp_path, enabled=True, xml_state=None, reagentc_exit=0, wim=False,
               part_free_mb=600, part_gpt="{de94bba4-06d1-4d40-a16a-bfd50179d6ac}", qmr=QMR_XML, qmr_exit=0):
    """xml_state: None = no ReAgent.xml, else its InstallState (1/0)."""
    recovery = tmp_path / "Windows" / "System32" / "Recovery"
    recovery.mkdir(parents=True)
    if xml_state is not None:
        (recovery / "ReAgent.xml").write_text(_reagent_xml(xml_state), encoding="utf-8")
    if wim:
        (recovery / "Winre.wim").write_bytes(b"MSWIM\x00")
    temp = tmp_path / "temp"
    temp.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    lg = _ps_quote(str(log))
    info = "; ".join(_ps_quote(line) for line in _reagentc_info(enabled))
    stubs = [
        "function reagentc.exe { "
        f"Add-Content -Path {lg} -Value ('reagentc ' + ($args -join ' ')); {info}; $global:LASTEXITCODE = {reagentc_exit} }}",
        "function Start-Process { [CmdletBinding()] param([string] $FilePath, [string[]] $ArgumentList, "
        "[string] $RedirectStandardOutput, [switch] $NoNewWindow, [switch] $Wait, [switch] $PassThru) "
        f"Add-Content -Path {lg} -Value ('Start-Process ' + $FilePath + ' ' + ($ArgumentList -join ' ')); "
        f"Set-Content -LiteralPath $RedirectStandardOutput -Value {_ps_quote(qmr)} -Encoding UTF8; "
        f"[pscustomobject]@{{ ExitCode = {qmr_exit} }} }}",
        "function Get-Partition { [CmdletBinding()] param([int] $DiskNumber, [int] $PartitionNumber) "
        f"Add-Content -Path {lg} -Value ('Get-Partition ' + $DiskNumber + ' ' + $PartitionNumber); "
        f"[pscustomobject]@{{ Type = 'Recovery'; GptType = {_ps_quote(part_gpt)}; MbrType = $null; Size = 750MB }} }}",
        "function Get-Volume { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)] $InputObject) "
        f"process {{ [pscustomobject]@{{ SizeRemaining = {part_free_mb}MB }} }} }}",
    ]
    names = ["reagentc.exe", "Start-Process", "Get-Partition", "Get-Volume"]
    env = {"SystemRoot": str(tmp_path / "Windows"), "TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp)}
    result = _run_ps(stubs, names, _action(WINRE_ID).command, extra_env=env)
    return result, log.read_text(encoding="utf-8-sig").splitlines(), temp


def test_winre_enabled_is_ok_with_partition_and_qmr_state(tmp_path):
    result, calls, _ = _run_winre(tmp_path, enabled=True, xml_state=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ReAgent.xml: InstallState=1, WinreBCD={WINRE_GUID}" in result.stdout
    assert "WinRE partition: disk 0, partition 4, type Recovery, size 750 MB, free 600 MB" in result.stdout
    assert "Get-Partition 0 4" in calls
    assert "Quick Machine Recovery: cloud remediation on, auto remediation off" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK - WinRE is enabled;")


def test_winre_qmr_settings_never_leak_the_wifi_password_and_temp_file_is_deleted(tmp_path):
    result, calls, temp = _run_winre(tmp_path, enabled=True, xml_state=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TajneHeslo123" not in result.stdout + result.stderr
    assert "KlientWiFi" not in result.stdout + result.stderr
    assert [c for c in calls if c.startswith("Start-Process reagentc.exe /getrecoverysettings")]
    assert list(temp.iterdir()) == []


def test_winre_low_free_space_on_partition_is_flagged(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=1, part_free_mb=90)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "free 90 MB" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK - WinRE is enabled, but its partition has less than 250 MB free")


def test_winre_low_free_space_on_a_non_recovery_partition_is_not_flagged(tmp_path):
    # Guards against reagentc's partition number pointing at another
    # partition (e.g. the 100 MB EFI one): report it, do not raise the note.
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=1, part_free_mb=90,
                              part_gpt="{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "free 90 MB (not a recovery-type partition" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK - WinRE is enabled;")


def test_winre_disabled_with_wim_present_needs_reagentc_enable(tmp_path):
    result, calls, _ = _run_winre(tmp_path, enabled=False, xml_state=0, wim=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"Winre\.wim in .*: present", result.stdout)
    assert not [c for c in calls if c.startswith("Get-Partition")]
    verdict = _verdict(result.stdout)
    assert verdict.startswith("VERDICT: ACTION NEEDED - WinRE is disabled but Winre.wim is present")
    assert "reagentc /enable" in verdict


def test_winre_disabled_without_wim_needs_install_media(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=False, xml_state=0, wim=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"Winre\.wim in .*: MISSING", result.stdout)
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED - WinRE is disabled and Winre.wim is missing")


def test_winre_reagentc_decides_even_when_reagent_xml_is_missing(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ReAgent.xml: not found" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_winre_falls_back_to_reagent_xml_when_reagentc_fails(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=0, reagentc_exit=2, wim=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "using ReAgent.xml InstallState" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: ACTION NEEDED - WinRE is disabled")


def test_winre_fails_the_check_when_neither_source_is_readable(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=None, reagentc_exit=5)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Could not determine the WinRE state" in result.stdout
    assert "VERDICT" not in result.stdout


def test_winre_qmr_absent_on_older_builds(tmp_path):
    result, _, _ = _run_winre(tmp_path, enabled=True, xml_state=1, qmr="Neplatný parameter.\n", qmr_exit=87)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Quick Machine Recovery: not available on this Windows build." in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OK")


# --- static checks -----------------------------------------------------------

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


def test_m15_catalog_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    module = load_module(CATALOG_PATH)
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in module.actions
        for field in ("command", "undo_command", "preview_command")
        if getattr(a, field)
    }
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    env = dict(os.environ, PFSCRIPTS_FILE=str(scripts_file))
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=env, capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


# The only patterns the two commands may match: a FullyQualifiedErrorId
# fragment, the reagentc device path, a GUID, the recovery partition GPT type
# and the QMR XML element names - none of them is display-language text.
ALLOWED_PATTERNS = {
    "NotSupported",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac",
    r"(?i)\\\\\?\\GLOBALROOT\\device\\harddisk(\d+)\\partition(\d+)\\[^\s]*",
    r"(?!\{?0{8}-0{4}-0{4}-0{4}-0{12})\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}?",
    r'<CloudRemediation\s[^>]*state="(\d+)"',
    r'<AutoRemediation\s[^>]*state="(\d+)"',
}


@pytest.mark.parametrize("action_id", [SB_ID, WINRE_ID])
def test_secureboot_and_winre_never_match_localized_text(action_id):
    command = _action(action_id).command
    patterns = re.findall(r"-match '([^']*)'", command) + re.findall(r"\[regex\]::Match\(\$\w+, '([^']*)'\)", command)
    assert patterns
    assert set(patterns) <= ALLOWED_PATTERNS, set(patterns) - ALLOWED_PATTERNS
    # No other way of matching text, and exception messages (localized) are
    # never looked at - only exception types and FullyQualifiedErrorId.
    for forbidden in ("Select-String", "-like", "-imatch", "-cmatch", "-notmatch", "-replace", "-split",
                      "Where-Object", ".Message", "[regex]::Matches", "IndexOf"):
        assert forbidden not in command, f"{action_id}: {forbidden}"
    # The English reagentc labels must not reappear in any form.
    for label in ("Windows RE status", "Windows RE location", "Enabled", "Disabled", "Operation Successful",
                  "BCD) identifier", "Recovery image location"):
        assert label not in _action(WINRE_ID).command, label


def test_secureboot_and_winre_are_read_only():
    for action_id in (SB_ID, WINRE_ID):
        action = _action(action_id)
        assert action.risk == RiskLevel.SAFE
        assert action.undo_command is None and action.preview_command is None
        for verb in ("Set-", "New-Item", "reg add", "bcdedit", "reagentc.exe /enable", "'/enable'", "/disable", "Start-ScheduledTask",
                     "/setrecoverysettings", "/setreimage"):
            assert verb not in action.command, f"{action_id}: {verb}"
    # The one Remove-Item deletes the QMR temp file holding the Wi-Fi password.
    winre = _action(WINRE_ID).command
    assert winre.count("Remove-Item") == 1
    assert "finally { Remove-Item -LiteralPath $qf" in winre


# --- boot_winre_enable (review group E) ---------------------------------------------

def _winre_run(tmp_path, script, state, reagentc_exit=0, new_state="1"):
    from report_rig import ps_quote, run_ps

    rec = tmp_path / "Windows" / "System32" / "Recovery"
    rec.mkdir(parents=True, exist_ok=True)
    xml = rec / "ReAgent.xml"
    if state is not None:
        xml.write_text(f'<?xml version="1.0"?><WindowsRE><InstallState state="{state}"/></WindowsRE>', encoding="utf-8")
    (rec / "Winre.wim").write_bytes(b"x")
    log = tmp_path / "calls.log"
    # Pointing $env:SystemRoot elsewhere breaks .NET assembly loading (ConvertTo-Json),
    # so the command's $env:SystemRoot is swapped for the temp folder instead.
    script = script.replace("$env:SystemRoot", ps_quote(tmp_path / "Windows"))
    stubs = [
        f"$env:ProgramData = {ps_quote(tmp_path / 'PD')}",
        f"function reagentc.exe {{ Add-Content {ps_quote(log)} ('reagentc ' + ($args -join ' ')); "
        f"Set-Content -LiteralPath {ps_quote(xml)} -Value ('<WindowsRE><InstallState state=\"' + $(if ($args[0] -eq '/enable') {{ '{new_state}' }} else {{ '0' }}) + '\"/></WindowsRE>'); "
        f"'Operacia bola uspesna.'; $global:LASTEXITCODE = {reagentc_exit} }}",
    ]
    result = run_ps(script, stubs, ("reagentc.exe",))
    calls = log.read_text(encoding="utf-8-sig").splitlines() if log.exists() else []
    if log.exists():
        log.unlink()
    return result, calls


def _m15_action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def test_winre_enable_turns_a_disabled_winre_on_and_undo_turns_it_off_again(tmp_path):
    action = _m15_action("boot_winre_enable")
    result, calls = _winre_run(tmp_path, action.command, state="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["reagentc /enable"] and "VERDICT: OK" in result.stdout
    undone, calls = _winre_run(tmp_path, action.undo_command, state=None)
    assert undone.returncode == 0, undone.stdout + undone.stderr
    assert calls == ["reagentc /disable"]


def test_winre_enable_changes_nothing_when_already_on_and_undo_leaves_it_on(tmp_path):
    action = _m15_action("boot_winre_enable")
    result, calls = _winre_run(tmp_path, action.command, state="1")
    assert result.returncode == 0 and calls == [] and "already enabled" in result.stdout
    undone, calls = _winre_run(tmp_path, action.undo_command, state=None)
    assert undone.returncode == 0 and calls == []


@pytest.mark.parametrize("exit_code, new_state", [(2, "0"), (0, "0")])
def test_winre_enable_fails_on_an_exit_code_or_a_state_that_stays_off(tmp_path, exit_code, new_state):
    result, _ = _winre_run(tmp_path, _m15_action("boot_winre_enable").command, state="0",
                           reagentc_exit=exit_code, new_state=new_state)
    assert result.returncode == 1 and "VERDICT: FAILED" in result.stdout


# --- boot_bitlocker_suspend_once (P-9) ---------------------------------------

def _bitlocker_stubs(tmp_path, protection=1, return_value=0, readable=True, takes_effect=True, throws=False):
    # Stateful: a successful DisableKeyProtectors sets ProtectionStatus 0
    # (unless takes_effect is False), EnableKeyProtectors sets 1.
    log = tmp_path / "cim.log"
    log.write_text("", encoding="utf-8")
    lg = _ps_quote(str(log))
    volume = "[pscustomobject]@{ DriveLetter = 'C:'; ProtectionStatus = $global:Prot }" if readable else "$null"
    effect = "$true" if takes_effect else "$false"
    return log, [
        f"$env:SystemDrive = 'C:'; $env:ProgramData = {_ps_quote(str(tmp_path))}; $global:Prot = {protection}",
        f"function Get-CimInstance {{ Add-Content -Path {lg} -Value ('get ' + ($args -join ' ')); {volume} }}",
        "function Invoke-CimMethod { [CmdletBinding()] param($InputObject, $MethodName, $Arguments) "
        f"Add-Content -Path {lg} -Value ('call ' + $MethodName + ' ' + $(if ($Arguments) {{ [string]$Arguments.DisableCount }} else {{ '' }})); "
        + ("Write-Error 'WMI access denied'; return; " if throws else "")
        + f"if ({return_value} -eq 0 -and {effect}) {{ $global:Prot = $(if ($MethodName -eq 'EnableKeyProtectors') {{ 1 }} else {{ 0 }}) }}; "
        f"[pscustomobject]@{{ ReturnValue = [uint32]{return_value} }} }}",
    ]


def _cim_calls(log):
    return [c.strip() for c in log.read_text(encoding="utf-8-sig").splitlines() if c.startswith("call ")]


CIM_NAMES = ["Get-CimInstance", "Invoke-CimMethod"]


def test_bitlocker_suspend_once_suspends_for_exactly_one_restart(tmp_path):
    log, stubs = _bitlocker_stubs(tmp_path, protection=1)
    result = _run_ps(stubs, CIM_NAMES, _action("boot_bitlocker_suspend_once").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _cim_calls(log) == ["call DisableKeyProtectors 1"]
    assert "suspended for the next restart only" in result.stdout


def test_bitlocker_suspend_once_with_protection_off_changes_nothing(tmp_path):
    log, stubs = _bitlocker_stubs(tmp_path, protection=0)
    result = _run_ps(stubs, CIM_NAMES, _action("boot_bitlocker_suspend_once").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _cim_calls(log) == []
    assert "nothing to suspend" in result.stdout


def test_bitlocker_suspend_once_reports_a_wmi_failure(tmp_path):
    log, stubs = _bitlocker_stubs(tmp_path, protection=1, return_value=0x80310000)
    result = _run_ps(stubs, CIM_NAMES, _action("boot_bitlocker_suspend_once").command)
    assert result.returncode == 1
    assert "0x80310000" in result.stdout


def test_bitlocker_suspend_once_unreadable_volume_is_an_error_not_a_change(tmp_path):
    log, stubs = _bitlocker_stubs(tmp_path, readable=False)
    result = _run_ps(stubs, CIM_NAMES, _action("boot_bitlocker_suspend_once").command)
    assert result.returncode == 1
    assert _cim_calls(log) == []


def test_bitlocker_suspend_once_undo_resumes_protection_it_suspended(tmp_path):
    action = _action("boot_bitlocker_suspend_once")
    log, stubs = _bitlocker_stubs(tmp_path, protection=1)
    assert _run_ps(stubs, CIM_NAMES, action.command).returncode == 0
    assert (tmp_path / "PortableFix" / "boot_bitlocker_suspend_once_backup.json").exists()
    log, stubs = _bitlocker_stubs(tmp_path, protection=0)
    result = _run_ps(stubs, CIM_NAMES, action.undo_command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _cim_calls(log) == ["call EnableKeyProtectors"]
    assert not (tmp_path / "PortableFix" / "boot_bitlocker_suspend_once_backup.json").exists()


def test_bitlocker_suspend_once_undo_leaves_a_suspend_done_by_hand(tmp_path):
    # Review 2 M2-11: suspended before the run -> the run is a no-op, and its
    # undo must not switch protection on in the middle of a firmware update.
    action = _action("boot_bitlocker_suspend_once")
    (tmp_path / "PortableFix").mkdir()
    (tmp_path / "PortableFix" / "boot_bitlocker_suspend_once_backup.json").write_text("{}", encoding="utf-8")
    _age(tmp_path / "PortableFix" / "boot_bitlocker_suspend_once_backup.json", 13)  # an earlier visit
    log, stubs = _bitlocker_stubs(tmp_path, protection=0)
    assert _run_ps(stubs, CIM_NAMES, action.command).returncode == 0
    result = _run_ps(stubs, CIM_NAMES, action.undo_command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _cim_calls(log) == []
    assert "did not suspend" in result.stdout


@pytest.mark.parametrize("kwargs", [{"takes_effect": False}, {"throws": True}])
def test_bitlocker_suspend_once_success_needs_the_volume_to_read_suspended(tmp_path, kwargs):
    log, stubs = _bitlocker_stubs(tmp_path, protection=1, **kwargs)
    result = _run_ps(stubs, CIM_NAMES, _action("boot_bitlocker_suspend_once").command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "suspended for the next restart only" not in result.stdout
    assert not (tmp_path / "PortableFix" / "boot_bitlocker_suspend_once_backup.json").exists()


# --- WP1: system partition free space, Secure Boot task, device encryption ---

ESP_ID = "boot_esp_free_space_report"
EFI_GUID = "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}"


def _run_esp(free_mb=None, list_fails=False):
    """One EFI partition of 100 MB with `free_mb` MB free (None = volume
    unreadable), plus a data partition that must be ignored."""
    parts = (
        "@([pscustomobject]@{ GptType = '" + EFI_GUID + "'; IsSystem = $true; DiskNumber = 0; PartitionNumber = 1; Size = 100MB }, "
        "[pscustomobject]@{ GptType = '{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}'; IsSystem = $false; DiskNumber = 0; PartitionNumber = 3; Size = 200GB })"
    )
    volume = "throw 'Prístup zamietnutý'" if free_mb is None else f"[pscustomobject]@{{ SizeRemaining = {free_mb}MB }}"
    stubs = [
        "function Get-Partition { [CmdletBinding()] param() " + ("throw 'Prístup zamietnutý'" if list_fails else parts) + " }",
        "function Get-Volume { [CmdletBinding()] param($Partition) " + volume + " }",
    ]
    return _run_ps(stubs, ["Get-Partition", "Get-Volume"], _action(ESP_ID).command)


def test_esp_low_free_space_is_attention_and_names_kb3086249():
    result = _run_esp(free_mb=9)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EFI system partition: disk 0, partition 1, size 100 MB, free 9 MB" in result.stdout
    verdict = _verdict(result.stdout)
    assert verdict.startswith("VERDICT: ATTENTION") and "KB3086249" in verdict and "0x800f0922" in verdict
    assert "partition 3" not in result.stdout


def test_esp_enough_free_space_is_ok():
    result = _run_esp(free_mb=40)
    assert result.returncode == 0
    assert _verdict(result.stdout).startswith("VERDICT: OK")


def test_esp_unreadable_volume_or_partition_list_fails():
    result = _run_esp(free_mb=None)
    assert result.returncode == 1 and _verdict(result.stdout).startswith("VERDICT: UNKNOWN")
    result = _run_esp(list_fails=True)
    assert result.returncode == 1 and "needs administrator" in result.stdout


def test_esp_report_is_read_only():
    command = _action(ESP_ID).command
    for word in ("Resize-Partition", "mountvol", "Remove-Item", "Set-Partition", "diskpart"):
        assert word not in command


TASK_ID = "boot_secureboot_ca2023_task_repair"
TASK_NAMES = ["Confirm-SecureBootUEFI", "Get-ScheduledTask", "Enable-ScheduledTask", "Disable-ScheduledTask"]


def _task_stubs(tmp_path, secure_boot="on", state="Disabled"):
    """Confirm-SecureBootUEFI per `secure_boot` (on/off/unsupported), a task
    whose state lives in a file, and Enable/Disable that log and update it."""
    st = tmp_path / "task_state.txt"
    if state is not None:
        st.write_text(state, encoding="utf-8")
    log = tmp_path / "task_calls.log"
    log.write_text("", encoding="utf-8")
    sq, lq = _ps_quote(str(st)), _ps_quote(str(log))
    confirm = {"on": "$true", "off": "$false",
               "unsupported": "throw [System.PlatformNotSupportedException]::new('nepodporované')"}[secure_boot]
    return log, [
        "function Confirm-SecureBootUEFI { [CmdletBinding()] param() " + confirm + " }",
        "function Get-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) "
        f"if (Test-Path -LiteralPath {sq}) {{ [pscustomobject]@{{ TaskPath = $TaskPath; TaskName = $TaskName; State = (Get-Content -LiteralPath {sq} -Raw).Trim() }} }} }}",
        "function Enable-ScheduledTask { [CmdletBinding()] param($InputObject) "
        f"Add-Content -LiteralPath {lq} -Value 'enable'; Set-Content -LiteralPath {sq} -Value 'Ready' }}",
        "function Disable-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) "
        f"Add-Content -LiteralPath {lq} -Value ('disable ' + $TaskPath + $TaskName); Set-Content -LiteralPath {sq} -Value 'Disabled' }}",
    ]


def _task_calls(log):
    return log.read_text(encoding="utf-8-sig").splitlines()


@pytest.mark.parametrize("secure_boot", ["off", "unsupported"])
def test_task_repair_refuses_without_secure_boot_and_writes_nothing(tmp_path, secure_boot):
    data = tmp_path / "ProgramData"
    action = _action(TASK_ID)
    for script in (action.preview_command, action.command):
        log, stubs = _task_stubs(tmp_path, secure_boot=secure_boot)
        result = _run_ps(stubs, TASK_NAMES, script, extra_env={"ProgramData": str(data)})
        assert result.returncode == 0, result.stdout + result.stderr
        assert _task_calls(log) == []
    assert "NOT APPLICABLE" in result.stdout
    assert not data.exists()


def test_task_repair_dry_run_preview_changes_nothing_on_a_disabled_task(tmp_path):
    data = tmp_path / "ProgramData"
    log, stubs = _task_stubs(tmp_path)
    result = _run_ps(stubs, TASK_NAMES, _action(TASK_ID).preview_command, extra_env={"ProgramData": str(data)})
    assert result.returncode == 0
    assert "Would enable the task" in result.stdout
    assert _task_calls(log) == [] and not data.exists()


def test_task_repair_enables_a_disabled_task_and_undo_disables_it_again(tmp_path):
    data = tmp_path / "ProgramData"
    action = _action(TASK_ID)
    log, stubs = _task_stubs(tmp_path)
    result = _run_ps(stubs, TASK_NAMES, action.command, extra_env={"ProgramData": str(data)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _verdict(result.stdout).startswith("VERDICT: OK - the Secure-Boot-Update task is enabled again")
    assert "BitLocker recovery key" in result.stdout
    assert _task_calls(log) == ["enable"]
    # Never writes AvailableUpdates and never starts the task by hand.
    assert "AvailableUpdates" not in action.command and "Start-ScheduledTask" not in action.command

    result = _run_ps(stubs, TASK_NAMES, action.undo_command, extra_env={"ProgramData": str(data)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _task_calls(log)[-1] == "disable \\Microsoft\\Windows\\PI\\Secure-Boot-Update"
    assert "cannot be taken back" in result.stdout
    assert not (data / "PortableFix" / "boot_secureboot_ca2023_task_repair_backup.json").exists()


def test_task_repair_leaves_an_enabled_task_alone_and_undo_keeps_it(tmp_path):
    data = tmp_path / "ProgramData"
    action = _action(TASK_ID)
    log, stubs = _task_stubs(tmp_path, state="Ready")
    result = _run_ps(stubs, TASK_NAMES, action.command, extra_env={"ProgramData": str(data)})
    assert result.returncode == 0 and "already enabled" in result.stdout
    result = _run_ps(stubs, TASK_NAMES, action.undo_command, extra_env={"ProgramData": str(data)})
    assert result.returncode == 0 and "left as is" in result.stdout
    assert _task_calls(log) == []


def test_task_repair_missing_task_fails_without_changes(tmp_path):
    log, stubs = _task_stubs(tmp_path, state=None)
    result = _run_ps(stubs, TASK_NAMES, _action(TASK_ID).command, extra_env={"ProgramData": str(tmp_path / "pd")})
    assert result.returncode == 1 and "is missing" in result.stdout
    assert _task_calls(log) == []


def test_task_repair_and_device_encryption_stay_out_of_select_all():
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    assert by_id[TASK_ID].exclude_from_select_all and by_id[TASK_ID].bitlocker_sensitive
    assert by_id["bitlocker_prevent_auto_encryption"].exclude_from_select_all


def test_prevent_auto_encryption_ops_round_trip(tmp_path):
    from ops_rig import Machine, command_with_state

    from portablefix import ops

    action = _action("bitlocker_prevent_auto_encryption")
    key = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\BitLocker"
    machine = Machine(tmp_path, registry={key: {"Other": ("DWord", 7)}})
    state_path = ops.state_file_path(tmp_path, "run1", action.id)
    result = machine.run(command_with_state(action.command, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert machine.values(key) == {"Other": ("DWord", 7), "PreventDeviceEncryption": ("DWord", 1)}
    assert "already encrypted stay encrypted" in result.stdout

    result = machine.run(ops.undo_step(action.id, action.ops, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert machine.values(key) == {"Other": ("DWord", 7)}


def test_bitlocker_suspend_once_run_again_while_suspended_can_still_be_undone(tmp_path):
    action = _action("boot_bitlocker_suspend_once")
    _, stubs = _bitlocker_stubs(tmp_path, protection=1)
    assert _run_ps(stubs, CIM_NAMES, action.command).returncode == 0
    _, stubs = _bitlocker_stubs(tmp_path, protection=0)
    again = _run_ps(stubs, CIM_NAMES, action.command)
    assert again.returncode == 0 and "kept for undo" in again.stdout, again.stdout + again.stderr
    log, stubs = _bitlocker_stubs(tmp_path, protection=0)
    _run_ps(stubs, CIM_NAMES, action.undo_command)
    assert _cim_calls(log) == ["call EnableKeyProtectors"]


def test_safe_mode_status_that_cannot_read_the_boot_configuration_is_a_failure():
    import os
    import shutil
    import subprocess

    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "boot_safe_mode_status").command
    result = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command",
                             "function bcdedit.exe { 'Access is denied.'; $global:LASTEXITCODE = 1 }; " + command],
                            capture_output=True, text=True, timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 1 and "bcdedit exit 1" in result.stdout, result.stdout + result.stderr

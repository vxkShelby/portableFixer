from pathlib import Path

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m01_diagnostics" / "actions.yaml"


def test_m01_catalog_loads_32_actions_in_diagnostics_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m01_diagnostics"
    assert module.category == ModuleCategory.DIAGNOSTICS
    assert len(module.actions) == 32


def test_m01_catalog_all_actions_safe_readonly():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.risk == RiskLevel.SAFE
        assert action.undo_command is None


def test_m01_catalog_action_ids_are_unique():
    module = load_module(CATALOG_PATH)
    ids = [a.id for a in module.actions]
    assert len(ids) == len(set(ids))


def test_m01_catalog_covers_core_system_info_actions():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert {
        "os_info", "computer_info", "bios_info", "cpu_info", "memory_info",
        "volumes", "physical_disks", "recent_hotfixes", "defender_status",
        "top_cpu_processes", "pending_reboot", "eventlog_critical_7d",
        "bsod_summary", "disk_reliability_counters", "installed_software",
        "boot_time_breakdown", "battery_health_report", "eventlog_full_export",
        "full_system_snapshot_report", "win11_upgrade_readiness",
    }.issubset(ids)


def test_m01_catalog_covers_new_system_state_gap_actions():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert {
        "activation_status", "restore_points", "uptime_faststartup",
        "os_edition_eol", "bitlocker_status", "tpm_status", "pagefile_info",
    }.issubset(ids)


def test_m01_catalog_covers_crash_triage_actions():
    # G06 - their behaviour is tested against stubs in tests/test_crash_triage.py.
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert {
        "crash_bugcheck_triage", "whea_hardware_errors", "reliability_history", "crash_dump_evidence",
    }.issubset(ids)


def test_m01_catalog_full_system_snapshot_has_an_inactivity_timeout():
    # It chains several potentially-slow queries (scheduled tasks, network
    # connections) into one command, so it needs more headroom than the
    # default before the inactivity watchdog would call it stalled.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "full_system_snapshot_report")
    assert action.inactivity_timeout_sec == 60


def test_m01_catalog_diagnostic_exports_lock_down_their_output_folder():
    # battery_health_report and eventlog_full_export write potentially
    # sensitive data (event logs, battery telemetry) under
    # %ProgramData%\PortableFix. The central prelude (backup_acl.HARDEN_PS)
    # locks it to SYSTEM/Administrators on every run; a per-action icacls
    # that re-granted the invoking user Full Control reopened it.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("battery_health_report", "eventlog_full_export"):
        command = by_id[action_id].command
        assert "icacls" not in command and "$env:USERNAME" not in command, action_id
        assert build_execution_plan(command, dry_run=False).argv[-1].startswith(HARDEN_PS), action_id


def test_m01_catalog_eventlog_export_exit_code_reflects_actual_result():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "eventlog_full_export")
    assert "exit 1" in action.command
    assert "exit 0" in action.command


def test_m01_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


# --- os_edition_eol (lifecycle verdict) and win11_upgrade_readiness ---------------
# Both run in PowerShell against stubbed registry / CIM / clock (tests/report_rig.py);
# the session culture is Slovak, so a date parsed with the current culture fails here.

import pytest

from report_rig import registry_stub, run_ps

CV_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"
SB_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\SecureBoot\\State"


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _eol(build, edition="Core", today="2026-11-18", install_type="Client"):
    cv = {"CurrentBuildNumber": str(build), "DisplayVersion": "x", "UBR": 1, "EditionID": edition,
          "InstallationType": install_type}
    clock = f"function Get-Date {{ [datetime]'{today}' }}"
    result = run_ps(_action("os_edition_eol").command, [registry_stub({CV_KEY: cv}), clock],
                    names=("Get-ItemProperty", "Get-Date"))
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.startswith("VERDICT")][0]


@pytest.mark.parametrize("build,edition,today,expected", [
    (26200, "Core", "2026-11-18", "SUPPORTED - Windows 11 25H2 (Home/Pro) is supported until 2027-10-12 (328 days)"),
    (26100, "Professional", "2026-11-18", "OUT OF SUPPORT - Windows 11 24H2 (Home/Pro) ended on 2026-10-13 (36 days ago)"),
    (26100, "Enterprise", "2026-11-18", "SUPPORTED - Windows 11 24H2 (Enterprise/Education) is supported until 2027-10-12"),
    (22631, "Education", "2026-11-18", "OUT OF SUPPORT - Windows 11 23H2 (Enterprise/Education) ended on 2026-11-10"),
    (26200, "Core", "2027-05-01", "ENDING SOON - Windows 11 25H2 (Home/Pro) support ends in 164 days (2027-10-12)"),
    (26300, "Core", "2026-12-22", "SUPPORTED - Windows 11 26H2 (Home/Pro) is supported until 2028-10-10"),
    (28000, "Enterprise", "2026-12-22", "SUPPORTED - Windows 11 26H1 (Enterprise/Education) is supported until 2029-03-13"),
])
def test_m01_os_edition_eol_gives_a_windows_11_verdict(build, edition, today, expected):
    assert expected in _eol(build, edition, today)


def test_m01_os_edition_eol_stale_table_says_unknown_but_an_ended_release_stays_out_of_support():
    # Table last updated 2026-12-22, stale after 180 days: a future end date can
    # no longer be trusted as "supported", a past one cannot become supported.
    assert "UNKNOWN - the built-in table is older than 180 days (last updated 2026-12-22)" in _eol(26200, "Core", "2027-07-01")
    assert "OUT OF SUPPORT" in _eol(26100, "Core", "2027-07-01")


@pytest.mark.parametrize("build,edition,install_type,expected", [
    (29000, "Core", "Client", "UNKNOWN - build 29000 is not in the built-in table"),
    (26100, "EnterpriseS", "Client", "UNKNOWN - this edition"),
    (26100, "ServerStandard", "Server", "UNKNOWN - this edition"),
    (19045, "Professional", "Client", "OUT OF SUPPORT - Windows 10 reached end of support on 2025-10-14"),
])
def test_m01_os_edition_eol_never_calls_an_unlisted_release_supported(build, edition, install_type, expected):
    assert expected in _eol(build, edition, install_type=install_type)


def test_m01_os_edition_eol_prints_the_table_date_and_is_read_only():
    action = _action("os_edition_eol")
    assert "$tableUpdated = '2026-12-22'" in action.command
    assert action.risk == RiskLevel.SAFE and action.undo_command is None
    for verb in ("Set-ItemProperty", "Remove-ItemProperty", "New-Item"):
        assert verb not in action.command


def _cim_stub(tpm="throw", disks=None, ram_gb=16, cpu="Intel(R) Core(TM) i7-8550U CPU @ 1.80GHz"):
    disks = disks if disks is not None else "[pscustomobject]@{ IsBoot = $true; PartitionStyle = 2; Size = 512GB }"
    tpm_body = "throw 'denied'" if tpm == "throw" else tpm
    return (
        "function Get-CimInstance { [CmdletBinding()] param([string] $Namespace, [string] $ClassName) "
        "switch ($ClassName) { "
        f"'Win32_Tpm' {{ {tpm_body} }} "
        f"'MSFT_Disk' {{ @({disks}) }} "
        f"'Win32_ComputerSystem' {{ [pscustomobject]@{{ TotalPhysicalMemory = [int64]({ram_gb} * 1GB) }} }} "
        f"'Win32_Processor' {{ [pscustomobject]@{{ Name = '{cpu}' }} }} "
        "} }"
    )


GOOD_TPM = "[pscustomobject]@{ SpecVersion = '2.0, 0, 1.59'; IsEnabled_InitialValue = $true }"


def _ready(build=19045, sb=True, **cim):
    tables = {CV_KEY: {"CurrentBuildNumber": str(build)}}
    if sb is not None:
        tables[SB_KEY] = {"UEFISecureBootEnabled": 1 if sb else 0}
    result = run_ps(_action("win11_upgrade_readiness").command,
                    [registry_stub(tables), _cim_stub(**cim)], names=("Get-ItemProperty", "Get-CimInstance"))
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_m01_readiness_is_a_read_only_safe_report():
    action = _action("win11_upgrade_readiness")
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None
    for verb in ("Set-", "Remove-", "New-Item", "Get-Tpm", "Confirm-SecureBootUEFI", "Get-Disk", "Get-Partition"):
        assert verb not in action.command, verb


def test_m01_readiness_good_pc_is_likely_ready():
    out = _ready(tpm=GOOD_TPM)
    assert "[FAIL]" not in out and "[UNKNOWN]" not in out
    assert out.count("[PASS]") == 7
    assert "VERDICT: LIKELY READY" in out


def test_m01_readiness_lists_every_failed_requirement():
    old_disk = "[pscustomobject]@{ IsBoot = $true; PartitionStyle = 1; Size = 32GB }"
    out = _ready(sb=None, tpm="$null", disks=old_disk, ram_gb=2, cpu="Intel(R) Core(TM) i5-6200U CPU @ 2.30GHz")
    for part in ("[FAIL] TPM 2.0: no TPM found", "[FAIL] UEFI firmware", "[FAIL] Secure Boot",
                 "[FAIL] System disk partition style: MBR", "[FAIL] System disk size: 32 GB",
                 "[FAIL] RAM: 2 GB", "[FAIL] CPU generation (heuristic)"):
        assert part in out, part
    assert "VERDICT: NOT READY - 7 requirement(s) failed" in out


def test_m01_readiness_old_tpm_and_secure_boot_off_but_capable():
    out = _ready(sb=False, tpm="[pscustomobject]@{ SpecVersion = '1.2, 2, 3'; IsEnabled_InitialValue = $true }")
    assert "[FAIL] TPM 2.0: the TPM reports spec 1.2" in out
    assert "[PASS] Secure Boot: capable, currently switched off" in out


def test_m01_readiness_unreadable_tpm_is_unknown_not_fail():
    out = _ready()  # the stub throws on Win32_Tpm like a non-elevated session
    assert "[UNKNOWN] TPM 2.0" in out and "[FAIL]" not in out
    assert "VERDICT: INCOMPLETE" in out


def test_m01_readiness_does_not_apply_on_windows_11():
    assert "already runs Windows 11" in _ready(build=26200)


@pytest.mark.parametrize("cpu,verdict", [
    ("Intel(R) Core(TM) i7-8550U CPU @ 1.80GHz", "PASS"),
    ("Intel(R) Core(TM) i7-7700 CPU @ 3.60GHz", "FAIL"),
    ("11th Gen Intel(R) Core(TM) i7-1165G7 @ 2.80GHz", "PASS"),
    ("Intel(R) Core(TM) i5-1235U", "PASS"),
    ("12th Gen Intel(R) Core(TM) i5-12400", "PASS"),
    ("Intel(R) Core(TM) i7-920 CPU @ 2.67GHz", "FAIL"),
    ("Intel(R) Core(TM) Ultra 7 155H", "PASS"),
    ("AMD Ryzen 5 3600 6-Core Processor", "PASS"),
    ("AMD Ryzen 5 PRO 4650U with Radeon Graphics", "PASS"),
    ("AMD Ryzen 7 1700 Eight-Core Processor", "FAIL"),
    ("Intel(R) Celeron(R) N3350 CPU @ 1.10GHz", "UNKNOWN"),
])
def test_m01_readiness_cpu_generation_heuristic(cpu, verdict):
    line = [l for l in _ready(tpm=GOOD_TPM, cpu=cpu).splitlines() if "CPU generation" in l][0]
    assert line.startswith(f"[{verdict}]"), line


# --- M9: per-user parts read the signed-in user's hive and profile -------------

CLIENT_HIVE = "Registry::HKEY_USERS\\S-1-5-21-1111-2222-3333-1002"


def test_m01_installed_software_reads_the_signed_in_users_uninstall_key():
    stub = ("function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] [string[]] $Path) "
            "foreach ($p in $Path) { [Console]::Out.WriteLine('STUB ' + $p) } }")
    result = run_ps(f"$__pfUserHive = '{CLIENT_HIVE}'; " + _action("installed_software").command, [stub])
    assert result.returncode == 0, result.stderr
    assert f"User hive read: {CLIENT_HIVE}" in result.stdout
    assert f"STUB {CLIENT_HIVE}\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*" in result.stdout
    assert "HKCU" not in result.stdout


def test_m01_full_snapshot_reads_the_signed_in_users_run_key_and_startup_folder():
    command = _action("full_system_snapshot_report").command
    assert "HKCU:\\" not in command and "$env:APPDATA" not in command
    assert "($uh + '\\Software\\Microsoft\\Windows\\CurrentVersion\\Run')" in command
    assert "$pfProf\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup" in command
    assert "Write-Output ('User hive read: ' + $uh + '; profile read: ' + $pfProf)" in command


# --- recent_hotfixes: an empty history is not an error (QueryHistory(0, 0) throws 0x80240007)

def _hotfix_stub(count: int, throw: bool = False) -> str:
    query = "throw [Runtime.InteropServices.COMException]::new('x', -2145124345)" if throw else "@()"
    return (
        "function New-Object { [CmdletBinding()] param($ComObject) $s = [pscustomobject]@{}; "
        "$s | Add-Member ScriptMethod CreateUpdateSearcher { $o = [pscustomobject]@{}; "
        f"$o | Add-Member ScriptMethod GetTotalHistoryCount {{ {count} }}; "
        "$o | Add-Member ScriptMethod QueryHistory { param($a, $b) [Console]::Out.WriteLine('STUB QueryHistory ' + $a + ',' + $b); "
        f"{query} }}; $o }}; $s }}"
    )


def test_m01_recent_hotfixes_with_no_history_never_queries():
    result = run_ps(_action("recent_hotfixes").command, [_hotfix_stub(0)], names=("New-Object",))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No update history on this PC." in result.stdout
    assert "STUB QueryHistory" not in result.stdout


def test_m01_recent_hotfixes_reports_a_query_failure_without_failing():
    result = run_ps(_action("recent_hotfixes").command, [_hotfix_stub(5, throw=True)], names=("New-Object",))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STUB QueryHistory 0,5" in result.stdout
    assert "HRESULT 0x80240007" in result.stdout


# --- lang_keyboard_layouts_report (wave 3 WP4, action 25) ------------------------------

USERS_CALL = "[Microsoft.Win32.Registry]::Users.OpenSubKey("


def _keyboards(user, logon, acp="1250", user_sub=None):
    """user/logon: Preload values {"1": "0000041b"}; the sign-in screen's
    HKEY_USERS\\.DEFAULT is read with .NET, swapped here for a stub."""
    def table(values):
        return "@{ " + "; ".join(f"'{k}' = '{v}'" for k, v in values.items()) + " }"
    command = _action("lang_keyboard_layouts_report").command
    assert USERS_CALL in command
    command = command.replace(USERS_CALL, "(Pf-Users).OpenSubKey(")
    stubs = [
        "$global:PfKeys = @{ 'HKCU:\\Keyboard Layout\\Preload' = " + table(user)
        + "; 'HKCU:\\Keyboard Layout\\Substitutes' = " + table(user_sub or {})
        + "; '.DEFAULT\\Keyboard Layout\\Preload' = " + table(logon)
        + "; 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Nls\\CodePage' = @{ 'ACP' = '" + acp + "' }"
        + "; 'HKCU:\\Control Panel\\International' = @{ 'LocaleName' = 'sk-SK' } }",
        "function Pf-Key($p) { $v = $global:PfKeys[$p]; if ($null -eq $v) { return }; $o = [pscustomobject]@{ V = $v }; "
        "$o | Add-Member ScriptMethod GetValueNames { [string[]]@($this.V.Keys) }; "
        "$o | Add-Member ScriptMethod GetValue { param($n, $d) if ($this.V.ContainsKey($n)) { $this.V[$n] } else { $d } }; "
        "$o | Add-Member ScriptMethod Close { }; $o }",
        "function Get-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) Pf-Key ([string]$LiteralPath) }",
        "function Pf-Users { $o = [pscustomobject]@{}; $o | Add-Member ScriptMethod OpenSubKey { param($p) Pf-Key $p }; $o }",
        "function Get-WinSystemLocale { [CmdletBinding()] param() [pscustomobject]@{ Name = 'sk-SK' } }",
    ]
    result = run_ps(command, stubs, names=("Get-Item", "Get-WinSystemLocale"))
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_m01_keyboard_report_maps_the_sk_cz_layout_ids():
    out = _keyboards({"1": "0000041b", "2": "0001041b", "3": "00000405", "4": "00010405"}, {"1": "0000041b"})
    for line in ("0000041B Slovak", "0001041B Slovak (QWERTY)", "00000405 Czech", "00010405 Czech (QWERTY)"):
        assert "  " + line + "\n" in out.replace("\r\n", "\n"), (line, out)
    assert "WARN" not in out and "INFO" not in out
    assert "ANSI code page: 1250" in out


def test_m01_keyboard_report_applies_substitutes():
    out = _keyboards({"1": "d001041b"}, {"1": "0001041b"}, user_sub={"d001041b": "0001041b"})
    assert "0001041B Slovak (QWERTY)" in out and "WARN" not in out


def test_m01_keyboard_report_flags_sign_in_screen_us_layout_and_utf8():
    out = _keyboards({"1": "0000041b", "2": "00000409"}, {"1": "00000409"}, acp="65001")
    assert "WARN: the sign-in screen starts with US but the user types with Slovak" in out
    assert "INFO: the US layout is installed next to another one" in out
    assert "WARN: the system code page is 65001" in out


def test_m01_keyboard_report_is_read_only():
    command = _action("lang_keyboard_layouts_report").command
    for verb in ("Set-", "New-Item", "Remove-", "Set-WinSystemLocale", "Set-WinUserLanguageList"):
        assert verb not in command, verb

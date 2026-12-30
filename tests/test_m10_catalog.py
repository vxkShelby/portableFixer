import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix import items
from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m10_drivers" / "actions.yaml"


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _run(script: str, stubs: str, names) -> subprocess.CompletedProcess:
    guard = ("foreach ($n in " + ", ".join(f"'{n}'" for n in names) + ") { "
             "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') { exit 97 } }; ")
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + stubs + guard + script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != 97, "a system call was not stubbed - refusing to run the real one"
    return result


# Two offered drivers: a newer GPU driver and a Wi-Fi driver older than the installed one.
GPU_ID = "11111111-2222-3333-4444-555555555555"
WIFI_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
WUA_STUBS = (
    "function Pf-Upd($id, $title, $date, $hw) { $u = [pscustomobject]@{ Title = $title; Identity = [pscustomobject]@{ UpdateID = $id }; "
    "DriverVerDate = [DateTime]$date; DriverHardwareID = $hw; DriverProvider = 'Contoso'; DriverClass = 'Display'; EulaAccepted = $false }; "
    "$u | Add-Member ScriptMethod AcceptEula { $global:CALLS += ('eula ' + $this.Title) }; $u }; "
    f"$global:UPD = @((Pf-Upd '{GPU_ID}' 'Contoso - Display - 31.0.1' '2026-11-01' 'PCI\\VEN_8086&DEV_46A6'), "
    f"(Pf-Upd '{WIFI_ID}' 'Contoso - Net - 22.1.0' '2024-01-01' 'PCI\\VEN_8086&DEV_51F0')); $global:CALLS = @(); "
    "function New-Object { param([Parameter(Position=0)] [string] $TypeName, [string] $ComObject) "
    "if ($TypeName) { return [object]::new() }; "
    "if ($ComObject -eq 'Microsoft.Update.UpdateColl') { $c = [pscustomobject]@{ L = [System.Collections.ArrayList]::new() }; "
    "$c | Add-Member ScriptProperty Count { $this.L.Count }; "
    "$c | Add-Member ScriptMethod Add { param($x) $this.L.Add($x) }; $c | Add-Member ScriptMethod Item { param($i) $this.L[$i] }; return $c }; "
    "$q = [pscustomobject]@{}; $q | Add-Member ScriptMethod BeginSearch { param($c, $cb, $st) $global:CALLS += 'beginsearch'; [pscustomobject]@{ IsCompleted = $true } }; "
    "$q | Add-Member ScriptMethod EndSearch { param($j) [pscustomobject]@{ Updates = $global:UPD } }; "
    "$q | Add-Member ScriptMethod Search { param($c) [pscustomobject]@{ Updates = $global:UPD } }; "
    "$dl = [pscustomobject]@{ Updates = $null }; $dl | Add-Member ScriptMethod Download { $global:CALLS += ('download ' + $this.Updates.Count) }; "
    "$in = [pscustomobject]@{ Updates = $null }; $in | Add-Member ScriptMethod Install { $global:CALLS += ('install ' + (@($this.Updates.L | ForEach-Object { $_.Title }) -join '|')); "
    "$r = [pscustomobject]@{ ResultCode = 2; RebootRequired = $true }; $r | Add-Member ScriptMethod GetUpdateResult { param($i) [pscustomobject]@{ ResultCode = 2 } }; $r }; "
    "$s = [pscustomobject]@{ Q = $q; D = $dl; I = $in }; $s | Add-Member ScriptMethod CreateUpdateSearcher { $this.Q }; "
    "$s | Add-Member ScriptMethod CreateUpdateDownloader { $this.D }; $s | Add-Member ScriptMethod CreateUpdateInstaller { $this.I }; $s }; "
    "function Get-CimInstance { [CmdletBinding()] param([string] $ClassName) "
    "if ($ClassName -eq 'Win32_PnPSignedDriver') { @([pscustomobject]@{ DeviceID = 'DEV1'; DriverVersion = '30.0.1'; DriverDate = '20250101000000.000000-000'; InfName = 'oem3.inf'; DeviceName = 'Intel Graphics' }, "
    "[pscustomobject]@{ DeviceID = 'DEV2'; DriverVersion = '23.5.0'; DriverDate = '20250601000000.000000-000'; InfName = 'netwtw08.inf'; DeviceName = 'Intel Wi-Fi' }) } "
    "else { @([pscustomobject]@{ DeviceID = 'DEV1'; HardwareID = @('PCI\\VEN_8086&DEV_46A6&SUBSYS_1'); CompatibleID = @('PCI\\VEN_8086&DEV_46A6') }, "
    "[pscustomobject]@{ DeviceID = 'DEV2'; HardwareID = @('PCI\\VEN_8086&DEV_51F0'); CompatibleID = @() }) } }; "
)
WUA_NAMES = ("New-Object", "Get-CimInstance")


def test_m10_install_updates_lists_offered_next_to_installed_and_flags_older_offers():
    result = _run(_action("drv_install_updates").items_command, WUA_STUBS, WUA_NAMES)
    assert result.returncode == 0, result.stdout + result.stderr
    found = {i.id: i for i in items.parse_items(result.stdout.splitlines())}
    assert set(found) == {GPU_ID, WIFI_ID}
    gpu, wifi = found[GPU_ID], found[WIFI_ID]
    assert gpu.label == "Contoso - Display - 31.0.1"
    assert "Offered: driver date 2026-11-01" in gpu.detail
    assert "Installed: version 30.0.1, driver date 2025-01-01, Intel Graphics" in gpu.detail
    assert "OLDER" not in gpu.detail and gpu.risk_hint == "MODERATE"
    assert "Installed: version 23.5.0, driver date 2025-06-01" in wifi.detail
    assert "OLDER than the installed driver" in wifi.detail and wifi.risk_hint == "DESTRUCTIVE"


def _install(tmp_path, *ids, pnputil_exit=0, extra="", base=WUA_STUBS):
    """drv_install_updates.command against the stubs; returns the result and the calls made."""
    stubs = (base + f"$env:ProgramData = '{tmp_path}'; "
             "function pnputil { $global:CALLS += ('export ' + $args[1]); "
             f"'Pristup odmietnuty.'; $global:LASTEXITCODE = {pnputil_exit} }}; " + extra)
    picked = ", ".join(f"'{i}'" for i in ids)
    # A trap-like finally: the CALLS line must be printed also when the command exits 1.
    script = f"$__pfItems = @({picked}); try {{ " + _action("drv_install_updates").command + \
             " } finally { Write-Output ('CALLS=' + ($global:CALLS -join ';')) }"
    result = _run(script, stubs, WUA_NAMES + ("pnputil",))
    calls = result.stdout.split("CALLS=")[1].strip()
    return result, calls.split(";") if calls else []


def test_m10_install_updates_backs_up_the_third_party_driver_then_installs_only_the_pick(tmp_path):
    result, calls = _install(tmp_path, GPU_ID)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Picked: Contoso - Display - 31.0.1" in result.stdout and "Contoso - Net" not in result.stdout
    assert calls == ["export oem3.inf", "eula Contoso - Display - 31.0.1", "download 1",
                     "install Contoso - Display - 31.0.1"]
    (dest,) = (tmp_path / "PortableFix").iterdir()
    # Never DriverBackup_*: drv_restore_backup takes the newest of those, and this one is partial.
    assert dest.name.startswith("PreUpdateDriverBackup_") and (dest / "oem3").is_dir()
    assert f"saved to: {dest}" in result.stdout and "Roll Back Driver" in result.stdout
    assert "A reboot is required" in result.stdout


def test_m10_install_updates_succeeded_with_errors_is_a_failure(tmp_path):
    stubs = WUA_STUBS.replace("ResultCode = 2; RebootRequired", "ResultCode = 3; RebootRequired")
    assert stubs != WUA_STUBS
    result, _calls = _install(tmp_path, GPU_ID, base=stubs)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Install result code: 3" in result.stdout


def test_m10_install_updates_exports_nothing_for_an_inbox_driver(tmp_path):
    result, calls = _install(tmp_path, WIFI_ID)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [c for c in calls if c.startswith("export")]
    assert not (tmp_path / "PortableFix").exists()
    assert "No third-party driver to back up" in result.stdout


def test_m10_install_updates_skips_the_update_whose_export_failed(tmp_path):
    result, calls = _install(tmp_path, GPU_ID, WIFI_ID, pnputil_exit=5)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "NOT installed: Contoso - Display - 31.0.1" in result.stdout
    assert calls == ["export oem3.inf", "eula Contoso - Net - 22.1.0", "download 1", "install Contoso - Net - 22.1.0"]
    assert "saved to:" not in result.stdout


@pytest.mark.parametrize("extra", [
    "$global:UPD[0].DriverHardwareID = 'PCI\\VEN_FFFF'; ",  # no such device
    "function Get-CimInstance { [CmdletBinding()] param($ClassName) throw 'CIM' }; ",
])
def test_m10_install_updates_installs_nothing_when_the_current_driver_is_unknown(tmp_path, extra):
    result, calls = _install(tmp_path, GPU_ID, extra=extra)
    assert result.returncode == 1, result.stdout + result.stderr
    assert calls == []


def test_m10_install_updates_backs_up_every_device_of_every_driver_entry(tmp_path):
    # One update, two hardware ids (WindowsDriverUpdateEntries): both current drivers are exported.
    extra = ("$global:UPD[0] | Add-Member NoteProperty WindowsDriverUpdateEntries "
             "@([pscustomobject]@{ DriverHardwareID = 'pci\\ven_8086&dev_51f0' }); "
             "$global:OLDCIM = ${function:Get-CimInstance}; "
             "function Get-CimInstance { [CmdletBinding()] param($ClassName) & $global:OLDCIM $ClassName | "
             "ForEach-Object { if ($_.DeviceID -eq 'DEV2' -and $_.InfName) { $_.InfName = 'oem7.inf' }; $_ } }; ")
    result, calls = _install(tmp_path, GPU_ID, extra=extra)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[:2] == ["export oem3.inf", "export oem7.inf"]


def test_m10_install_updates_refuses_when_no_picked_update_is_offered(tmp_path):
    result, calls = _install(tmp_path, "99999999-0000-0000-0000-000000000000")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "nothing was installed" in result.stdout and calls == []


def test_m10_install_updates_is_an_items_action_with_preview_and_long_timeout():
    action = _action("drv_install_updates")
    assert action.items_command and action.preview_command
    assert "$__pfItems" in action.command and "$__pfItems" in action.preview_command
    assert "Back up all drivers" in action.preview_command
    assert action.inactivity_timeout_sec >= 1800
    # The list search heartbeats: the items list has a fixed 120 s inactivity limit.
    assert "BeginSearch" in action.items_command and "Write-Output ('Searching" in action.items_command


@pytest.mark.parametrize("code, ok, text", [
    (0, True, ""), (3010, True, "restart required"), (259, True, "No device was changed"), (1, False, "failed"),
])
def test_m15_restore_backup_counts_pnputil_reboot_and_nothing_to_do_as_success(tmp_path, code, ok, text):
    (tmp_path / "PortableFix" / "DriverBackup_20260101_000000").mkdir(parents=True)
    stubs = (f"$env:ProgramData = '{tmp_path}'; "
             f"function pnputil {{ $global:LASTEXITCODE = {code} }}; ")
    result = _run(_action("drv_restore_backup").command, stubs, ("pnputil",))
    assert (result.returncode == 0) is ok, result.stdout + result.stderr
    assert text in result.stdout
    # pnputil never forces a lower-ranked driver onto a device, so a success code
    # does not mean a newer driver is gone.
    assert ("Roll Back Driver" in result.stdout) is ok


def test_m1_driver_backup_and_restore_declare_long_timeouts():
    for aid in ("drv_export_backup", "drv_restore_backup"):
        assert _action(aid).inactivity_timeout_sec >= 1800, aid


def test_m10_catalog_loads_12_actions_in_driver_updates_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m10_drivers"
    assert module.category == ModuleCategory.DRIVER_UPDATES
    assert len(module.actions) == 12


def test_m10_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "drv_problem_devices",
        "drv_third_party_list",
        "drv_export_backup",
        "drv_stale_report",
        "drv_duplicate_packages_report",
        "drv_unsigned_report",
        "drv_network_adapter_versions",
        "drv_gpu_info",
        "drv_gpu_tdr_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {"drv_restore_backup", "drv_restart_problem_devices"}
    assert set(by_risk[RiskLevel.REQUIRES_REBOOT]) == {"drv_install_updates"}
    assert RiskLevel.DESTRUCTIVE not in by_risk


def test_m10_catalog_no_undo_commands():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.undo_command is None


def test_m10_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "drv_problem_devices",
        "drv_third_party_list",
        "drv_export_backup",
        "drv_stale_report",
        "drv_restore_backup",
        "drv_duplicate_packages_report",
        "drv_unsigned_report",
        "drv_install_updates",
        "drv_restart_problem_devices",
        "drv_network_adapter_versions",
        "drv_gpu_info",
        "drv_gpu_tdr_report",
    }


def test_m10_catalog_install_updates_uses_windows_update_agent_api():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_install_updates")
    assert action.risk == RiskLevel.REQUIRES_REBOOT
    assert "Microsoft.Update.Session" in action.command
    assert "Type='Driver'" in action.command
    assert "exit 1" in action.command


def test_m10_catalog_duplicate_packages_report_is_report_only():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_duplicate_packages_report")
    assert action.risk == RiskLevel.SAFE
    # The command only ever prints "pnputil /delete-driver ..." as advice for
    # the user to run themselves - it must never invoke it.
    assert "& pnputil /delete-driver" not in action.command
    assert "Remove-Item" not in action.command
    assert "pnputil /delete-driver" in action.description_en
    assert "pnputil /delete-driver" in action.description_sk


def test_m10_catalog_duplicate_packages_report_parses_by_position_not_english_labels():
    # pnputil's field labels (Published Name/Original Name) are localized to
    # the OS display language - matching against the English label text
    # would silently find zero duplicates on a non-English Windows install.
    # The command must instead rely on the fixed line position within each
    # per-driver block, which pnputil emits in the same order regardless of
    # display language.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_duplicate_packages_report")
    assert "Original Name" not in action.command
    assert "Published Name" not in action.command
    assert "$lines[1]" in action.command


def test_m10_catalog_restore_backup_uses_export_backup_folder_naming():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_restore_backup")
    assert "DriverBackup_" in action.command
    assert action.undo_command is None


def test_m10_catalog_driver_backup_locks_down_its_output_folder():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_export_backup")
    # The central prelude (backup_acl.HARDEN_PS) locks the folder to
    # SYSTEM/Administrators; no per-action icacls re-grants the invoking user.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    assert "icacls" not in action.command and "$env:USERNAME" not in action.command
    assert build_execution_plan(action.command, dry_run=False).argv[-1].startswith(HARDEN_PS)


def test_m10_catalog_driver_backup_exit_code_reflects_actual_result():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_export_backup")
    assert "exit 1" in action.command
    assert "exit 0" in action.command


def test_m10_catalog_only_restore_backup_excludes_from_select_all():
    # drv_restore_backup overwrites installed drivers with whatever is in the
    # last backup - it must never fire as a side effect of "select all" for
    # the Driver Updates category, only when the user checks it deliberately.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        expected = action.id == "drv_restore_backup"
        assert action.exclude_from_select_all is expected, action.id


def test_m10_catalog_restart_problem_devices_skips_intentionally_disabled_and_storage():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    action = by_id["drv_restart_problem_devices"]
    assert action.risk == RiskLevel.MODERATE
    command = action.command
    # Restart via pnputil, never a Disable/Enable cycle that could leave a
    # device disabled if re-enabling fails.
    assert "pnputil /restart-device" in command
    assert "Disable-PnpDevice" not in command
    assert "pnputil /scan-devices" in command
    assert "-Status ERROR" in command
    # Code 22/29 = disabled on purpose (user/firmware) - must stay disabled.
    assert "$code -ne 22" in command and "$code -ne 29" in command
    for cls in ("'DiskDrive'", "'HDC'", "'SCSIAdapter'", "'System'"):
        assert cls in command, cls
    # /restart-device only exists from Windows 10 2004 (build 19041).
    assert "19041" in command
    assert "exit 1" in command


def test_m10_catalog_problem_devices_recommends_restart_action():
    # Research G02: a PFJSON finding carries the fix (tests/test_findings_catalog.py).
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "fix = @('drv_restart_problem_devices')" in by_id["drv_problem_devices"].command


def test_m10_catalog_gpu_info_reads_real_vram_and_flags_basic_display_adapter():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    action = by_id["drv_gpu_info"]
    assert "Win32_VideoController" in action.command
    # AdapterRAM is a uint32 capped at 4 GB - real VRAM comes from the registry.
    assert "HardwareInformation.qwMemorySize" in action.command
    keyword = "Microsoft Basic Display Adapter is active"
    assert keyword in action.command
    assert "fix = @('drv_install_updates')" in action.command


def test_m10_catalog_network_adapter_versions_lists_physical_adapters_only():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    command = by_id["drv_network_adapter_versions"].command
    assert "Get-NetAdapter -Physical" in command
    for column in ("DriverVersion", "DriverDate", "DriverProvider"):
        assert column in command, column


def test_m10_catalog_driver_backup_counts_exported_folders_not_localized_labels():
    # pnputil's "Total driver packages:" / "Exported driver packages:" labels
    # are localized, so on non-English Windows the old summary line came out
    # empty. pnputil /export-driver writes one subfolder per package - count
    # those instead.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "drv_export_backup")
    assert "Total driver packages" not in action.command
    assert "Select-String" not in action.command
    assert "@(Get-ChildItem -LiteralPath $dest -Directory).Count" in action.command


# --- Wave 3 WP3: drv_gpu_tdr_report ------------------------------------------------

TDR_ID = "drv_gpu_tdr_report"
TDR_NO_EVENTS = ("$PSCmdlet.ThrowTerminatingError([System.Management.Automation.ErrorRecord]::new("
                 "[System.Exception]::new('Nenašli sa žiadne udalosti.'), 'NoMatchingEventsFound', 'ObjectNotFound', $null)); ")


def _run_tdr(days_ago=(), log_error=False, dumps=0):
    if log_error:
        events = "throw [System.UnauthorizedAccessException]::new('Prístup bol odmietnutý.')"
    elif days_ago:
        events = "@(" + ", ".join(
            f"[pscustomobject]@{{ Id = 4101; TimeCreated = (Get-Date).AddDays(-{d}); Properties = @([pscustomobject]@{{ Value = 'nvlddmkm' }}) }}"
            for d in days_ago) + ")"
    else:
        events = TDR_NO_EVENTS
    stubs = (
        f"function Get-WinEvent {{ [CmdletBinding()] param($FilterHashtable) {events} }}; "
        "function Get-ChildItem { [CmdletBinding()] param($LiteralPath, $Filter, [switch]$File) "
        f"1..{dumps} | Where-Object {{ $_ -gt 0 }} | ForEach-Object {{ [pscustomobject]@{{ LastWriteTime = (Get-Date).AddDays(-$_) }} }} }}; "
        "function Get-CimInstance { [CmdletBinding()] param($ClassName) "
        "[pscustomobject]@{ Name = 'Contoso RTX 4060'; DriverVersion = '32.0.15.6094'; DriverDate = [datetime]'2026-10-01' } }; "
    )
    return _run(_action(TDR_ID).command, stubs, ["Get-WinEvent", "Get-ChildItem", "Get-CimInstance"])


def _tdr_verdict(stdout):
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_tdr_empty_log_is_ok():
    result = _run_tdr()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "event 4101) in the last 90 days: 0 ---" in result.stdout
    assert "Contoso RTX 4060: version 32.0.15.6094, driver date 2026-10-01" in result.stdout
    assert _tdr_verdict(result.stdout).startswith("VERDICT: OK")


def test_tdr_resets_are_counted_per_driver_with_a_verdict():
    result = _run_tdr(days_ago=(60, 10, 2), dumps=2)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Driver nvlddmkm: 3 reset(s)" in result.stdout
    assert "WATCHDOG: 2, newest" in result.stdout
    verdict = _tdr_verdict(result.stdout)
    assert verdict.startswith("VERDICT: ATTENTION - 3 graphics driver reset(s) since")
    assert "2 in the last 30 days" in verdict


def test_tdr_unreadable_log_exits_one():
    result = _run_tdr(log_error=True)
    assert result.returncode == 1
    assert "The System event log could not be read" in result.stdout

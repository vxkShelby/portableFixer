import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m06_network" / "actions.yaml"


def test_m06_catalog_loads_21_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m06_network"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 21


def test_m06_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert len(by_risk[RiskLevel.SAFE]) == 8
    assert len(by_risk[RiskLevel.MODERATE]) == 10
    assert len(by_risk[RiskLevel.REQUIRES_REBOOT]) == 3
    assert RiskLevel.DESTRUCTIVE not in by_risk


def test_m06_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "net_adapter_status",
        "net_ip_config_report",
        "net_wifi_diagnostics",
        "net_wifi_history_report",
        "net_lan_inspector",
        "net_flush_dns",
        "net_hosts_reset",
        "net_disable_multimedia_throttling",
        "net_tcp_latency_tuning",
        "net_dns_reset_automatic",
        "net_dhcp_renew",
        "net_winsock_reset",
        "net_tcpip_reset",
        "net_firewall_reset",
        "net_print_spooler_reset",
        "net_adapter_power_disable",
        "net_set_public_dns",
        "net_time_sync_repair",
        "net_dns_client_restart",
        "net_dns_cache_report",
        "net_smb_client_block_events_report",
    }


def test_m06_catalog_undo_commands_on_hosts_reset_and_firewall_reset():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for undoable in (
        "net_hosts_reset",
        "net_firewall_reset",
        "net_adapter_power_disable",
        "net_set_public_dns",
        "net_disable_multimedia_throttling",
        "net_tcp_latency_tuning",
        "net_dns_reset_automatic",
        "net_time_sync_repair",
    ):
        assert by_id[undoable].undo_command is not None, undoable
    for action_id in (
        "net_adapter_status",
        "net_ip_config_report",
        "net_wifi_diagnostics",
        "net_wifi_history_report",
        "net_lan_inspector",
        "net_flush_dns",
        "net_dhcp_renew",
        "net_winsock_reset",
        "net_tcpip_reset",
        "net_print_spooler_reset",
        "net_dns_client_restart",
    ):
        assert by_id[action_id].undo_command is None, action_id


def test_m06_catalog_every_start_type_change_has_an_undo():
    # Set-Service -StartupType survives reboots; a MODERATE action that flips
    # it (W32Time is Manual/trigger-start by design on workgroup PCs) must be
    # able to put it back.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        if "Set-Service" in action.command and "-StartupType" in action.command:
            assert action.undo_command and "-StartupType" in action.undo_command, action.id


def test_m06_catalog_new_service_repair_actions_verify_the_restart_worked():
    # Stop-Service/Start-Service silently no-op without administrator - both
    # new actions must check the service's actual status afterward rather
    # than claim success on a no-op (same pattern already required of
    # net_set_public_dns and m09's tune_pause_background_services).
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("net_time_sync_repair", "net_dns_client_restart"):
        action = by_id[action_id]
        assert action.risk == RiskLevel.MODERATE
        assert "exit 1" in action.command


BACKUP_PREFIXES = {
    "net_hosts_reset": "hosts_backup_",
    "net_disable_multimedia_throttling": "network_throttle_backup_",
    "net_tcp_latency_tuning": "tcp_latency_backup_",
    "net_dns_reset_automatic": "dns_reset_backup_",
    "net_firewall_reset": "firewall_backup_",
    "net_adapter_power_disable": "adapter_power_backup_",
    "net_set_public_dns": "public_dns_backup_",
    "net_time_sync_repair": "time_sync_backup_",
}


def test_m06_catalog_every_undo_uses_its_own_runs_timestamped_backup():
    # Review M6: a fixed-name backup was either written once (stale on a
    # later visit, missing adapters changed later) or overwritten each run
    # (a repeat run saved the already-changed state). Now: one file per run,
    # undo takes the newest unused one and renames it restored_*.
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    assert {a for a, act in by_id.items() if act.undo_command} == set(BACKUP_PREFIXES)
    for action_id, prefix in BACKUP_PREFIXES.items():
        action = by_id[action_id]
        assert f"('{prefix}' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')" in action.command, action_id
        assert f"-like '{prefix}*" in action.undo_command, action_id
        assert "Sort-Object Name -Descending" in action.undo_command, action_id
        assert "('restored_' + $f.Name)" in action.undo_command, action_id
        for text in (action.command, action.undo_command):
            assert "$env:ProgramData\\PortableFix" in text, action_id
            assert "if (-not (Test-Path $bk))" not in text, action_id


def test_m06_catalog_stack_resets_stop_the_batch_for_their_restart():
    # Review M16: later network actions in the same batch ran on a half-reset stack.
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for action_id in ("net_winsock_reset", "net_tcpip_reset"):
        assert by_id[action_id].risk == RiskLevel.REQUIRES_REBOOT
        assert by_id[action_id].restart_before_next is True, action_id


def test_m06_catalog_tcp_latency_tuning_targets_only_active_adapters():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "net_tcp_latency_tuning")
    assert action.risk == RiskLevel.REQUIRES_REBOOT
    assert "-eq 'Up'" in action.command
    # Ignored since Vista (dynamic port range) - must not be sold as a tweak.
    for dead in ("MaxUserPort", "TcpTimedWaitDelay"):
        for text in (action.command, action.undo_command, action.label_sk, action.label_en,
                     action.description_sk, action.description_en):
            assert dead not in text, dead


def test_m06_catalog_lan_inspector_has_an_inactivity_timeout():
    # It probes a handful of router ports over the network (300ms timeout
    # each) on top of the ARP/DNS lookups - more headroom than the default
    # in case DNS reverse-lookup hangs on an unresponsive local resolver.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "net_lan_inspector")
    assert action.risk == RiskLevel.SAFE
    assert action.inactivity_timeout_sec == 60


def test_m06_catalog_set_public_dns_verifies_it_actually_applied():
    # Set-DnsClientServerAddress silently no-ops without administrator (a CIM
    # permission error printed to the error stream, not a thrown exception
    # by default) - the command must use -EA Stop + try/catch per adapter and
    # only report success for adapters where it actually worked.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "net_set_public_dns")
    assert action.risk == RiskLevel.MODERATE
    assert "-EA Stop" in action.command
    assert "exit 1" in action.command
    assert "-EA Stop" in action.undo_command
    assert "throw 'see the message above'" in action.undo_command


def test_m06_catalog_print_spooler_reset_restart_failure_exits_non_zero():
    # "FAILED" in the output alone still exited 0 - the report/history said
    # success while the Print Spooler stayed stopped.
    module = load_module(CATALOG_PATH)
    command = next(a for a in module.actions if a.id == "net_print_spooler_reset").command
    failed = command.index("'FAILED'")
    assert "$startErrs" in command[command.rindex("if (", 0, failed):failed]
    assert "exit 1" in command[failed:command.index("}", failed)]


# --- behavioural runs against stubbed cmdlets ---------------------------------
#
# The commands run below in Windows PowerShell with every cmdlet or tool they
# touch shadowed by a function (functions win command lookup); the script
# exits 97 unless each name really resolves to its stub, so a test run never
# changes the host's registry, services, DNS or firewall. The registry stub
# keeps its values in a hashtable and converts a DWord the way the provider
# does ([int32]), so a value that does not fit fails exactly like on 5.1.

STUB_GUARD_EXIT = 97
THROTTLE_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Multimedia\\SystemProfile"
TCPIP_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters"
IFACE_GUID = "{a1b2c3d4-0000-4000-8000-000000000001}"
IFACE_KEY = TCPIP_KEY + "\\Interfaces\\" + IFACE_GUID


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ps_value(value) -> str:
    if value is None:
        return "$null"
    if isinstance(value, bool):
        return "$true" if value else "$false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "@(" + ", ".join(_ps_value(v) for v in value) + ")"
    return _ps_quote(str(value))


def _ps_object(row: dict) -> str:
    return "[pscustomobject]@{ " + "; ".join(f"{k} = {_ps_value(v)}" for k, v in row.items()) + " }"


def _registry_stub(registry: dict, reg_file: Path) -> str:
    table = "@{ " + "; ".join(
        f"{_ps_quote(key)} = @{{ " + "; ".join(f"{_ps_quote(n)} = {_ps_value(v)}" for n, v in values.items()) + " }"
        for key, values in registry.items()
    ) + " }"
    return (
        f"$global:PfReg = {table}; $global:PfRegFile = {_ps_quote(str(reg_file))}; "
        "function Save-PfReg { ConvertTo-Json -InputObject $global:PfReg -Depth 4 | "
        "Set-Content -LiteralPath $global:PfRegFile -Encoding UTF8 }; Save-PfReg; "
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] [string] $Path, [string] $LiteralPath) "
        "$p = if ($LiteralPath) { $LiteralPath } else { $Path }; "
        "if ($p -like 'HKLM:*') { return $global:PfReg.ContainsKey($p) }; Microsoft.PowerShell.Management\\Test-Path -LiteralPath $p }; "
        "function Get-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $LiteralPath, [string[]] $Name) "
        "$k = if ($LiteralPath) { $LiteralPath } else { $Path }; if (-not $global:PfReg.ContainsKey($k)) { return }; "
        "$h = $global:PfReg[$k]; if (-not $Name) { return [pscustomobject]$h }; $o = @{}; "
        "foreach ($n in $Name) { if ($h.ContainsKey($n)) { $o[$n] = $h[$n] } }; if ($o.Count) { [pscustomobject]$o } }; "
        "function Set-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name, $Value, [string] $Type) "
        "Add-Content -Path $global:PfLog -Value ('set ' + $Path + ' ' + $Name + ' ' + $Value); "
        "if ($Type -eq 'DWord') { $Value = [int32]$Value }; "
        "if (-not $global:PfReg.ContainsKey($Path)) { $global:PfReg[$Path] = @{} }; "
        "$global:PfReg[$Path][$Name] = $Value; Save-PfReg }; "
        "function Remove-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name) "
        "Add-Content -Path $global:PfLog -Value ('remove ' + $Path + ' ' + $Name); "
        "if ($global:PfReg.ContainsKey($Path)) { $global:PfReg[$Path].Remove($Name) }; Save-PfReg }"
    )


REGISTRY_NAMES = ["Test-Path", "Get-ItemProperty", "Set-ItemProperty", "Remove-ItemProperty"]


def _run_ps(tmp_path: Path, stubs: list, stubbed_names: list, command: str):
    """Runs `command` with %ProgramData% redirected to tmp_path/ProgramData
    (set inside the script - Windows PowerShell cannot start with a fake
    SystemRoot in its environment) and returns (result, logged calls)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    guard = (
        "foreach ($n in " + ", ".join(_ps_quote(n) for n in stubbed_names) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    script = "; ".join(
        ["[Console]::OutputEncoding=[Text.Encoding]::UTF8", f"$global:PfLog = {_ps_quote(str(log))}",
         f"$env:ProgramData = {_ps_quote(str(program_data))}"] + stubs + [guard, command]
    )
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system tool was not stubbed - refusing to run the real one"
    return result, log.read_text(encoding="utf-8-sig").splitlines()


def _backup_files(tmp_path: Path, prefix: str, ext: str = ".json") -> list:
    """The unused per-run backups (review M6: <prefix>_<timestamp><ext>), oldest first."""
    return sorted((tmp_path / "ProgramData" / "PortableFix").glob(f"{prefix}_*{ext}"))


def _backups(tmp_path: Path, prefix: str) -> list:
    return [json.loads(p.read_text(encoding="utf-8-sig")) for p in _backup_files(tmp_path, prefix)]


def _backup(tmp_path: Path, prefix: str):
    """The newest unused backup - the one undo will take."""
    found = _backups(tmp_path, prefix)
    return found[-1] if found else None


def _restored(tmp_path: Path, prefix: str) -> list:
    return sorted((tmp_path / "ProgramData" / "PortableFix").glob(f"restored_{prefix}_*"))


def _run_registry(tmp_path: Path, command: str, registry: dict, extra_stubs=(), extra_names=()):
    reg_file = tmp_path / "registry.json"
    stubs = [_registry_stub(registry, reg_file)] + list(extra_stubs)
    result, calls = _run_ps(tmp_path, stubs, REGISTRY_NAMES + list(extra_names), command)
    return result, calls, json.loads(reg_file.read_text(encoding="utf-8-sig"))


# --- net_disable_multimedia_throttling ----------------------------------------

def test_multimedia_throttling_writes_a_dword_that_fits_int32(tmp_path):
    # 0xffffffff is an [int64] in Windows PowerShell 5.1 and the registry
    # provider's Int32 conversion threw on every run - the action printed
    # "needs administrator" even as administrator.
    action = _action("net_disable_multimedia_throttling")
    assert "0xffffffff" not in action.command
    registry = {THROTTLE_KEY: {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}}
    result, calls, after = _run_registry(tmp_path, action.command, registry)
    assert result.returncode == 0, result.stdout + result.stderr
    assert after[THROTTLE_KEY] == {"NetworkThrottlingIndex": -1, "SystemResponsiveness": 0}
    assert _backup(tmp_path, "network_throttle_backup") == {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}
    check, _, _ = _run_registry(tmp_path / "check", action.check_command, after)
    assert check.stdout.strip() == "APPLIED"
    before, _, _ = _run_registry(tmp_path / "before", action.check_command, registry)
    assert before.stdout.strip() == "NOT_APPLIED"


def test_multimedia_throttling_each_run_gets_its_own_backup_and_undo_pairs_them_newest_first(tmp_path):
    # undo.ps1 lists a session's steps newest first: the second run's undo
    # puts back what that run found, then the first run's undo the original.
    action = _action("net_disable_multimedia_throttling")
    registry = {THROTTLE_KEY: {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}}
    _, _, after = _run_registry(tmp_path, action.command, registry)
    again, _, after = _run_registry(tmp_path, action.command, after)
    assert again.returncode == 0, again.stdout + again.stderr
    assert _backups(tmp_path, "network_throttle_backup") == [
        {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}, {"NetworkThrottlingIndex": -1, "SystemResponsiveness": 0},
    ]
    undo, _, after = _run_registry(tmp_path, action.undo_command, after)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert after[THROTTLE_KEY] == {"NetworkThrottlingIndex": -1, "SystemResponsiveness": 0}
    undo, _, after = _run_registry(tmp_path, action.undo_command, after)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert after[THROTTLE_KEY] == {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}
    assert _backups(tmp_path, "network_throttle_backup") == [] and len(_restored(tmp_path, "network_throttle_backup")) == 2
    nothing, calls, _ = _run_registry(tmp_path, action.undo_command, after)
    assert nothing.returncode == 0 and "No backup found" in nothing.stdout and calls == []


def test_multimedia_throttling_undo_restores_the_backed_up_values(tmp_path):
    action = _action("net_disable_multimedia_throttling")
    registry = {THROTTLE_KEY: {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}}
    _run_registry(tmp_path, action.command, registry)
    result, _, after = _run_registry(
        tmp_path, action.undo_command, {THROTTLE_KEY: {"NetworkThrottlingIndex": -1, "SystemResponsiveness": 0}}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert after[THROTTLE_KEY] == {"NetworkThrottlingIndex": 10, "SystemResponsiveness": 20}


# --- net_tcp_latency_tuning ---------------------------------------------------

def _adapter_stub():
    return (
        f"function Get-NetAdapter {{ [CmdletBinding()] param() @({', '.join(_ps_object(a) for a in ADAPTERS)}) }}"
    )


def test_tcp_latency_tuning_twice_and_two_undos_restore_the_original(tmp_path):
    action = _action("net_tcp_latency_tuning")
    registry = {TCPIP_KEY: {"MaxUserPort": 5000}, IFACE_KEY: {"TcpAckFrequency": 2}}
    result, calls, after = _run_registry(tmp_path, action.command, registry, [_adapter_stub()], ["Get-NetAdapter"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert after[IFACE_KEY] == {"TcpAckFrequency": 1, "TcpNoDelay": 1}
    assert after[TCPIP_KEY] == {"MaxUserPort": 5000}  # never touched
    assert "applied to 1 active adapter(s), failed: 0" in result.stdout
    assert _backup(tmp_path, "tcp_latency_backup") == {"Interfaces": [{"Path": IFACE_KEY, "TcpAckFrequency": 2, "TcpNoDelay": None}]}
    again, _, after = _run_registry(tmp_path, action.command, after, [_adapter_stub()], ["Get-NetAdapter"])
    assert again.returncode == 0, again.stdout + again.stderr
    assert len(_backups(tmp_path, "tcp_latency_backup")) == 2
    undo, calls, after = _run_registry(tmp_path, action.undo_command, after)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert after[IFACE_KEY] == {"TcpAckFrequency": 1, "TcpNoDelay": 1}  # the second run found it tweaked
    undo, calls, after = _run_registry(tmp_path, action.undo_command, after)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert after[IFACE_KEY] == {"TcpAckFrequency": 2}
    assert calls == [f"set {IFACE_KEY} TcpAckFrequency 2", f"remove {IFACE_KEY} TcpNoDelay"]


# --- net_dns_client_restart ---------------------------------------------------

def _service_stubs(status="Running", start_type="Manual", stop_fails=False, start_fails_times=0):
    """Get-Service hands out an object whose Refresh() re-reads the shared
    status; Start-Service flips it to Running unless told to fail."""
    stop = "throw [System.InvalidOperationException]::new('Službu nie je možné zastaviť.')" if stop_fails else \
        "$global:PfSvcStatus = 'Stopped'"
    return [
        f"$global:PfSvcStatus = {_ps_quote(status)}; $global:PfStartFails = {start_fails_times}",
        "function Get-Service { [CmdletBinding()] param([string] $Name) "
        f"$o = [pscustomobject]@{{ Name = $Name; Status = $global:PfSvcStatus; StartType = {_ps_quote(start_type)} }}; "
        "$o | Add-Member -MemberType ScriptMethod -Name Refresh -Value { $this.Status = $global:PfSvcStatus } -PassThru }",
        "function Stop-Service { [CmdletBinding()] param([string] $Name, [switch] $Force) "
        f"Add-Content -Path $global:PfLog -Value ('stop ' + $Name); {stop} }}",
        "function Start-Service { [CmdletBinding()] param([string] $Name) "
        "Add-Content -Path $global:PfLog -Value ('start ' + $Name); "
        "if ($global:PfStartFails -gt 0) { $global:PfStartFails--; return }; $global:PfSvcStatus = 'Running' }",
        "function Set-Service { [CmdletBinding()] param([string] $Name, [string] $StartupType) "
        "Add-Content -Path $global:PfLog -Value ('set-service ' + $Name + ' ' + $StartupType) }",
    ]


SERVICE_NAMES = ["Get-Service", "Stop-Service", "Start-Service", "Set-Service"]


def test_dns_client_restart_reports_a_protected_service_instead_of_claiming_a_restart(tmp_path):
    # Dnscache cannot be stopped on Windows 10/11; the old command swallowed
    # the error and printed "restarted" because the service never stopped.
    result, calls = _run_ps(tmp_path, _service_stubs(stop_fails=True), SERVICE_NAMES, _action("net_dns_client_restart").command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "DNS Client service restarted." not in result.stdout
    assert "protected service" in result.stdout and "Flush DNS cache" in result.stdout
    assert calls == ["stop Dnscache"]


def test_dns_client_restart_succeeds_when_the_stop_really_happened(tmp_path):
    result, calls = _run_ps(tmp_path, _service_stubs(), SERVICE_NAMES, _action("net_dns_client_restart").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DNS Client service restarted." in result.stdout
    assert calls == ["stop Dnscache", "start Dnscache"]


# --- net_firewall_reset -------------------------------------------------------

def _netsh_stub(export_exit=0, export_writes=True, reset_exit=0, import_exit=0):
    write = "Set-Content -LiteralPath $args[2] -Value 'WFW'" if export_writes else ""
    return (
        "function netsh { Add-Content -Path $global:PfLog -Value ('netsh ' + ($args -join ' ')); "
        f"if ($args[1] -eq 'export') {{ {write}; $global:LASTEXITCODE = {export_exit} }} "
        f"elseif ($args[1] -eq 'reset') {{ $global:LASTEXITCODE = {reset_exit} }} else {{ $global:LASTEXITCODE = {import_exit} }} }}"
    )


@pytest.mark.parametrize("export_exit, export_writes", [(1, False), (0, False)])
def test_firewall_reset_never_resets_without_a_backup(tmp_path, export_exit, export_writes):
    # The reset used to run regardless of the export result - custom rules
    # (VPN, games, RDP) gone with nothing for undo to import.
    result, calls = _run_ps(tmp_path, [_netsh_stub(export_exit, export_writes)], ["netsh"], _action("net_firewall_reset").command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "NOT reset" in result.stdout
    assert [c for c in calls if c.startswith("netsh advfirewall reset")] == []


def test_firewall_reset_runs_after_a_successful_export(tmp_path):
    result, calls = _run_ps(tmp_path, [_netsh_stub()], ["netsh"], _action("net_firewall_reset").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[0].startswith("netsh advfirewall export ") and calls[1] == "netsh advfirewall reset"
    assert len(_backup_files(tmp_path, "firewall_backup", ".wfw")) == 1


def test_firewall_reset_repeat_runs_and_undos_pair_newest_first(tmp_path):
    # Review M6: the first-run-only backup restored January's rules after a
    # June reset; each run now exports its own and undo imports the newest.
    action = _action("net_firewall_reset")
    old = tmp_path / "ProgramData" / "PortableFix" / "firewall_backup.wfw"  # pre-1.23 fixed name, ignored
    old.parent.mkdir(parents=True)
    old.write_text("LEGACY", encoding="utf-8")
    for _ in range(2):
        result, _ = _run_ps(tmp_path, [_netsh_stub()], ["netsh"], action.command)
        assert result.returncode == 0, result.stdout + result.stderr
    first, second = _backup_files(tmp_path, "firewall_backup", ".wfw")
    undo, calls = _run_ps(tmp_path, [_netsh_stub()], ["netsh"], action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == [f"netsh advfirewall import {second}"]
    assert _backup_files(tmp_path, "firewall_backup", ".wfw") == [first]
    undo, calls = _run_ps(tmp_path, [_netsh_stub()], ["netsh"], action.undo_command)
    assert calls == [f"netsh advfirewall import {first}"]
    assert old.read_text(encoding="utf-8") == "LEGACY"


def test_firewall_undo_fails_and_keeps_the_backup_when_the_import_fails(tmp_path):
    # Review M13: undo printed "restored" without checking netsh.
    action = _action("net_firewall_reset")
    _run_ps(tmp_path, [_netsh_stub()], ["netsh"], action.command)
    undo, _ = _run_ps(tmp_path, [_netsh_stub(import_exit=1)], ["netsh"], action.undo_command)
    assert undo.returncode == 1, undo.stdout + undo.stderr
    assert "NOT restored" in undo.stdout and "restored from" not in undo.stdout
    assert len(_backup_files(tmp_path, "firewall_backup", ".wfw")) == 1


@pytest.mark.parametrize("stub", [{"export_exit": 1}, {"reset_exit": 1}])
def test_firewall_reset_leaves_no_backup_when_nothing_changed(tmp_path, stub):
    # A failed run adds no undo step; a leftover backup would be taken by an
    # older run's undo instead of its own.
    result, _ = _run_ps(tmp_path, [_netsh_stub(**stub)], ["netsh"], _action("net_firewall_reset").command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _backup_files(tmp_path, "firewall_backup", ".wfw") == []


# --- net_set_public_dns -------------------------------------------------------

ADAPTERS = [
    {"Name": "Ethernet", "ifIndex": 5, "Status": "Up", "InterfaceGuid": IFACE_GUID},
    {"Name": "Wi-Fi", "ifIndex": 7, "Status": "Up", "InterfaceGuid": "{a1b2c3d4-0000-4000-8000-000000000002}"},
    {"Name": "Bluetooth", "ifIndex": 9, "Status": "Disconnected", "InterfaceGuid": "{a1b2c3d4-0000-4000-8000-000000000003}"},
]


def _dns_stubs(servers: dict, static=(), domain=False, set_fails=False):
    """Get-DnsClientServerAddress answers from `servers` (ifIndex -> list);
    the interface's NameServer registry value is non-empty for the GUIDs in
    `static`; Set-DnsClientServerAddress only logs (or throws)."""
    table = "@{ " + "; ".join(f"'{i}' = {_ps_value(list(v))}" for i, v in servers.items()) + " }"
    static_ps = "@(" + ", ".join(_ps_quote(g.strip("{}")) for g in static) + ")"
    fail = "throw [System.UnauthorizedAccessException]::new('Pristup odmietnuty')" if set_fails else ""
    return [
        "function Get-NetAdapter { [CmdletBinding()] param([switch] $Physical) "
        f"Add-Content -Path $global:PfLog -Value ('adapters physical=' + [bool]$Physical); @({', '.join(_ps_object(a) for a in ADAPTERS)}) }}",
        f"function Get-CimInstance {{ [CmdletBinding()] param([string] $ClassName) [pscustomobject]@{{ PartOfDomain = {_ps_value(domain)} }} }}",
        f"$global:PfStatic = {static_ps}; "
        "function Get-ItemProperty { [CmdletBinding()] param([string] $LiteralPath, [string[]] $Name) "
        "$g = ($LiteralPath -split '\\\\')[-1].Trim('{}'); "
        "[pscustomobject]@{ NameServer = $(if ($global:PfStatic -contains $g) { '192.168.1.1,9.9.9.9' } else { '' }) } }",
        f"$global:PfDns = {table}; "
        "function Get-DnsClientServerAddress { [CmdletBinding()] param([int] $InterfaceIndex, [string] $AddressFamily) "
        "[pscustomobject]@{ ServerAddresses = @($global:PfDns[[string]$InterfaceIndex]) } }",
        "function Set-DnsClientServerAddress { [CmdletBinding()] param([int] $InterfaceIndex, [string[]] $ServerAddresses, "
        f"[switch] $ResetServerAddresses) {fail}; Add-Content -Path $global:PfLog -Value ('dns ' + $InterfaceIndex + ' ' + "
        "$(if ($ResetServerAddresses) { 'reset' } else { $ServerAddresses -join ',' })) }",
    ]


DNS_NAMES = ["Get-NetAdapter", "Get-CimInstance", "Get-ItemProperty", "Get-DnsClientServerAddress", "Set-DnsClientServerAddress"]
WIFI_GUID = ADAPTERS[1]["InterfaceGuid"]


@pytest.mark.parametrize("action_id", ["net_set_public_dns", "net_dns_reset_automatic"])
def test_dns_undo_returns_dhcp_assigned_dns_to_automatic_not_static(tmp_path, action_id):
    # Review M4: Ethernet (5) has static DNS, Wi-Fi (7) gets 192.168.0.1 from
    # DHCP. Undo pinned 192.168.0.1 as static - name resolution then failed
    # on every other network the laptop joined.
    action = _action(action_id)
    stubs = _dns_stubs({5: ["192.168.1.1", "9.9.9.9"], 7: ["192.168.0.1"]}, static=[IFACE_GUID])
    result, calls = _run_ps(tmp_path, stubs, DNS_NAMES, action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[0] == "adapters physical=True"  # no VPN / Hyper-V / WSL adapters
    assert _backup(tmp_path, BACKUP_PREFIXES[action_id].rstrip("_")) == [
        {"IfIndex": 5, "Static": True, "Servers": ["192.168.1.1", "9.9.9.9"]},
        {"IfIndex": 7, "Static": False, "Servers": ["192.168.0.1"]},
    ]
    undo, calls = _run_ps(tmp_path, _dns_stubs({}), DNS_NAMES, action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == ["dns 5 192.168.1.1,9.9.9.9", "dns 7 reset"]
    assert "DNS restored from backup on interface(s): 5, 7" in undo.stdout
    assert _backup(tmp_path, BACKUP_PREFIXES[action_id].rstrip("_")) is None


def test_set_public_dns_repeat_runs_undo_newest_first(tmp_path):
    # Review M6 (c): the second run on another network saved what it found;
    # the first run's backup is still there for the first run's undo.
    action = _action("net_set_public_dns")
    _run_ps(tmp_path, _dns_stubs({5: ["192.168.1.1"], 7: ["192.168.0.1"]}, static=[IFACE_GUID]), DNS_NAMES, action.command)
    again, _ = _run_ps(tmp_path, _dns_stubs({5: ["1.1.1.1", "1.0.0.1"], 7: ["1.1.1.1", "1.0.0.1"]}, static=[IFACE_GUID, WIFI_GUID]), DNS_NAMES, action.command)
    assert again.returncode == 0, again.stdout + again.stderr
    undo, calls = _run_ps(tmp_path, _dns_stubs({}), DNS_NAMES, action.undo_command)
    assert calls == ["dns 5 1.1.1.1,1.0.0.1", "dns 7 1.1.1.1,1.0.0.1"]
    undo, calls = _run_ps(tmp_path, _dns_stubs({}), DNS_NAMES, action.undo_command)
    assert calls == ["dns 5 192.168.1.1", "dns 7 reset"]


def test_set_public_dns_refuses_on_a_domain_joined_pc(tmp_path):
    result, calls = _run_ps(tmp_path, _dns_stubs({5: ["10.0.0.10"]}, domain=True), DNS_NAMES, _action("net_set_public_dns").command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "domain" in result.stdout and calls == []


@pytest.mark.parametrize("action_id", ["net_set_public_dns", "net_dns_reset_automatic"])
def test_dns_change_that_failed_everywhere_leaves_no_backup(tmp_path, action_id):
    result, _ = _run_ps(tmp_path, _dns_stubs({5: [], 7: []}, set_fails=True), DNS_NAMES, _action(action_id).command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _backup(tmp_path, BACKUP_PREFIXES[action_id].rstrip("_")) is None


def test_set_public_dns_undo_without_a_backup_changes_nothing(tmp_path):
    undo, calls = _run_ps(tmp_path, _dns_stubs({}), DNS_NAMES, _action("net_set_public_dns").undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == [] and "No backup found" in undo.stdout


# --- net_adapter_power_disable ------------------------------------------------

def _power_stubs(states: dict):
    table = "@{ " + "; ".join(f"{_ps_quote(n)} = {_ps_quote(s)}" for n, s in states.items()) + " }"
    return [
        _adapter_stub(),
        f"$global:PfPower = {table}; "
        "function Get-NetAdapterPowerManagement { [CmdletBinding()] param([string] $Name) "
        "if ($global:PfPower.ContainsKey($Name)) { [pscustomobject]@{ Name = $Name; AllowComputerToTurnOffDevice = $global:PfPower[$Name] } } }",
        "function Set-NetAdapterPowerManagement { [CmdletBinding()] param([string] $Name, [string] $AllowComputerToTurnOffDevice) "
        "Add-Content -Path $global:PfLog -Value ('power ' + $Name + ' ' + $AllowComputerToTurnOffDevice); "
        "if (-not $global:PfPower.ContainsKey($Name)) { throw [System.InvalidOperationException]::new('Nepodporované.') } }",
    ]


POWER_NAMES = ["Get-NetAdapter", "Get-NetAdapterPowerManagement", "Set-NetAdapterPowerManagement"]


def test_adapter_power_disable_undo_touches_only_adapters_that_had_power_management_on(tmp_path):
    # Undo re-enabled power management on every adapter, including ones that
    # shipped with it off (many Wi-Fi drivers, USB NICs).
    action = _action("net_adapter_power_disable")
    stubs = _power_stubs({"Ethernet": "Enabled", "Wi-Fi": "Disabled"})  # Bluetooth: unsupported
    result, calls = _run_ps(tmp_path, stubs, POWER_NAMES, action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["power Ethernet Disabled", "power Wi-Fi Disabled", "power Bluetooth Disabled"]
    assert "Disabled power management on 2 adapter(s), unsupported/failed: 1" in result.stdout
    assert _backup(tmp_path, "adapter_power_backup") == ["Ethernet"]
    undo, calls = _run_ps(tmp_path, stubs, POWER_NAMES, action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == ["power Ethernet Enabled"]


def test_adapter_power_disable_later_run_covers_an_adapter_changed_since(tmp_path):
    # Review M6 (c): the first-run-only backup missed Wi-Fi, which was only
    # switched on (power management Enabled) before the second run.
    action = _action("net_adapter_power_disable")
    _run_ps(tmp_path, _power_stubs({"Ethernet": "Enabled", "Wi-Fi": "Disabled"}), POWER_NAMES, action.command)
    _run_ps(tmp_path, _power_stubs({"Ethernet": "Disabled", "Wi-Fi": "Enabled"}), POWER_NAMES, action.command)
    assert _backups(tmp_path, "adapter_power_backup") == [["Ethernet"], ["Wi-Fi"]]
    stubs = _power_stubs({"Ethernet": "Disabled", "Wi-Fi": "Disabled"})
    _, calls = _run_ps(tmp_path, stubs, POWER_NAMES, action.undo_command)
    assert calls == ["power Wi-Fi Enabled"]
    _, calls = _run_ps(tmp_path, stubs, POWER_NAMES, action.undo_command)
    assert calls == ["power Ethernet Enabled"]


def test_adapter_power_disable_undo_with_nothing_recorded_changes_nothing(tmp_path):
    action = _action("net_adapter_power_disable")
    stubs = _power_stubs({"Ethernet": "Disabled"})
    _run_ps(tmp_path, stubs, POWER_NAMES, action.command)
    assert _backup(tmp_path, "adapter_power_backup") == []
    undo, calls = _run_ps(tmp_path, stubs, POWER_NAMES, action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == []


# --- net_time_sync_repair -----------------------------------------------------

W32TM_STUB = "function w32tm { Add-Content -Path $global:PfLog -Value ('w32tm ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }"
TIME_NAMES = SERVICE_NAMES + ["w32tm"]


def test_time_sync_repair_keeps_the_start_type_when_the_service_starts(tmp_path):
    # A Manual (trigger-start) W32Time was flipped to Automatic forever, with
    # no undo; starting it on demand is enough for the resync.
    action = _action("net_time_sync_repair")
    stubs = _service_stubs(status="Stopped", start_type="Manual") + [W32TM_STUB]
    result, calls = _run_ps(tmp_path, stubs, TIME_NAMES, action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["start W32Time", "w32tm /resync /force"]
    assert _backup(tmp_path, "time_sync_backup") == {"StartType": "Manual"}
    undo, calls = _run_ps(tmp_path, stubs, TIME_NAMES, action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert calls == ["set-service W32Time Manual"]


def test_time_sync_repair_switches_to_automatic_only_when_the_start_fails(tmp_path):
    action = _action("net_time_sync_repair")
    stubs = _service_stubs(status="Stopped", start_type="Disabled", start_fails_times=1) + [W32TM_STUB]
    result, calls = _run_ps(tmp_path, stubs, TIME_NAMES, action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["start W32Time", "set-service W32Time Automatic", "start W32Time", "w32tm /resync /force"]
    assert _backup(tmp_path, "time_sync_backup") == {"StartType": "Disabled"}


# --- net_dns_cache_report ---------------------------------------------------------

def _dns_stub(rows):
    objs = ", ".join(_ps_object(r) for r in rows)
    return f"function Get-DnsClientCache {{ [CmdletBinding()] param() @({objs}) }}"


def test_dns_cache_report_is_a_read_only_safe_report():
    action = _action("net_dns_cache_report")
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None and action.items_command is None
    assert action.label_sk and action.label_en and action.description_sk and action.description_en
    for verb in ("Clear-DnsClientCache", "ipconfig", "Set-", "Remove-", "New-Item"):
        assert verb not in action.command, verb


def test_dns_cache_report_counts_entries_and_failed_lookups():
    from report_rig import run_ps

    rows = [
        {"Entry": "a.example", "Name": "a.example", "Type": 1, "Status": 0, "TimeToLive": 60, "Data": "1.1.1.1"},
        {"Entry": "b.example", "Name": "b.example", "Type": 1, "Status": 0, "TimeToLive": 60, "Data": "2.2.2.2"},
        {"Entry": "c.example", "Name": "c.example", "Type": 1, "Status": 9003, "TimeToLive": 5, "Data": ""},
    ]
    result = run_ps(_action("net_dns_cache_report").command, [_dns_stub(rows)], ["Get-DnsClientCache"])
    assert result.returncode == 0, result.stderr
    assert "DNS client cache entries: 3" in result.stdout
    assert "failed lookups): 1" in result.stdout
    assert "a.example" in result.stdout


def test_dns_cache_report_handles_an_empty_cache_and_an_unreadable_one():
    from report_rig import run_ps

    command = _action("net_dns_cache_report").command
    empty = run_ps(command, [_dns_stub([])], ["Get-DnsClientCache"])
    assert empty.returncode == 0 and "DNS client cache entries: 0" in empty.stdout and "empty" in empty.stdout
    broken = run_ps(command, ["function Get-DnsClientCache { throw 'Pristup odmietnuty' }"], ["Get-DnsClientCache"])
    assert broken.returncode == 1 and "Could not read the DNS client cache" in broken.stdout


# --- F2: Wi-Fi diagnostics on Windows 11 24H2+ (netsh wlan needs Location) ----

CV_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"
LOCATION_CONSENT = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\location"
LOCATION_POLICY = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\LocationAndSensors"
WIFI_ADAPTER = {"Name": "Wi-Fi", "InterfaceDescription": "Intel AX201", "Status": "Up", "LinkSpeed": "866 Mbps",
                "MacAddress": "AA-BB-CC-00-11-22", "NdisPhysicalMedium": 9}
ETHERNET = {"Name": "Ethernet", "InterfaceDescription": "Realtek", "Status": "Up", "LinkSpeed": "1 Gbps",
            "MacAddress": "AA-BB-CC-00-11-33", "NdisPhysicalMedium": 14}


def _wifi_stubs(netsh_exit=0, adapters=(WIFI_ADAPTER, ETHERNET)):
    objs = ", ".join(_ps_object(a) for a in adapters)
    return [
        "function netsh { Add-Content -Path $global:PfLog -Value ('netsh ' + ($args -join ' ')); "
        f"'Názov: Wi-Fi'; $global:LASTEXITCODE = {netsh_exit} }}",
        f"function Get-NetAdapter {{ [CmdletBinding()] param([switch] $Physical) Add-Content -Path $global:PfLog -Value 'Get-NetAdapter'; @({objs}) }}",
    ]


def _run_wifi(tmp_path, build, netsh_exit=0, adapters=(WIFI_ADAPTER, ETHERNET), policy=None, consent=None):
    registry = {CV_KEY: {"CurrentBuildNumber": str(build)}}
    if policy is not None:
        registry[LOCATION_POLICY] = {"DisableLocation": policy}
    if consent is not None:
        registry[LOCATION_CONSENT] = {"Value": consent}
    result, calls, _ = _run_registry(
        tmp_path, _action("net_wifi_diagnostics").command, registry,
        extra_stubs=_wifi_stubs(netsh_exit, adapters), extra_names=["netsh", "Get-NetAdapter"],
    )
    return result, calls


def test_wifi_diagnostics_is_unchanged_before_24h2(tmp_path):
    # Windows 10 / 11 23H2: netsh's output and exit code are the result.
    result, calls = _run_wifi(tmp_path, 22631, netsh_exit=1, policy=1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "NOTE" not in result.stdout
    assert calls == ["netsh wlan show interfaces"]


def test_wifi_diagnostics_healthy_24h2_prints_only_netsh(tmp_path):
    result, _ = _run_wifi(tmp_path, 26100, consent="Allow")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOTE" not in result.stdout and "Fallback" not in result.stdout


@pytest.mark.parametrize("registry", [{"policy": 1}, {"consent": "Deny"}])
def test_wifi_diagnostics_24h2_explains_a_blocked_location_and_falls_back_to_get_netadapter(tmp_path, registry):
    result, _ = _run_wifi(tmp_path, 26100, **registry)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Windows 11 24H2 and newer let netsh wlan show Wi-Fi details" in result.stdout
    assert "Detected: " in result.stdout and "Location" in result.stdout
    assert "Fallback: Wi-Fi adapter state from Get-NetAdapter" in result.stdout
    assert "Intel AX201" in result.stdout and "866 Mbps" in result.stdout
    assert "Realtek" not in result.stdout  # only the Wi-Fi adapter (NdisPhysicalMedium 9)


def test_wifi_diagnostics_24h2_netsh_failure_with_a_wifi_adapter_gets_the_explanation(tmp_path):
    result, _ = _run_wifi(tmp_path, 26100, netsh_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "netsh failed (exit code 1) although Windows lists a Wi-Fi adapter" in result.stdout
    assert "Intel AX201" in result.stdout


def test_wifi_diagnostics_24h2_without_a_wifi_adapter_keeps_netsh_result(tmp_path):
    result, _ = _run_wifi(tmp_path, 26100, netsh_exit=1, adapters=(ETHERNET,), policy=1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "NOTE" not in result.stdout


# --- N6: net_wifi_history_report ------------------------------------------------


def _wlanreport_stubs(netsh_exit=0, writes=True):
    write = (
        "$src = Join-Path $env:ProgramData 'Microsoft\\Windows\\WlanReport\\wlan-report-latest.html'; "
        "New-Item -ItemType Directory -Force -Path (Split-Path $src) | Out-Null; Set-Content -LiteralPath $src -Value 'WLAN REPORT'; "
        if writes else ""
    )
    return [
        "function netsh { Add-Content -Path $global:PfLog -Value ('netsh ' + ($args -join ' ')); "
        f"if ($args[2] -eq 'wlanreport') {{ {write}$global:LASTEXITCODE = {netsh_exit} }} else {{ $global:LASTEXITCODE = 0 }} }}",
    ]


def _run_wlanreport(tmp_path, build=26100, **stub_args):
    registry = {CV_KEY: {"CurrentBuildNumber": str(build)}}
    result, calls, _ = _run_registry(
        tmp_path, _action("net_wifi_history_report").command, registry,
        extra_stubs=_wlanreport_stubs(**stub_args), extra_names=["netsh"],
    )
    return result, calls


def _saved_reports(tmp_path):
    return sorted((tmp_path / "ProgramData" / "PortableFix").glob("WlanReport_*"))


def test_wifi_history_report_is_a_safe_bilingual_report_next_to_the_battery_report():
    action = _action("net_wifi_history_report")
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None
    assert "wlan show wlanreport" in action.command
    for verb in ("Set-NetAdapter", "Disable-", "Remove-", "netsh wlan delete", "netsh wlan set"):
        assert verb not in action.command, verb
    assert "WlanReport_" in action.description_sk and "WlanReport_" in action.description_en
    assert "24H2" in action.description_sk and "24H2" in action.description_en


def test_wifi_history_report_copies_the_report_into_the_backup_folder(tmp_path):
    result, calls = _run_wlanreport(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    folders = _saved_reports(tmp_path)
    assert len(folders) == 1
    assert (folders[0] / "WlanReport.html").read_text(encoding="utf-8-sig").strip() == "WLAN REPORT"
    assert "Wi-Fi history report saved to: " + str(folders[0] / "WlanReport.html") in result.stdout
    assert "netsh wlan show wlanreport" in calls
    assert not any(c.startswith("icacls") for c in calls)  # the folder is secured by the central prelude


def test_wifi_history_report_never_copies_a_stale_report(tmp_path):
    # netsh "succeeded" but wrote nothing new: wlan-report-latest.html from
    # an earlier visit must not be presented as this run's evidence.
    src = tmp_path / "ProgramData" / "Microsoft" / "Windows" / "WlanReport" / "wlan-report-latest.html"
    src.parent.mkdir(parents=True)
    src.write_text("OLD", encoding="utf-8")
    old = src.stat().st_mtime - 86400
    os.utime(src, (old, old))
    result, _ = _run_wlanreport(tmp_path, writes=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Could not create the Wi-Fi history report" in result.stdout
    assert not (_saved_reports(tmp_path)[0] / "WlanReport.html").exists()


@pytest.mark.parametrize("build, mentions_location", [(26100, True), (22631, False)])
def test_wifi_history_report_failure_explains_the_location_requirement_only_on_24h2(tmp_path, build, mentions_location):
    result, _ = _run_wlanreport(tmp_path, build=build, netsh_exit=1, writes=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "netsh exit code 1" in result.stdout
    assert ("Location access is off" in result.stdout) == mentions_location


def test_wifi_history_report_is_wrapped_by_the_central_backup_folder_hardening():
    # Not a hand-rolled icacls: executor.build_execution_plan prepends
    # backup_acl.HARDEN_PS (owner/ACL by SID, untrusted items set aside, fail
    # closed) to every real run whose command mentions ProgramData\PortableFix.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    command = _action("net_wifi_history_report").command
    assert "icacls" not in command
    script = build_execution_plan(command, dry_run=False).argv[-1]
    assert script.startswith(HARDEN_PS) and script.count(HARDEN_PS) == 1


def _junction(link: Path, target: Path) -> bool:
    import subprocess as sp

    target.mkdir(parents=True, exist_ok=True)
    made = sp.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
    return made.returncode == 0


def test_wifi_history_report_refuses_a_reparse_point_instead_of_writing_through_it(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    link = tmp_path / "ProgramData" / "PortableFix"
    link.parent.mkdir(parents=True)
    if not _junction(link, elsewhere):
        pytest.skip("cannot create a junction here")
    result, calls = _run_wlanreport(tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "is a reparse point" in result.stdout
    assert list(elsewhere.rglob("*.html")) == []
    assert "netsh wlan show wlanreport" not in calls


# --- review M9: Wi-Fi diagnostics reads the signed-in user's Location consent ---

CLIENT_HIVE = "Registry::HKEY_USERS\\S-1-5-21-4444-5555-6666-1002"
USER_CONSENT = "\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\location"


@pytest.mark.parametrize("hive, detected", [(CLIENT_HIVE, True), ("HKCU:", False)])
def test_wifi_diagnostics_checks_the_signed_in_users_location_consent(tmp_path, hive, detected):
    # Over the shoulder HKCU: is the technician's hive; the client's denied
    # consent is what blocks netsh on the client's desktop.
    registry = {CV_KEY: {"CurrentBuildNumber": "26100"}, hive + USER_CONSENT: {"Value": "Deny"}}
    command = f"$__pfUserHive = {_ps_quote(CLIENT_HIVE)}; " + _action("net_wifi_diagnostics").command
    result, _, _ = _run_registry(tmp_path, command, registry, _wifi_stubs(), ["netsh", "Get-NetAdapter"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert (("Detected: location access is set to Deny (" + CLIENT_HIVE) in result.stdout) is detected
    assert ("NOTE" in result.stdout) is detected


# --- net_hosts_reset ----------------------------------------------------------

NOOP_STUB = ["function Pf-Noop { }"]


def test_hosts_reset_keeps_a_backup_per_run_outside_drivers_etc_and_undo_takes_its_own(tmp_path):
    # Review M6 (b): hosts.bak next to hosts was written once - on an infected
    # PC the hijacked file - and undo put it back on every later visit.
    action = _action("net_hosts_reset")
    etc = tmp_path / "Windows" / "System32" / "drivers" / "etc"
    etc.mkdir(parents=True)
    hosts = etc / "hosts"
    hosts.write_text("1.2.3.4 bank.example\n", encoding="ascii")
    windir = f"$env:WINDIR = {_ps_quote(str(tmp_path / 'Windows'))}; "
    result, _ = _run_ps(tmp_path, NOOP_STUB, ["Pf-Noop"], windir + action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "bank.example" not in hosts.read_text(encoding="ascii")
    hosts.write_text("10.0.0.5 nas\n", encoding="ascii")  # technician edits, runs it again
    result, _ = _run_ps(tmp_path, NOOP_STUB, ["Pf-Noop"], windir + action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (etc / "hosts.bak").exists()
    assert len(_backup_files(tmp_path, "hosts_backup", ".txt")) == 2
    undo, _ = _run_ps(tmp_path, NOOP_STUB, ["Pf-Noop"], windir + action.undo_command)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert hosts.read_text(encoding="ascii") == "10.0.0.5 nas\n"
    undo, _ = _run_ps(tmp_path, NOOP_STUB, ["Pf-Noop"], windir + action.undo_command)
    assert hosts.read_text(encoding="ascii") == "1.2.3.4 bank.example\n"
    assert _backup_files(tmp_path, "hosts_backup", ".txt") == []


# --- review M15: net_dhcp_renew -------------------------------------------------

def _dhcp_stubs(aliases, renew_fails=(), static=()):
    objs = ", ".join(_ps_object({"InterfaceAlias": a}) for a in aliases)
    every = ", ".join(_ps_object({"InterfaceAlias": a}) for a in [*aliases, *static, "Loopback Pseudo-Interface 1"])
    fails = _ps_value(list(renew_fails))
    return [
        "function Get-NetIPInterface { [CmdletBinding()] param([string] $AddressFamily, [string] $Dhcp, [string] $ConnectionState) "
        f"Add-Content -Path $global:PfLog -Value ('ipif ' + $AddressFamily + ' ' + $Dhcp + ' ' + $ConnectionState); "
        f"if ($Dhcp) {{ @({objs}) }} else {{ @({every}) }} }}",
        f"$global:PfFails = {fails}; "
        "function ipconfig { Add-Content -Path $global:PfLog -Value ('ipconfig ' + ($args -join ' ')); "
        "$global:LASTEXITCODE = $(if ($args[0] -eq '/renew' -and $global:PfFails -contains $args[1]) { 1 } else { 0 }) }",
    ]


DHCP_NAMES = ["Get-NetIPInterface", "ipconfig"]


def test_dhcp_renew_goes_adapter_by_adapter_and_counts_any_success(tmp_path):
    result, calls = _run_ps(tmp_path, _dhcp_stubs(["Ethernet", "Wi-Fi 2"], renew_fails=["Wi-Fi 2"]), DHCP_NAMES,
                            _action("net_dhcp_renew").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["ipif IPv4 Enabled Connected", "ipconfig /release Ethernet", "ipconfig /renew Ethernet",
                     "ipconfig /release Wi-Fi 2", "ipconfig /renew Wi-Fi 2"]
    assert "DHCP address renewed on: Ethernet" in result.stdout
    assert "DHCP renew failed on: Wi-Fi 2 (exit 1)" in result.stdout


@pytest.mark.parametrize("aliases, fails", [([], []), (["Ethernet"], ["Ethernet"])])
def test_dhcp_renew_fails_when_nothing_was_renewed(tmp_path, aliases, fails):
    result, calls = _run_ps(tmp_path, _dhcp_stubs(aliases, fails), DHCP_NAMES, _action("net_dhcp_renew").command)
    assert result.returncode == 1, result.stdout + result.stderr
    if not aliases:
        assert calls == ["ipif IPv4 Enabled Connected", "ipif IPv4  Connected"]


def test_dhcp_renew_on_a_static_only_pc_is_a_skip_not_a_failure(tmp_path):
    # Review 2 M2-17: static addresses are not a problem to report as failed.
    result, calls = _run_ps(tmp_path, _dhcp_stubs([], static=["Ethernet"]), DHCP_NAMES, _action("net_dhcp_renew").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SKIPPED - every connected adapter uses a static IPv4 address" in result.stdout
    assert not any(c.startswith("ipconfig") for c in calls)


# --- review M15: net_tcpip_reset ------------------------------------------------

ADMIN_CHECK = ("([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent())"
               ".IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)")


def _tcpip_reset(tmp_path, admin, v4_exit=0, v6_exit=0):
    command = _action("net_tcpip_reset").command
    assert ADMIN_CHECK in command
    stub = ("function netsh { Add-Content -Path $global:PfLog -Value ('netsh ' + ($args -join ' ')); "
            f"$global:LASTEXITCODE = $(if ($args[1] -eq 'ipv4') {{ {v4_exit} }} else {{ {v6_exit} }}) }}")
    return _run_ps(tmp_path, [stub], ["netsh"], command.replace(ADMIN_CHECK, "$true" if admin else "$false"))


def test_tcpip_reset_resets_ipv4_and_ipv6(tmp_path):
    result, calls = _tcpip_reset(tmp_path, admin=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["netsh int ipv4 reset", "netsh int ipv6 reset"]


def test_tcpip_reset_reports_a_refused_item_without_failing_when_elevated(tmp_path):
    result, _ = _tcpip_reset(tmp_path, admin=True, v4_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "IPv4 exit 1, IPv6 exit 0" in result.stdout


def test_tcpip_reset_fails_without_administrator_and_runs_nothing(tmp_path):
    result, calls = _tcpip_reset(tmp_path, admin=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert calls == []


# --- Wave 3 WP3: net_smb_client_block_events_report ----------------------------------

SMB_ID = "net_smb_client_block_events_report"
SMB_NO_EVENTS = ("$PSCmdlet.ThrowTerminatingError([System.Management.Automation.ErrorRecord]::new("
                 "[System.Exception]::new('Nenašli sa žiadne udalosti.'), 'NoMatchingEventsFound', 'ObjectNotFound', $null))")


def _smb_event(server, hours_ago=1):
    xml = f"<Event><EventData><Data Name='ServerName'>\\\\{server}</Data></EventData></Event>"
    return (f"([pscustomobject]@{{ Id = 31017; TimeCreated = (Get-Date).AddHours(-{hours_ago}) }} | "
            f"Add-Member -MemberType ScriptMethod -Name ToXml -Value {{ {_ps_quote(xml)} }} -PassThru)")


def _run_smb(tmp_path, servers=(), signing=True):
    events = ("@(" + ", ".join(_smb_event(s, i + 1) for i, s in enumerate(servers)) + ")") if servers else SMB_NO_EVENTS
    stubs = [
        f"function Get-WinEvent {{ [CmdletBinding()] param($FilterHashtable) {events} }}",
        "function Get-SmbClientConfiguration { [CmdletBinding()] param() "
        f"[pscustomobject]@{{ RequireSecuritySignature = ${str(signing).lower()}; EnableInsecureGuestLogons = $false }} }}",
        "function Set-SmbClientConfiguration { [CmdletBinding()] param([Parameter(ValueFromRemainingArguments = $true)] $Rest) "
        "Add-Content -LiteralPath $global:PfLog -Value 'Set-SmbClientConfiguration' }",
    ]
    return _run_ps(tmp_path, stubs, ["Get-WinEvent", "Get-SmbClientConfiguration", "Set-SmbClientConfiguration"],
                   _action(SMB_ID).command)


def _smb_verdict(stdout):
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_smb_empty_log_is_a_clean_nothing_found_with_the_signing_note(tmp_path):
    result, calls = _run_smb(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "This PC requires SMB signing (RequireSecuritySignature): True" in result.stdout
    verdict = _smb_verdict(result.stdout)
    assert verdict.startswith("VERDICT: NOTHING FOUND")
    assert "requires SMB signing" in verdict
    assert calls == []


def test_smb_rejected_guest_logons_grouped_per_server_and_switches_only_printed(tmp_path):
    result, calls = _run_smb(tmp_path, servers=["NAS01", "nas01", "PRINTBOX"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Server \\\\NAS01 - 2 time(s)" in result.stdout
    assert "Server \\\\PRINTBOX - 1 time(s)" in result.stdout
    assert _smb_verdict(result.stdout).startswith("VERDICT: GUEST ACCESS BLOCKED - Windows refused a guest (no password) logon to 2 server(s)")
    assert "Last resort, NOT run by PortableFix" in result.stdout
    assert calls == []  # the client-side switches are never run


def test_smb_server_names_are_masked_in_the_client_copy(tmp_path):
    from portablefix.redaction import redact_text
    result, _ = _run_smb(tmp_path, servers=["NAS01"])
    redacted = redact_text(result.stdout)
    assert "NAS01" not in redacted
    assert "time(s), last" in redacted


def test_smb_report_never_changes_the_client_configuration():
    command = _action(SMB_ID).command
    code_only = command.replace("'Last resort, NOT run by PortableFix and not recommended by Microsoft: Set-SmbClientConfiguration", "")
    assert "Set-SmbClientConfiguration" not in code_only
    assert _action(SMB_ID).risk == RiskLevel.SAFE

"""m26_repair_tools (research P2/P4): in-place repair readiness, full network
reset, icon cache rebuild, boot repair guidance and the Quick Assist launcher.

The commands run in PowerShell against stubbed tools: every cmdlet or exe
they would call is shadowed by a function, and the script exits 97 unless
each name really resolves to the stub - a test run never resets this PC's
network, restarts its Explorer or reads its partitions."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m26_repair_tools" / "actions.yaml"
IDS = ["inplace_repair_readiness", "net_full_reset", "net_wifi_restore_after_reset", "icon_cache_rebuild",
       "boot_repair_guidance", "quick_assist_launch", "onedrive_reset_client"]
STUB_GUARD_EXIT = 97
OTHER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
ESP_GUID = "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}"


def _module():
    return load_module(CATALOG_PATH)


def _action(action_id):
    return next(a for a in _module().actions if a.id == action_id)


# --- the catalog ---------------------------------------------------------------

def test_m26_catalog_risks_and_flags():
    module = _module()
    assert module.module_id == "m26_repair_tools"
    assert module.category == ModuleCategory.REPAIR
    assert [a.id for a in module.actions] == IDS
    risks = {a.id: a.risk for a in module.actions}
    assert risks == {
        "inplace_repair_readiness": RiskLevel.SAFE,
        "net_full_reset": RiskLevel.REQUIRES_REBOOT,
        "net_wifi_restore_after_reset": RiskLevel.MODERATE,
        "icon_cache_rebuild": RiskLevel.MODERATE,
        "boot_repair_guidance": RiskLevel.SAFE,
        "quick_assist_launch": RiskLevel.SAFE,
        "onedrive_reset_client": RiskLevel.MODERATE,
    }
    for action in module.actions:
        assert action.label_sk and action.label_en and action.description_sk and action.description_en, action.id
        assert action.undo_command is None, action.id  # nothing here is reversible
        if action.risk != RiskLevel.SAFE:
            assert action.preview_command, action.id
    reset = _action("net_full_reset")
    assert reset.restart_before_next and reset.exclude_from_select_all and not reset.restarts_pc
    assert _action("quick_assist_launch").exclude_from_select_all  # Review 2 M2-9: opens a window
    assert _action("icon_cache_rebuild").changes_system is False  # a restore point cannot bring a cache back


@pytest.mark.parametrize("action_id", IDS)
def test_m26_actions_never_read_localized_tool_text(action_id):
    action = _action(action_id)
    for text in (action.command, action.preview_command or ""):
        for forbidden in ("Select-String", "-match", "-imatch", "-replace", "-split", ".Message", "[regex]",
                          "Out-String", "bcdedit.exe /enum"):
            assert forbidden not in text, f"{action_id}: {forbidden}"


def test_only_the_network_reset_touches_the_backup_folder_and_it_adds_no_icacls():
    from portablefix.backup_acl import HARDEN_PS, references_backup_dir
    from portablefix.executor import build_execution_plan

    for action in _module().actions:
        assert "icacls" not in action.command, action.id
        assert references_backup_dir(action.command) == (action.id in ("net_full_reset", "net_wifi_restore_after_reset")), action.id
    command = _action("net_full_reset").command
    script = build_execution_plan(command, dry_run=False, harden_backups=True).argv[-1]
    assert script.startswith(HARDEN_PS) and script.index(HARDEN_PS) < script.index(command)


def test_guidance_actions_never_run_the_tools_they_explain():
    for action_id in ("inplace_repair_readiness", "boot_repair_guidance"):
        command = _action(action_id).command
        for forbidden in ("& bcdboot", "& bcdedit", "& mountvol", "& diskpart", "Start-Process", "Invoke-WebRequest",
                          "Set-ItemProperty", "Remove-Item", "[IO.File]::Delete", "Set-Content"):
            assert forbidden not in command, f"{action_id}: {forbidden}"


def test_icon_cache_rebuild_deletes_named_files_only():
    command = _action("icon_cache_rebuild").command
    assert "-Recurse" not in command and "Remove-Item" not in command
    assert "Stop-Process -Name" not in command  # never every session's Explorer


def test_m26_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    scripts = {}
    for a in _module().actions:
        scripts[a.id] = a.command
        if a.preview_command:
            scripts[a.id + ".preview"] = a.preview_command
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    checker = (
        "$s = Get-Content -Raw -Encoding UTF8 -LiteralPath $env:PFSCRIPTS_FILE | ConvertFrom-Json; "
        "foreach ($p in $s.PSObject.Properties) { $t = $null; $e = $null; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseInput($p.Value, [ref]$t, [ref]$e); "
        "foreach ($x in @($e)) { if ($x) { Write-Output ('ERR ' + $p.Name + ': ' + $x.Message) } }; "
        "$ps7 = @($t | Where-Object { [string]$_.Kind -in @('QuestionQuestion','QuestionQuestionEquals','QuestionDot','QuestionLBracket','AndAnd','OrOr') }); "
        "$ps7 += @($ast.FindAll({ param($n) $n.GetType().Name -in @('TernaryExpressionAst','PipelineChainAst') }, $true)); "
        "if ($ps7.Count) { Write-Output ('ERR ' + $p.Name + ': PowerShell 7-only syntax') } }; "
        "Write-Output PARSE_DONE"
    )
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", checker],
        env=dict(os.environ, PFSCRIPTS_FILE=str(scripts_file)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


# --- running the commands against stubs -----------------------------------------

def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _q(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run(tmp_path, script_body, stubs, names, env=None, prelude=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "calls.log"
    lines =["[Console]::OutputEncoding=[Text.Encoding]::UTF8", f"$__pfLog = {_q(str(log))}"]
    lines += [f"$env:{k} = {_q(v)}" for k, v in (env or {}).items()]
    lines += stubs
    lines.append(
        "foreach ($n in " + ", ".join(_q(n) for n in names) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    script = "; ".join(lines) + "; " + prelude + script_body
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a system tool was not stubbed - refusing to run the real one"
    calls = log.read_text(encoding="utf-8-sig").splitlines() if log.exists() else []
    return result, calls


def _logging_stub(name, body="", params="", exe=False):
    """A stub that logs its name (and, for an exe, its arguments) then runs body."""
    if exe:
        return f"function {name} {{ Add-Content -Path $__pfLog -Value ('{name} ' + ($args -join ' ')); {body} }}"
    return (f"function {name} {{ [CmdletBinding()] param({params}) "
            f"Add-Content -Path $__pfLog -Value '{name}'; {body} }}")


# --- in-place repair readiness ---------------------------------------------------

def _readiness(tmp_path, *, build="26100", edition="Professional", itype="Client", free_gb=80,
               cbs=None, dism=None, disabled=(), pending=False):
    win = tmp_path / "win"
    for rel, content in (("Logs/CBS/CBS.log", cbs), ("Logs/DISM/dism.log", dism)):
        if content is not None:
            path = win / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    services = "@(" + ", ".join(_q(s) for s in disabled) + ")" if disabled else "@()"
    stubs = [
        _logging_stub("Get-ItemProperty", params="[string] $LiteralPath, [string] $Name", body=(
            "if ($LiteralPath -like '*\\CurrentVersion') { return [pscustomobject]@{ CurrentBuild = "
            f"{_q(build)}; UBR = 1234; EditionID = {_q(edition)}; InstallationType = {_q(itype)}; "
            "DisplayVersion = '24H2'; ProductName = 'Windows 10 Pro' } }; "
            "if ($LiteralPath -like '*\\Language') { return [pscustomobject]@{ InstallLanguage = '041B' } }; "
            "throw 'Hodnota neexistuje'")),
        _logging_stub("Get-PSDrive", params="[string] $Name, [string] $PSProvider",
                      body=f"[pscustomobject]@{{ Free = [double]{free_gb} * 1GB }}"),
        _logging_stub("Get-Service", params="[string] $Name", body=(
            f"$st = 'Manual'; if ({services} -contains $Name) {{ $st = 'Disabled' }}; "
            "[pscustomobject]@{ Status = 'Running'; StartType = $st }")),
        # The pending-restart keys: present only when the test says so.
        _logging_stub("Get-Item", params="[string] $LiteralPath",
                      body="if ($LiteralPath -like '*\\RebootPending') { [pscustomobject]@{ Name = 'RebootPending' } }"
                      if pending else ""),
    ]
    names = ["Get-ItemProperty", "Get-PSDrive", "Get-Service", "Get-Item"]
    return _run(tmp_path, _action("inplace_repair_readiness").command, stubs, names,
                env={"windir": str(win), "SystemDrive": "C:", "PROCESSOR_ARCHITEW6432": "AMD64"})


def test_readiness_on_a_healthy_windows_11_points_to_dism_and_sfc_first(tmp_path):
    result, _ = _readiness(tmp_path, cbs="2026-11-01 Info CBS nothing to see\n")
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Windows 11 | edition Professional | version 24H2 | build 26100.1234 | AMD64 | installed language sk-SK" in out
    assert "VERDICT: an in-place repair is possible. The logs show no unrepaired corruption" in out
    assert "Fix problems using Windows Update" in out
    assert "language sk-SK and architecture AMD64" in out
    assert "dism.log (last DISM run: repair source missing or blocked): no log" in out
    assert "restart is pending" not in out


def test_readiness_counts_corruption_markers_in_the_servicing_logs(tmp_path):
    cbs = ("2026-11-01 Info CSI 00000012 [SR] Cannot repair member file [l:10]'a.dll'\n"
           "2026-11-01 Info CSI 00000013 (p) CSI Payload Corrupt (n) amd64_x\n"
           "2026-11-01 Info CBS ok\n")
    dism = "2026-11-01 Error DISM Failed to restore the image health. hr:0x800f081f\n"
    result, _ = _readiness(tmp_path, cbs=cbs, dism=dism)
    assert "CBS.log (last SFC run: files it could not repair): 2 marker line(s)" in result.stdout
    assert "dism.log (last DISM run: repair source missing or blocked): 1 marker line(s)" in result.stdout
    assert "logs show corruption DISM/SFC did not fix - it is the next step" in result.stdout


def test_readiness_ignores_markers_of_earlier_runs(tmp_path):
    # Review M12: a later clean SFC / DISM run supersedes the old failure lines.
    cbs = ("2026-10-01 Info CSI 00000001 [SR] Beginning Verify and Repair transaction\n"
           "2026-10-01 Info CSI 00000012 [SR] Cannot repair member file [l:10]'a.dll'\n"
           "2026-11-01 Info CSI 00000020 [SR] Beginning Verify and Repair transaction\n"
           "2026-11-01 Info CSI 00000021 [SR] Verify complete\n")
    dism = ("2026-10-01 Info DISM DISM.EXE: <----- Starting Dism.exe session ----->\n"
            "2026-10-01 Error DISM Failed to restore the image health. hr:0x800f081f\n"
            "2026-11-01 Info DISM DISM.EXE: <----- Starting Dism.exe session ----->\n"
            "2026-11-01 Info DISM The operation completed successfully.\n")
    result, _ = _readiness(tmp_path, cbs=cbs, dism=dism)
    assert "CBS.log (last SFC run: files it could not repair): 0 marker line(s)" in result.stdout
    assert "dism.log (last DISM run: repair source missing or blocked): 0 marker line(s)" in result.stdout
    assert "The logs show no unrepaired corruption" in result.stdout


def test_readiness_names_a_pending_restart_and_old_windows_11_has_no_repair_button(tmp_path):
    result, calls = _readiness(tmp_path, build="22621", pending=True)
    assert "Get-Item" in calls
    assert "NOTE: A restart is pending - restart the PC first" in result.stdout
    assert "older than 23H2 and has no Windows Update repair button" in result.stdout
    assert "Fix problems using Windows Update" not in result.stdout


@pytest.mark.parametrize("kwargs, reason", [
    ({"free_gb": 12}, "Only 12 GB free on C:"),
    ({"itype": "Server"}, "Not a client Windows"),
    ({"edition": "EnterpriseEval"}, "Evaluation edition"),
    ({"build": "9600"}, "Older than Windows 10"),
])
def test_readiness_names_what_blocks_the_repair(tmp_path, kwargs, reason):
    result, _ = _readiness(tmp_path, **kwargs)
    assert result.returncode == 0
    assert "VERDICT: an in-place repair is NOT possible here:" in result.stdout
    assert reason in result.stdout
    assert "Steps (" not in result.stdout


def test_readiness_on_windows_10_with_disabled_update_service(tmp_path):
    result, _ = _readiness(tmp_path, build="19045", disabled=("wuauserv",))
    assert "Service wuauserv: Running, start Disabled" in result.stdout
    assert "NOTE: Service wuauserv is disabled" in result.stdout
    assert "Windows 10 has no Windows Update repair button" in result.stdout


# --- full network reset -----------------------------------------------------------

def _net(tmp_path, *, adapters_throw=False, netcfg_exit=0, wifi=0, wifi_export=True, reg_exit=0, raw_copy_fails=False):
    pdata = tmp_path / "ProgramData"
    pdata.mkdir()
    (pdata / "PortableFix").mkdir()
    store = pdata / "Microsoft" / "Wlansvc" / "Profiles" / "Interfaces" / "{11111111-2222-3333-4444-555555555555}"
    store.mkdir(parents=True)
    for n in range(wifi):
        (store / f"{{AAAA000{n}-0000-0000-0000-000000000000}}.xml").write_text("<WLANProfile/>", encoding="utf-8")
    export = ("$d = [string]($args | Where-Object { $_ -like 'folder=*' } | Select-Object -First 1); "
              f"$d = $d.Substring(7); 1..{wifi} | ForEach-Object {{ Set-Content -LiteralPath (Join-Path $d ('Wi-Fi-Net' + $_ + '.xml')) -Value '<x/>' }}; "
              "$global:LASTEXITCODE = 0") if wifi_export else "$global:LASTEXITCODE = 1"
    stubs = [
        _logging_stub("Get-NetAdapter", body=(
            "throw 'Prístup odmietnutý'" if adapters_throw else
            "[pscustomobject]@{ Name = 'Ethernet'; InterfaceDescription = 'Intel I219'; ifIndex = 7; "
            "MacAddress = '00-11-22-33-44-55'; Status = 'Up' }")),
        _logging_stub("Get-NetIPAddress", body=(
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; IPAddress = '192.168.1.50'; "
            "PrefixLength = 24; PrefixOrigin = 'Manual' }; "
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; IPAddress = 'fe80::1'; "
            "PrefixLength = 64; PrefixOrigin = 'WellKnown' }")),
        _logging_stub("Get-NetIPInterface", body=(
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; AddressFamily = 'IPv4'; Dhcp = 'Disabled' }")),
        _logging_stub("Get-DnsClientServerAddress", body=(
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; AddressFamily = 2; "
            "ServerAddresses = @('192.168.1.1') }")),
        _logging_stub("Get-NetRoute", body=(
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; DestinationPrefix = '0.0.0.0/0'; NextHop = '192.168.1.1' }; "
            "[pscustomobject]@{ InterfaceAlias = 'Ethernet'; InterfaceIndex = 7; DestinationPrefix = '192.168.1.0/24'; NextHop = '0.0.0.0' }")),
        _logging_stub("netcfg.exe", exe=True,
                      body=f"'Odstraňujú sa sieťové zariadenia.'; $global:LASTEXITCODE = {netcfg_exit}"),
        _logging_stub("netsh.exe", exe=True, body=export),
        _logging_stub("ipconfig.exe", exe=True, body="'Konfigurácia IP systému Windows'; $global:LASTEXITCODE = 0"),
        _logging_stub("reg.exe", exe=True, body=(
            f"if ({reg_exit} -eq 0) {{ Set-Content -LiteralPath $args[2] -Value 'Windows Registry Editor' }}; "
            f"$global:LASTEXITCODE = {reg_exit}")),
    ]
    names = ["Get-NetAdapter", "Get-NetIPAddress", "Get-NetIPInterface", "Get-DnsClientServerAddress",
             "Get-NetRoute", "netcfg.exe", "netsh.exe", "ipconfig.exe", "reg.exe"]
    if raw_copy_fails:
        stubs.append(_logging_stub("Copy-Item", params="[string] $LiteralPath, [string] $Destination",
                                   body="throw 'Access denied'"))
        names.append("Copy-Item")
    result, calls = _run(tmp_path, _action("net_full_reset").command, stubs, names,
                         env={"ProgramData": str(pdata)})
    return result, calls, pdata / "PortableFix"


@pytest.mark.parametrize("netcfg_exit", [0, 303136])  # 303136 = NETCFG_S_REBOOT
def test_network_reset_saves_the_configuration_before_netcfg(tmp_path, netcfg_exit):
    result, calls, root = _net(tmp_path, netcfg_exit=netcfg_exit)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[-1] == "netcfg.exe -d"
    assert calls.index("Get-NetAdapter") < calls.index("netcfg.exe -d")
    [saved] = list(root.glob("NetworkReset_*/network_config.json"))
    cfg = json.loads(saved.read_text(encoding="utf-8-sig"))
    assert cfg["Adapters"][0]["Mac"] == "00-11-22-33-44-55"
    assert cfg["Addresses"][0] == {"Interface": "Ethernet", "IfIndex": 7, "Address": "192.168.1.50",
                                   "PrefixLength": 24, "Origin": "Manual"}
    assert cfg["Dns"][0]["Servers"] == ["192.168.1.1"]
    assert [g["Prefix"] for g in cfg["Gateways"]] == ["0.0.0.0/0"]
    assert "1 adapter(s), 1 static IP address(es)" in result.stdout
    assert "enter them again after the restart" in result.stdout
    assert "Odstraňujú sa sieťové zariadenia." in result.stdout
    assert "RESTART NOW" in result.stdout
    assert "No saved Wi-Fi networks found" in result.stdout
    assert not any(c.startswith(("netsh", "ipconfig", "reg")) for c in calls)


def test_network_reset_exports_the_wifi_networks_before_netcfg(tmp_path):
    # Review M5: netcfg -d drops every saved Wi-Fi network with its password.
    result, calls, root = _net(tmp_path, wifi=2)
    assert result.returncode == 0, result.stdout + result.stderr
    [export] = [c for c in calls if c.startswith("netsh.exe")]
    assert export.startswith("netsh.exe wlan export profile key=clear folder=")
    assert calls.index(export) < calls.index("netcfg.exe -d")
    [wifi_dir] = list(root.glob("NetworkReset_*/WiFi"))
    assert len(list(wifi_dir.glob("*.xml"))) == 2
    assert "Exported 2 saved Wi-Fi network(s) of 2 found, WITH THEIR PASSWORDS IN PLAIN TEXT" in result.stdout
    assert f'for %f in ("{wifi_dir}\\*.xml") do netsh wlan add profile filename="%f" user=all' in result.stdout


def test_network_reset_keeps_the_raw_profiles_when_the_wifi_export_fails(tmp_path):
    # Review 2 M2-5: WlanSvc down or the Wi-Fi adapter broken - the usual
    # reason for this reset - must not block it.
    result, calls, root = _net(tmp_path, wifi=1, wifi_export=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: netsh could not export the 1 saved Wi-Fi network(s) (exit code 1" in result.stdout
    [raw] = list(root.glob("NetworkReset_*/WiFi/raw/*.xml"))
    assert raw.name == "11111111-2222-3333-4444-555555555555_{AAAA0000-0000-0000-0000-000000000000}.xml"
    assert calls[-1] == "netcfg.exe -d"


def test_network_reset_refuses_when_neither_export_nor_raw_copy_works(tmp_path):
    result, calls, _ = _net(tmp_path, wifi=1, wifi_export=False, raw_copy_fails=True)
    assert result.returncode == 1
    assert "Could not export the 1 saved Wi-Fi network(s) (netsh wlan export, exit code 1)" in result.stdout
    assert "the network was NOT reset" in result.stdout
    assert not any(c.startswith("netcfg") for c in calls)


def test_network_reset_falls_back_to_ipconfig_and_reg_export_when_cim_fails(tmp_path):
    # Review M5: a broken network CIM provider must not block the reset.
    result, calls, root = _net(tmp_path, adapters_throw=True)
    assert result.returncode == 0, result.stdout + result.stderr
    [folder] = list(root.glob("NetworkReset_*"))
    assert "Konfigurácia IP systému Windows" in (folder / "ipconfig_all.txt").read_text(encoding="utf-8-sig")
    assert (folder / "tcpip_interfaces.reg").exists() and not (folder / "network_config.json").exists()
    reg = next(c for c in calls if c.startswith("reg.exe"))
    assert reg.startswith("reg.exe export HKLM\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters\\Interfaces ")
    assert calls[-1] == "netcfg.exe -d"
    assert "they are in ipconfig_all.txt" in result.stdout


def test_network_reset_does_nothing_when_the_backup_fails(tmp_path):
    result, calls, _ = _net(tmp_path, adapters_throw=True, reg_exit=1)
    assert result.returncode == 1
    assert "the network was NOT reset, nothing changed" in result.stdout
    assert not any(c.startswith("netcfg") for c in calls)


def test_network_reset_fails_on_a_netcfg_error_and_keeps_the_backup(tmp_path):
    result, _, root = _net(tmp_path, netcfg_exit=5)
    assert result.returncode == 1
    assert "netcfg -d failed (exit code 5)" in result.stdout
    assert list(root.glob("NetworkReset_*/network_config.json"))
    assert "RESTART NOW" not in result.stdout


def test_network_reset_preview_changes_nothing(tmp_path):
    preview = _action("net_full_reset").preview_command
    assert "netcfg.exe" not in preview and "New-Item" not in preview and "Set-Content" not in preview
    stubs = [
        _logging_stub("Get-NetAdapter", body="[pscustomobject]@{ Name = 'Wi-Fi' }; [pscustomobject]@{ Name = 'Ethernet' }"),
        _logging_stub("Get-NetIPAddress", body="[pscustomobject]@{ PrefixOrigin = 'Dhcp' }"),
    ]
    store = tmp_path / "pd" / "Microsoft" / "Wlansvc" / "Profiles" / "Interfaces" / "{1}"
    store.mkdir(parents=True)
    (store / "{A}.xml").write_text("<WLANProfile/>", encoding="utf-8")
    result, _ = _run(tmp_path, preview, stubs, ["Get-NetAdapter", "Get-NetIPAddress"],
                     env={"ProgramData": str(tmp_path / "pd")})
    assert result.returncode == 0
    assert "Would save the configuration of 2 network adapter(s) (0 static IP address(es))" in result.stdout
    assert "export the 1 saved Wi-Fi network(s) with their passwords in plain text" in result.stdout


# --- icon cache rebuild -----------------------------------------------------------

def _icon_profile(tmp_path):
    la = tmp_path / "LocalAppData"
    exp = la / "Microsoft" / "Windows" / "Explorer"
    (exp / "sub").mkdir(parents=True)
    for path in (la / "IconCache.db", exp / "iconcache_16.db", exp / "iconcache_32.db",
                 exp / "thumbcache_32.db", exp / "sub" / "iconcache_99.db", la / "keep.db"):
        path.write_bytes(b"x" * 10)
    return la, exp


def _icon(tmp_path, body, prelude="", winlogon_restarts=False):
    la, exp = _icon_profile(tmp_path)
    # winlogon_restarts: the shell comes back by itself on the 2nd look after the stop.
    back = "$global:__pfLooks++; if ($global:__pfLooks -ge 2) { $global:__pfUp = $true }; " if winlogon_restarts else ""
    stubs = [
        "$global:__pfUp = $true; $global:__pfLooks = -1",
        # Explorer of this session (id 11, while it runs) and of another user's session (id 22).
        "function Get-Process { [CmdletBinding()] param([string] $Name) "
        "$me = [Diagnostics.Process]::GetCurrentProcess().SessionId; "
        f"if (-not $global:__pfUp) {{ {back} }}; "
        "if ($global:__pfUp) { [pscustomobject]@{ Id = 11; SessionId = $me } }; [pscustomobject]@{ Id = 22; SessionId = $me + 1 } }",
        "function Stop-Process { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)] $InputObject, [switch] $Force) "
        "process { Add-Content -Path $__pfLog -Value ('Stop-Process ' + $InputObject.Id); "
        "if ($InputObject.Id -eq 11) { $global:__pfUp = $false; $global:__pfLooks = 0 } } }",
        _logging_stub("Start-Process", exe=True, body="$global:__pfUp = $true"),
        "function Start-Sleep { param([int] $Milliseconds) }",
    ]
    names = ["Get-Process", "Stop-Process", "Start-Process", "Start-Sleep"]
    result, calls = _run(tmp_path, body, stubs, names, env={"LOCALAPPDATA": str(la)}, prelude=prelude)
    return result, calls, la, exp


def test_icon_cache_rebuild_deletes_only_the_icon_cache_files_of_this_profile(tmp_path):
    result, calls, la, exp = _icon(tmp_path, _action("icon_cache_rebuild").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (la / "IconCache.db").exists()
    assert not (exp / "iconcache_16.db").exists() and not (exp / "iconcache_32.db").exists()
    # Nothing else, and no recursion into subfolders.
    assert (exp / "thumbcache_32.db").exists() and (exp / "sub" / "iconcache_99.db").exists()
    assert (la / "keep.db").exists()
    # Only this session's Explorer is stopped, then started again.
    assert calls == ["Stop-Process 11", "Start-Process explorer.exe"]
    assert "Deleted 3 of 3 icon cache file(s); in use, skipped: 0; Explorer restart: OK" in result.stdout


def test_icon_cache_rebuild_does_not_start_a_second_explorer(tmp_path):
    # Review M14: winlogon restarts the shell; another explorer.exe would open a window.
    result, calls, la, _ = _icon(tmp_path, _action("icon_cache_rebuild").command, winlogon_restarts=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["Stop-Process 11"]
    assert not (la / "IconCache.db").exists()
    assert "Explorer restart: OK" in result.stdout


@pytest.mark.parametrize("prelude, refusal", [
    (f"$__pfUserSid = '{OTHER_SID}'; ", "Signed-in user differs from the elevated account"),
    ("$__pfUserAdminProt = $true; ", "Administrator Protection is on"),
])
def test_icon_cache_rebuild_refuses_when_the_signed_in_user_is_someone_else(tmp_path, prelude, refusal):
    result, calls, la, exp = _icon(tmp_path, _action("icon_cache_rebuild").command, prelude=prelude)
    assert result.returncode == 1
    assert refusal in result.stdout
    assert calls == []
    assert (la / "IconCache.db").exists() and (exp / "iconcache_16.db").exists()


def test_icon_cache_rebuild_with_no_cache_files_restarts_nothing(tmp_path):
    la = tmp_path / "empty"
    la.mkdir()
    stubs = [_logging_stub("Get-Process", params="[string] $Name"), _logging_stub("Start-Process", exe=True)]
    result, calls = _run(tmp_path, _action("icon_cache_rebuild").command, stubs, ["Get-Process", "Start-Process"],
                         env={"LOCALAPPDATA": str(la)})
    assert result.returncode == 0
    assert "No icon cache files found" in result.stdout
    assert calls == []


def test_icon_cache_preview_lists_the_files_and_deletes_nothing(tmp_path):
    result, calls, la, exp = _icon(tmp_path, _action("icon_cache_rebuild").preview_command)
    assert result.returncode == 0
    assert "Would delete 3 icon cache file(s)" in result.stdout
    assert calls == []
    assert (la / "IconCache.db").exists() and (exp / "iconcache_16.db").exists()


# --- boot repair guidance ----------------------------------------------------------

def _boot(tmp_path, *, firmware=2, esp_disk=0):
    parts = [
        "[pscustomobject]@{ DiskNumber = 0; PartitionNumber = 3; DriveLetter = [char]'C'; GptType = '{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}'; Size = 200GB; IsActive = $false }",
    ]
    if esp_disk is not None:
        parts.append(f"[pscustomobject]@{{ DiskNumber = {esp_disk}; PartitionNumber = 1; DriveLetter = [char]0; "
                     f"GptType = '{ESP_GUID}'; Size = 100MB; IsActive = $false }}")
    stubs = [
        _logging_stub("Get-ItemProperty", params="[string] $LiteralPath, [string] $Name",
                      body=f"[pscustomobject]@{{ PEFirmwareType = {firmware} }}"),
        _logging_stub("Get-Partition", body="; ".join(parts)),
        _logging_stub("bcdboot", exe=True), _logging_stub("bcdedit", exe=True), _logging_stub("mountvol", exe=True),
    ]
    names = ["Get-ItemProperty", "Get-Partition", "bcdboot", "bcdedit", "mountvol"]
    return _run(tmp_path, _action("boot_repair_guidance").command, stubs, names,
                env={"SystemRoot": "C:\\Windows", "SystemDrive": "C:"})


def test_boot_guidance_prints_uefi_bcdboot_steps_and_runs_nothing(tmp_path):
    result, calls = _boot(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Firmware: UEFI" in out
    assert "Windows partition: disk 0, partition 3 (C:)" in out
    assert "EFI system partition: disk 0, partition 1, 100 MB" in out
    assert "bcdboot C:\\Windows /s S: /f UEFI" in out and "mountvol S: /s" in out
    assert "bcdedit /export C:\\bcd_backup" in out
    assert "WARNING" not in out and "NOTE" not in out
    assert calls == ["Get-ItemProperty", "Get-Partition"]  # never bcdboot, bcdedit or mountvol


def test_boot_guidance_warns_about_a_missing_or_foreign_esp(tmp_path):
    result, _ = _boot(tmp_path, esp_disk=None)
    assert "WARNING: UEFI firmware but no EFI system partition found" in result.stdout
    result, _ = _boot(tmp_path / "b", esp_disk=1)
    assert "NOTE: the EFI system partition is on another disk than Windows" in result.stdout


def test_boot_guidance_for_bios_uses_the_bios_target(tmp_path):
    result, _ = _boot(tmp_path, firmware=1, esp_disk=None)
    assert "Firmware: BIOS" in result.stdout
    assert "bcdboot C:\\Windows /s C: /f BIOS" in result.stdout
    assert "WARNING" not in result.stdout


def test_boot_guidance_uses_the_real_system_drive(tmp_path):
    # Review M17: no hard-coded C: in the bcdedit backup line.
    stubs = [_logging_stub("Get-ItemProperty", params="[string] $LiteralPath, [string] $Name",
                           body="[pscustomobject]@{ PEFirmwareType = 2 }"),
             _logging_stub("Get-Partition", body="throw 'Prístup odmietnutý'")]
    result, _ = _run(tmp_path, _action("boot_repair_guidance").command, stubs, ["Get-ItemProperty", "Get-Partition"],
                     env={"SystemRoot": "D:\\Windows", "SystemDrive": "D:"})
    assert "bcdedit /export D:\\bcd_backup" in result.stdout and "C:\\" not in result.stdout


# --- Quick Assist launcher (proposal P-15) ------------------------------------------

def _quick_assist(tmp_path, *, installed=True, prelude=""):
    pkg = ("[pscustomobject]@{ Name = 'MicrosoftCorporationII.QuickAssist'; Version = '2.0.32.0' }"
           if installed else "")
    stubs = [
        _logging_stub("Get-AppxPackage", params="[string] $Name, [string] $User",
                      body=f"Add-Content -Path $__pfLog -Value ('user=' + $User + ' name=' + $Name); {pkg}"),
        _logging_stub("Start-Process", exe=True),
    ]
    return _run(tmp_path, _action("quick_assist_launch").command, stubs, ["Get-AppxPackage", "Start-Process"],
                prelude=prelude)


def test_quick_assist_starts_when_installed_for_the_signed_in_user(tmp_path):
    me = "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"
    result, calls = _quick_assist(tmp_path, prelude=f"$__pfUserSid = {me}; ")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[0] == "Get-AppxPackage" and calls[1].startswith("user=S-1-5-")
    assert calls[2:] == [
                     "Start-Process ms-quick-assist: -ErrorAction Stop"]
    assert "Quick Assist is installed (version 2.0.32.0)" in result.stdout
    assert "Quick Assist started" in result.stdout


def test_quick_assist_missing_says_how_to_get_it_and_starts_nothing(tmp_path):
    result, calls = _quick_assist(tmp_path, installed=False)
    assert result.returncode == 1
    assert not any(c.startswith("Start-Process") for c in calls)
    assert "Quick Assist is NOT installed" in result.stdout
    assert "Microsoft Store" in result.stdout and "9P7BP5VNWKX5" in result.stdout


def test_quick_assist_does_not_launch_in_another_account_than_the_signed_in_user(tmp_path):
    # Review 2 M2-9: Start-Process would open it in PortableFix's account.
    result, calls = _quick_assist(tmp_path, prelude=f"$__pfUserSid = '{OTHER_SID}'; ")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(c.startswith("Start-Process") for c in calls)
    assert "Ctrl+Windows+Q" in result.stdout


# --- Wi-Fi restore after a network reset (Review 2 M2-8) ---------------------------

def _wifi_restore(tmp_path, field="command", add_exit=0, exports=("NetworkReset_20261201_100000",
                                                                    "NetworkReset_20261220_100000")):
    pdata = tmp_path / "ProgramData"
    for name in exports:
        wifi = pdata / "PortableFix" / name / "WiFi"
        wifi.mkdir(parents=True)
        (wifi / f"Wi-Fi-{name[-6:]}.xml").write_text("<keyMaterial>secret</keyMaterial>", encoding="utf-8")
        (wifi.parent / "network_config.json").write_text("{}", encoding="utf-8")
    stubs = [_logging_stub("netsh.exe", exe=True, body=f"$global:LASTEXITCODE = {add_exit}")]
    (pdata / "PortableFix").mkdir(parents=True, exist_ok=True)
    result, calls = _run(tmp_path, getattr(_action("net_wifi_restore_after_reset"), field), stubs, ["netsh.exe"],
                         env={"ProgramData": str(pdata)})
    return result, calls, pdata / "PortableFix"


def test_wifi_restore_adds_the_newest_export_and_deletes_every_plain_text_export(tmp_path):
    result, calls, root = _wifi_restore(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    [add] = [c for c in calls if c.startswith("netsh.exe")]
    assert add.startswith("netsh.exe wlan add profile filename=") and "NetworkReset_20261220_100000" in add
    assert add.endswith("user=all")
    assert not list(root.glob("NetworkReset_*/WiFi"))
    assert len(list(root.glob("NetworkReset_*/network_config.json"))) == 2


def test_wifi_restore_keeps_the_export_when_a_network_cannot_be_added(tmp_path):
    result, _, root = _wifi_restore(tmp_path, add_exit=1)
    assert result.returncode == 1
    assert len(list(root.glob("NetworkReset_*/WiFi/*.xml"))) == 2


def test_wifi_restore_without_any_export_does_nothing(tmp_path):
    result, calls, _ = _wifi_restore(tmp_path, exports=())
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(c.startswith("netsh") for c in calls)
    preview, calls, _ = _wifi_restore(tmp_path / "p", field="preview_command")
    assert preview.returncode == 0 and "Would add 1 Wi-Fi network(s)" in preview.stdout
    assert not any(c.startswith("netsh") for c in calls)


def test_wifi_restore_preview_skips_a_linked_reset_folder_like_the_run(tmp_path):
    victim = tmp_path / "victim"
    (victim / "WiFi").mkdir(parents=True)
    base = tmp_path / "ProgramData" / "PortableFix"
    base.mkdir(parents=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(base / "NetworkReset_20261231_100000"), str(victim)],
                   check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    preview, _, _ = _wifi_restore(tmp_path, field="preview_command")
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "NetworkReset_20261220_100000" in preview.stdout
    assert "2 network reset(s)" in preview.stdout


def test_wifi_restore_never_follows_a_junction(tmp_path):
    import subprocess as sp

    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.xml").write_text("x", encoding="utf-8")
    pdata = tmp_path / "ProgramData" / "PortableFix" / "NetworkReset_20261222_100000"
    pdata.mkdir(parents=True)
    sp.run(["cmd", "/c", "mklink", "/J", str(pdata / "WiFi"), str(victim)], check=True, capture_output=True,
           creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
    result, _, _ = _wifi_restore(tmp_path, exports=())
    assert (victim / "keep.xml").exists(), result.stdout + result.stderr


# --- OneDrive client reset (wave 3 WP4, action 9) -------------------------------------

ELEVATED = "(New-Object Security.Principal.WindowsPrincipal($me)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"


def _onedrive(tmp_path, *, elevated=False, comes_back=True, prelude=None, field="command"):
    profile = tmp_path / "profile"
    exe = profile / "AppData" / "Local" / "Microsoft" / "OneDrive" / "onedrive.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    script = getattr(_action("onedrive_reset_client"), field)
    assert ELEVATED in script
    script = script.replace(ELEVATED, "$true" if elevated else "$false")
    back = "[pscustomobject]@{ Name = 'OneDrive' }" if comes_back else ""
    stubs = [
        _logging_stub("Start-Process", params="[string] $FilePath, $ArgumentList, [switch] $PassThru",
                      body="Add-Content -Path $__pfLog -Value ('args=' + ($ArgumentList -join ' ')); "
                           "$o = [pscustomobject]@{}; $o | Add-Member ScriptMethod WaitForExit { param($ms) $true }; $o"),
        _logging_stub("Get-Process", params="$Name", body=back),
        _logging_stub("Start-Sleep", params="$Seconds"),
    ]
    if prelude is None:
        prelude = f"$__pfUserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; $__pfUserProfile = {_q(str(profile))}; "
    result, calls = _run(tmp_path, script, stubs, ["Start-Process", "Get-Process", "Start-Sleep"], prelude=prelude)
    return result, calls, exe


def test_onedrive_reset_refuses_when_the_process_user_is_not_the_signed_in_user(tmp_path):
    result, calls, _ = _onedrive(tmp_path, prelude=f"$__pfUserSid = '{OTHER_SID}'; ")
    assert result.returncode == 1
    assert "is not the account PortableFix runs as" in result.stdout and "Nothing was changed" in result.stdout
    assert not any(c.startswith("Start-Process") for c in calls)


def test_onedrive_reset_from_an_elevated_portablefix_only_prints_the_command(tmp_path):
    result, calls, exe = _onedrive(tmp_path, elevated=True)
    assert result.returncode == 1
    assert f'"{exe}" /reset' in result.stdout and "Windows+R" in result.stdout
    assert not any(c.startswith("Start-Process") for c in calls)


def test_onedrive_reset_runs_and_waits_for_onedrive(tmp_path):
    result, calls, _ = _onedrive(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.count("Start-Process") == 1 and "args=/reset" in calls
    assert "OneDrive is running again." in result.stdout and "metered" in result.stdout


def test_onedrive_reset_starts_onedrive_when_it_does_not_come_back(tmp_path):
    result, calls, _ = _onedrive(tmp_path, comes_back=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.count("Start-Process") == 2 and calls.count("Start-Sleep") == 24
    assert "started it now" in result.stdout


def test_onedrive_reset_flags_and_preview(tmp_path):
    action = _action("onedrive_reset_client")
    assert action.exclude_from_select_all and action.needs_internet and action.changes_system is False
    assert "metered" in action.description_en and "meran" in action.description_sk
    result, calls, exe = _onedrive(tmp_path, field="preview_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert f'Would run: "{exe}" /reset' in result.stdout and not calls


def test_readiness_does_not_call_unreadable_logs_clean(tmp_path):
    # A folder where the log should be: it exists and cannot be read.
    (tmp_path / "win" / "Logs" / "CBS" / "CBS.log").mkdir(parents=True)
    result, _ = _readiness(tmp_path)
    assert "could not be read (needs administrator)" in result.stdout
    assert "no unrepaired corruption" not in result.stdout
    assert "a log could not be read" in result.stdout

"""m26_repair_tools (research P2/P4): in-place repair readiness, full network
reset, icon cache rebuild and boot repair guidance.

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
IDS = ["inplace_repair_readiness", "net_full_reset", "icon_cache_rebuild", "boot_repair_guidance"]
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
        "icon_cache_rebuild": RiskLevel.MODERATE,
        "boot_repair_guidance": RiskLevel.SAFE,
    }
    for action in module.actions:
        assert action.label_sk and action.label_en and action.description_sk and action.description_en, action.id
        assert action.undo_command is None, action.id  # nothing here is reversible
        if action.risk != RiskLevel.SAFE:
            assert action.preview_command, action.id
    reset = _action("net_full_reset")
    assert reset.restart_before_next and reset.exclude_from_select_all and not reset.restarts_pc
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
        assert references_backup_dir(action.command) == (action.id == "net_full_reset"), action.id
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
               cbs=None, dism=None, disabled=()):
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
    ]
    names = ["Get-ItemProperty", "Get-PSDrive", "Get-Service"]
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
    assert "dism.log (repair source missing or blocked): no log" in out


def test_readiness_counts_corruption_markers_in_the_servicing_logs(tmp_path):
    cbs = ("2026-11-01 Info CSI 00000012 [SR] Cannot repair member file [l:10]'a.dll'\n"
           "2026-11-01 Info CSI 00000013 (p) CSI Payload Corrupt (n) amd64_x\n"
           "2026-11-01 Info CBS ok\n")
    dism = "2026-11-01 Error DISM Failed to restore the image health. hr:0x800f081f\n"
    result, _ = _readiness(tmp_path, cbs=cbs, dism=dism)
    assert "CBS.log (files SFC/DISM could not repair): 2 marker line(s)" in result.stdout
    assert "dism.log (repair source missing or blocked): 1 marker line(s)" in result.stdout
    assert "logs show corruption DISM/SFC did not fix - it is the next step" in result.stdout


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

def _net(tmp_path, *, adapters_throw=False, netcfg_exit=0):
    pdata = tmp_path / "ProgramData"
    pdata.mkdir()
    (pdata / "PortableFix").mkdir()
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
    ]
    names = ["Get-NetAdapter", "Get-NetIPAddress", "Get-NetIPInterface", "Get-DnsClientServerAddress",
             "Get-NetRoute", "netcfg.exe"]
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


def test_network_reset_does_nothing_when_the_backup_fails(tmp_path):
    result, calls, _ = _net(tmp_path, adapters_throw=True)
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
    result, _ = _run(tmp_path, preview, stubs, ["Get-NetAdapter", "Get-NetIPAddress"])
    assert result.returncode == 0
    assert "Would save the configuration of 2 network adapter(s) (0 static IP address(es))" in result.stdout


# --- icon cache rebuild -----------------------------------------------------------

def _icon_profile(tmp_path):
    la = tmp_path / "LocalAppData"
    exp = la / "Microsoft" / "Windows" / "Explorer"
    (exp / "sub").mkdir(parents=True)
    for path in (la / "IconCache.db", exp / "iconcache_16.db", exp / "iconcache_32.db",
                 exp / "thumbcache_32.db", exp / "sub" / "iconcache_99.db", la / "keep.db"):
        path.write_bytes(b"x" * 10)
    return la, exp


def _icon(tmp_path, body, prelude=""):
    la, exp = _icon_profile(tmp_path)
    stubs = [
        # Explorer of this session (id 11) and of another user's session (id 22).
        "function Get-Process { [CmdletBinding()] param([string] $Name) "
        "$me = [Diagnostics.Process]::GetCurrentProcess().SessionId; "
        "[pscustomobject]@{ Id = 11; SessionId = $me }; [pscustomobject]@{ Id = 22; SessionId = $me + 1 } }",
        "function Stop-Process { [CmdletBinding()] param([Parameter(ValueFromPipeline = $true)] $InputObject, [switch] $Force) "
        "process { Add-Content -Path $__pfLog -Value ('Stop-Process ' + $InputObject.Id) } }",
        _logging_stub("Start-Process", exe=True),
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

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m09_tuning" / "actions.yaml"


def test_m09_catalog_loads_23_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m09_tuning"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 23


def test_m09_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert len(by_risk[RiskLevel.SAFE]) == 8
    assert len(by_risk[RiskLevel.MODERATE]) == 13
    assert len(by_risk[RiskLevel.REQUIRES_REBOOT]) == 2
    assert RiskLevel.DESTRUCTIVE not in by_risk


def test_m09_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "tune_power_plan_report",
        "tune_power_high_performance",
        "tune_ultimate_performance_power_plan",
        "tune_gpu_hardware_scheduling",
        "tune_foreground_priority",
        "tune_disable_game_dvr",
        "tune_startup_apps_report",
        "tune_visual_effects_performance",
        "tune_end_task_taskbar",
        "tune_sticky_keys_disable",
        "tune_classic_context_menu",
        "tune_pause_background_services",
        "tune_bluetooth_service_restart",
        "tune_audio_service_restart",
        "tune_camera_service_restart",
        "tune_memory_usage_report",
        "tune_clear_working_sets",
        "tune_path_sanity_report",
        "storage_sense_report",
        "storage_sense_enable",
        "game_anticheat_readiness_report",
        "game_settings_report",
        "tune_memory_integrity_off_for_gaming",
    }


def test_m09_catalog_memory_actions_are_safe_and_undoless():
    # Both are non-destructive: the report only reads state, and the
    # working-set trim is a transient OS-level hint (processes reclaim
    # memory as needed) - neither persists anything worth undoing.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("tune_memory_usage_report", "tune_clear_working_sets"):
        assert by_id[action_id].risk == RiskLevel.SAFE, action_id
        assert by_id[action_id].undo_command is None, action_id


def test_m09_clear_working_sets_calls_empty_working_set(tmp_path):
    # `$p.MinWorkingSet = $p.MinWorkingSet` re-applied the current limits
    # and emptied nothing; the "freed MB" delta over 300 ms was noise.
    action = _action("tune_clear_working_sets")
    assert "EmptyWorkingSet" in action.command and "psapi.dll" in action.command
    for gone in ("MinWorkingSet", "FreePhysicalMemory", "MB change"):
        assert gone not in action.command, gone
    assert "LanguageMode" in action.command
    script = (
        "function Get-Process { [CmdletBinding()] param() [Diagnostics.Process]::GetCurrentProcess() }; "
        "if ((Get-Command Get-Process | Select-Object -First 1).CommandType -ne 'Function') { exit 97 }; "
        + action.command
    )
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Emptied the working set of 1 process(es); 0 skipped" in result.stdout


def test_m09_catalog_new_service_restart_actions_have_no_undo_and_verify_success():
    # Stop-Service/Start-Service silently no-op without administrator - each
    # new service-restart action must check actual post-restart status
    # rather than claim success on a no-op (same pattern already required
    # of tune_pause_background_services). None have a meaningful undo -
    # "restart the service again" is its own undo.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in (
        "tune_bluetooth_service_restart",
        "tune_audio_service_restart",
        "tune_camera_service_restart",
    ):
        action = by_id[action_id]
        assert action.risk == RiskLevel.MODERATE, action_id
        assert action.undo_command is None, action_id
        assert "exit 1" in action.command, action_id


def test_m09_catalog_undo_commands_on_all_moderate_and_reboot_actions():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for undoable in (
        "tune_power_high_performance",
        "tune_ultimate_performance_power_plan",
        "tune_gpu_hardware_scheduling",
        "tune_foreground_priority",
        "tune_disable_game_dvr",
        "tune_visual_effects_performance",
        "tune_end_task_taskbar",
        "tune_sticky_keys_disable",
        "tune_classic_context_menu",
        "tune_pause_background_services",
        "storage_sense_enable",
        "tune_memory_integrity_off_for_gaming",
    ):
        # has_undo: the migrated registry tweaks (research G10) generate
        # their undo from the state they capture instead of an undo_command.
        assert by_id[undoable].has_undo, undoable
    assert by_id["tune_power_plan_report"].undo_command is None
    assert by_id["tune_startup_apps_report"].undo_command is None


def test_m09_catalog_new_tweaks_capture_state_on_every_run():
    # These three used to keep one backup in %ProgramData% (first "only on
    # first run", later "always overwrite"); as ops (research G10) every run
    # captures its own state file, so neither loss can happen.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("tune_gpu_hardware_scheduling", "tune_foreground_priority", "tune_disable_game_dvr"):
        action = by_id[action_id]
        assert action.ops and action.undo_command is None, action_id
        assert "ProgramData" not in action.command, action_id


def test_m09_catalog_power_undo_falls_back_to_balanced_plan():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "381b4222-f694-41f0-9685-ff5bb260df2e" in by_id["tune_power_high_performance"].undo_command


def test_m09_catalog_pause_services_verifies_the_stop_actually_worked():
    # Stop-Service/Start-Service on WSearch/SysMain silently no-op without
    # administrator - the command must check the service's actual status
    # afterward and fail rather than claim success on a no-op.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "tune_pause_background_services")
    assert action.risk == RiskLevel.MODERATE
    assert "$svc.Refresh()" in action.command
    assert "-eq 'Stopped'" in action.command
    assert "exit 1" in action.command
    assert "$svc.Refresh()" in action.undo_command
    assert "throw 'see the message above'" in action.undo_command


def test_m09_catalog_path_sanity_report_is_read_only():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    action = by_id["tune_path_sanity_report"]
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None
    command = action.command
    assert "GetEnvironmentVariable('Path','Machine')" in command
    assert "GetEnvironmentVariable('Path','User')" in command
    assert "2047" in command
    assert "MISSING: " in command and "DUPLICATE: " in command
    assert "SetEnvironmentVariable" not in command


def test_m09_catalog_ultimate_plan_is_found_by_saved_guid_not_localized_name():
    # powercfg prints plan names in the Windows display language, so matching
    # 'Ultimate Performance' in "powercfg /list" never matched on e.g. Slovak
    # Windows and every run duplicated the plan again. The GUID of the plan
    # this action creates is remembered instead and reused while
    # "powercfg /query <guid>" still finds it.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "tune_ultimate_performance_power_plan")
    command = action.command
    assert "ultimate_plan_guid.txt" in command
    assert "Select-String 'Ultimate Performance'" not in command
    assert "powercfg /list" not in command
    assert "powercfg /query $saved" in command
    assert "-duplicatescheme e9a42b02-d5df-448d-aa00-03f14749eb61" in command
    # The template GUID itself must never be taken for the new plan's GUID.
    assert "Where-Object { $_ -ne 'e9a42b02-d5df-448d-aa00-03f14749eb61' }" in command
    assert "New-Item -ItemType Directory -Force -Path (Split-Path $gf)" in command
    assert command.index("powercfg /query") < command.index("-duplicatescheme") < command.index("powercfg /setactive")
    # Undo still just returns to Balanced; it leaves the saved plan in place
    # so a later run reuses it instead of creating yet another copy.
    assert action.undo_command == "powercfg /setactive 381b4222-f694-41f0-9685-ff5bb260df2e"


# --- G31 Storage Sense ---------------------------------------------------------
#
# storage_sense_report / storage_sense_enable (and its undo and preview) run
# for real in PowerShell against an in-memory registry: every registry
# cmdlet they use is a stub function (functions win over cmdlets in command
# lookup) that loads and saves the fake hive from a JSON file, so an enable
# and the following undo see the same state. File system paths go through to
# the real cmdlets - the backup lands in a temporary %ProgramData%. The
# script refuses to run (exit 97) unless every stubbed name resolves to the
# stub, so a test can never touch the host registry.

SS_KEY = "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\StorageSense\\Parameters\\StoragePolicy"
SS_POLICY = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\StorageSense"
TECH = ("PC\\technik", "S-1-5-21-1000-2000-3000-1001")
STUB_GUARD_EXIT = 97
WANT = {"01": ("DWord", 1), "2048": ("DWord", 30), "04": ("DWord", 1), "08": ("DWord", 1),
        "256": ("DWord", 30), "32": ("DWord", 0)}

SS_STUBS = r"""
function Load-PfReg { $global:PFR = @{}; $j = Microsoft.PowerShell.Management\Get-Content -Raw -LiteralPath $env:PF_REGFILE | ConvertFrom-Json; foreach ($k in $j.PSObject.Properties) { $vals = [ordered]@{}; foreach ($v in $k.Value.values.PSObject.Properties) { $vals[$v.Name] = @([string]$v.Value.kind, $v.Value.value) }; $global:PFR[$k.Name] = @{ values = $vals; sub = [int]$k.Value.sub } } }
function Save-PfReg { $o = [ordered]@{}; foreach ($k in $global:PFR.Keys) { $vals = [ordered]@{}; foreach ($n in $global:PFR[$k].values.Keys) { $vals[$n] = @{ kind = $global:PFR[$k].values[$n][0]; value = $global:PFR[$k].values[$n][1] } }; $o[$k] = @{ values = $vals; sub = $global:PFR[$k].sub } }; ConvertTo-Json -InputObject $o -Depth 6 | Microsoft.PowerShell.Management\Set-Content -LiteralPath $env:PF_REGFILE -Encoding UTF8 }
function Typed-PfVal($kind, $val) { switch ($kind) { 'DWord' { [int]$val } 'QWord' { [int64]$val } 'Binary' { ,([byte[]]@($val)) } 'MultiString' { ,([string[]]@($val)) } default { $val } } }
function Log-Pf([string]$m) { Microsoft.PowerShell.Management\Add-Content -LiteralPath $env:PF_LOGFILE -Value $m }
function Pf-IsReg([string]$p) { ($p -like 'HK*:*') -or ($p -like 'Registry::*') }
function Test-Path { [CmdletBinding()] param([Parameter(Position = 0)] [string] $Path, [string] $LiteralPath) $p = $(if ($LiteralPath) { $LiteralPath } else { $Path }); if (Pf-IsReg $p) { Load-PfReg; $global:PFR.ContainsKey($p) } else { Microsoft.PowerShell.Management\Test-Path -LiteralPath $p } }
function Get-Item { [CmdletBinding()] param([string] $LiteralPath) Load-PfReg; if (-not $global:PFR.ContainsKey($LiteralPath)) { throw [System.Management.Automation.ItemNotFoundException]::new('Nenájdené.') }; $o = [pscustomobject]@{ KeyPath = $LiteralPath; SubKeyCount = $global:PFR[$LiteralPath].sub }; $o | Add-Member ScriptMethod GetValueNames { Load-PfReg; ,([string[]]@($global:PFR[$this.KeyPath].values.Keys)) }; $o | Add-Member ScriptMethod GetValue { param($n, $d, $opt) Load-PfReg; $e = $global:PFR[$this.KeyPath].values[$n]; if ($null -eq $e) { return $d }; Typed-PfVal $e[0] $e[1] }; $o | Add-Member ScriptMethod GetValueKind { param($n) Load-PfReg; $global:PFR[$this.KeyPath].values[$n][0] }; $o }
function Get-ItemProperty { [CmdletBinding()] param([string] $LiteralPath) Load-PfReg; if (-not $global:PFR.ContainsKey($LiteralPath)) { return }; $h = [ordered]@{}; foreach ($n in $global:PFR[$LiteralPath].values.Keys) { $h[$n] = Typed-PfVal $global:PFR[$LiteralPath].values[$n][0] $global:PFR[$LiteralPath].values[$n][1] }; [pscustomobject]$h }
function New-Item { [CmdletBinding()] param([Parameter(Position = 0)] [string] $Path, [string] $ItemType, [switch] $Force) if (Pf-IsReg $Path) { Load-PfReg; Log-Pf ('New-Item ' + $Path); if (-not $global:PFR.ContainsKey($Path)) { $global:PFR[$Path] = @{ values = [ordered]@{}; sub = 0 } }; Save-PfReg; [pscustomobject]@{ Path = $Path } } else { Microsoft.PowerShell.Management\New-Item -Path $Path -ItemType $ItemType -Force:$Force } }
function New-ItemProperty { [CmdletBinding()] param([string] $LiteralPath, [string] $Name, $Value, [string] $PropertyType, [switch] $Force) Load-PfReg; Log-Pf ('New-ItemProperty ' + $Name + ' ' + $PropertyType); if ($env:PF_FAIL_NAME -eq $Name) { throw [System.UnauthorizedAccessException]::new('Prístup odmietnutý.') }; if ($env:PF_IGNORE_NAME -eq $Name) { return }; if (-not $global:PFR.ContainsKey($LiteralPath)) { throw [System.Management.Automation.ItemNotFoundException]::new('Nenájdené.') }; $v = $Value; if ($v -is [array]) { $v = @($v | ForEach-Object { $_ }) }; $global:PFR[$LiteralPath].values[$Name] = @($PropertyType, $v); Save-PfReg; [pscustomobject]@{ Name = $Name } }
function Remove-ItemProperty { [CmdletBinding()] param([string] $LiteralPath, [string] $Name) Load-PfReg; Log-Pf ('Remove-ItemProperty ' + $Name); $global:PFR[$LiteralPath].values.Remove($Name); Save-PfReg }
function Remove-Item { [CmdletBinding()] param([string] $LiteralPath, [switch] $Force) if (Pf-IsReg $LiteralPath) { Load-PfReg; Log-Pf ('Remove-Item ' + $LiteralPath); $global:PFR.Remove($LiteralPath); Save-PfReg } else { Microsoft.PowerShell.Management\Remove-Item -LiteralPath $LiteralPath -Force:$Force } }
function icacls { Log-Pf ('icacls ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }
function Pf-WindowsIdentity { if (-not $env:PF_WHO_NAME) { throw [System.Security.SecurityException]::new('Prístup odmietnutý.') }; [pscustomobject]@{ Name = $env:PF_WHO_NAME; User = [pscustomobject]@{ Value = $env:PF_WHO_SID } } }
function Get-CimInstance { [CmdletBinding()] param([string] $ClassName) [pscustomobject]@{ UserName = $env:PF_CONSOLE_USER } }
foreach ($n in 'Test-Path', 'Get-Item', 'Get-ItemProperty', 'New-Item', 'New-ItemProperty', 'Remove-ItemProperty', 'Remove-Item', 'icacls', 'Pf-WindowsIdentity', 'Get-CimInstance') { if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') { exit 97 } }
"""

# [Security.Principal.WindowsIdentity]::GetCurrent() is a .NET static call a
# PowerShell function cannot shadow, so the harness swaps exactly that call
# for a stub; with_identity_stub() refuses a command that reads the identity
# any other way.
IDENTITY_CALL = "[Security.Principal.WindowsIdentity]::GetCurrent()"


def with_identity_stub(command: str) -> str:
    assert IDENTITY_CALL in command
    stubbed = command.replace(IDENTITY_CALL, "(Pf-WindowsIdentity)")
    assert "WindowsIdentity]" not in stubbed and "whoami" not in stubbed
    return stubbed


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _reg(user=None, user_sub=0, policy=None) -> dict:
    """user/policy: {name: (kind, value)} or None = key absent."""
    reg = {}
    if user is not None:
        reg[SS_KEY] = {"values": {n: {"kind": k, "value": v} for n, (k, v) in user.items()}, "sub": user_sub}
    if policy is not None:
        reg[SS_POLICY] = {"values": {n: {"kind": k, "value": v} for n, (k, v) in policy.items()}, "sub": 0}
    return reg


def _as_state(values: dict) -> dict:
    return {n: [k, v] for n, (k, v) in values.items()}


class _StorageSenseRig:
    def __init__(self, tmp_path, reg, who=TECH, console=None):
        self.regfile = tmp_path / "reg.json"
        self.logfile = tmp_path / "calls.log"
        self.program_data = tmp_path / "ProgramData"
        self.program_data.mkdir(exist_ok=True)
        self.regfile.write_text(json.dumps(reg), encoding="utf-8")
        self.logfile.write_text("", encoding="utf-8")
        self.who = who
        self.console = console if console is not None else (who[0] if who else "")

    @property
    def backup(self) -> Path:
        return self.program_data / "PortableFix" / f"storage_sense_backup_{(self.who or TECH)[1]}.json"

    def run(self, command, fail_name="", ignore_name="", prelude=""):
        """prelude: the executor's $__pfUserHive/$__pfUserSid assignments
        (research G25), empty when PortableFix runs without one."""
        command = prelude + command
        env_vars = {
            "ProgramData": str(self.program_data), "PF_REGFILE": str(self.regfile), "PF_LOGFILE": str(self.logfile),
            "PF_WHO_NAME": self.who[0] if self.who else "", "PF_WHO_SID": self.who[1] if self.who else "",
            "PF_CONSOLE_USER": self.console, "PF_FAIL_NAME": fail_name, "PF_IGNORE_NAME": ignore_name,
            "USERDOMAIN": "PC", "USERNAME": "technik",
        }
        # Set inside the script, not in the child's environment: Windows
        # PowerShell cannot start with some system variables redirected.
        prelude = "\n".join(f"$env:{k} = {_ps_quote(v)}" for k, v in env_vars.items())
        script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + prelude + "\n" + SS_STUBS + "\n" + with_identity_stub(command)
        result = subprocess.run(
            [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
            env=dict(os.environ), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert result.returncode != STUB_GUARD_EXIT, "a registry cmdlet was not stubbed - refusing to run the real one"
        return result

    def state(self) -> dict:
        raw = json.loads(self.regfile.read_text(encoding="utf-8-sig"))
        return {k: {n: [e["kind"], e["value"]] for n, e in v["values"].items()} for k, v in raw.items()}

    def calls(self) -> list:
        return self.logfile.read_text(encoding="utf-8-sig").splitlines()


def _verdict(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_m09_storage_sense_actions_tiers_and_undo():
    report = _action("storage_sense_report")
    assert report.risk == RiskLevel.SAFE
    assert report.undo_command is None and report.preview_command is None
    enable = _action("storage_sense_enable")
    assert enable.risk == RiskLevel.MODERATE
    assert enable.undo_command and enable.preview_command


def test_m09_storage_sense_report_and_preview_are_read_only():
    for script in (_action("storage_sense_report").command, _action("storage_sense_enable").preview_command):
        for verb in ("Set-", "New-Item", "Remove-", "reg add", "reg delete", "icacls"):
            assert verb not in script, verb


def test_m09_storage_sense_enable_locks_down_the_backup_folder_before_writing():
    # The central prelude (backup_acl.HARDEN_PS) locks the folder to
    # SYSTEM/Administrators before the command runs, so a standard user
    # cannot plant a backup the elevated undo would replay; no per-action
    # icacls re-grants the invoking user.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    command = _action("storage_sense_enable").command
    assert "icacls" not in command
    assert build_execution_plan(command, dry_run=False).argv[-1].startswith(HARDEN_PS)
    assert "$bk = \"$root\\storage_sense_backup_$($wu.Sid).json\"" in command
    assert command.index("Set-Content -LiteralPath $bk") < command.index("New-ItemProperty")


def test_m09_storage_sense_never_matches_text_and_leaves_downloads_off():
    for action_id in ("storage_sense_report", "storage_sense_enable"):
        action = _action(action_id)
        for script in (action.command, action.undo_command or "", action.preview_command or ""):
            for forbidden in ("Select-String", "-match", "-imatch", "-replace", "Get-HotFix", "$_.Exception.Message -"):
                assert forbidden not in script, f"{action_id}: {forbidden}"
    enable = _action("storage_sense_enable").command
    assert "'32' = 0" in enable
    assert "'512'" not in enable


def test_storage_sense_report_not_configured(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    result = rig.run(_action("storage_sense_report").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "HKCU = registry hive of PC\\technik (S-1-5-21-1000-2000-3000-1001)" in result.stdout
    assert "never configured for this user" in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: NOT CONFIGURED")
    assert "WARNING" not in result.stdout


def test_storage_sense_report_decodes_known_values_and_flags_unknown_ones(tmp_path):
    user = {"01": ("DWord", 1), "2048": ("DWord", 30), "04": ("DWord", 1), "08": ("DWord", 0),
            "256": ("DWord", 0), "32": ("DWord", 1), "512": ("DWord", 60), "StoragePoliciesNotified": ("DWord", 1),
            "1024": ("DWord", 7)}
    rig = _StorageSenseRig(tmp_path, _reg(user, user_sub=2))
    result = rig.run(_action("storage_sense_report").command)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "01 Storage Sense: on" in out
    assert "2048 Runs: every month" in out
    assert "04 Delete temporary files apps are not using: on" in out
    assert "08 Delete Recycle Bin files: off" in out
    assert "256 Recycle Bin files older than: never" in out
    assert "32 Delete Downloads files: on" in out
    assert "512 Downloads files older than: 60 days" in out
    assert "StoragePoliciesNotified = 1 - unknown (not publicly documented)" in out
    assert "1024 = 7 - unknown (not publicly documented)" in out
    assert "Subkeys (per cloud provider, e.g. OneDrive): 2 - not decoded." in out
    assert _verdict(out) == (
        "VERDICT: ON - runs every month; temporary files: on; Recycle Bin: off (older than never); "
        "Downloads: on (older than 60 days)."
    )


@pytest.mark.parametrize("cadence,text", [(0, "when free disk space is low"), (1, "every day"), (7, "every week"),
                                           (5, "unknown (value 5)")])
def test_storage_sense_report_cadence(tmp_path, cadence, text):
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 1), "2048": ("DWord", cadence)}))
    result = rig.run(_action("storage_sense_report").command)
    assert f"2048 Runs: {text}" in result.stdout
    assert "04 Delete temporary files apps are not using: not set (Windows default)" in result.stdout


def test_storage_sense_report_off_and_undecodable_switch(tmp_path):
    result = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0)})).run(_action("storage_sense_report").command)
    assert _verdict(result.stdout).startswith("VERDICT: OFF - ")
    result = _StorageSenseRig(tmp_path, _reg({"01": ("String", "abc"), "256": ("String", "x")})).run(
        _action("storage_sense_report").command)
    assert "01 Storage Sense: unknown (value abc)" in result.stdout
    # A value that does not parse is unknown, never "0 = never".
    assert "256 Recycle Bin files older than: unknown (value x)" in result.stdout
    assert _verdict(result.stdout) == "VERDICT: UNKNOWN - value 01 = abc"


@pytest.mark.parametrize("allow,verdict", [(0, "VERDICT: OFF BY POLICY"), (1, "VERDICT: ON BY POLICY")])
def test_storage_sense_report_policy_wins(tmp_path, allow, verdict):
    reg = _reg({"01": ("DWord", 1)}, policy={"AllowStorageSenseGlobal": ("DWord", allow),
                                              "ConfigStorageSenseGlobalCadence": ("DWord", 7)})
    result = _StorageSenseRig(tmp_path, reg).run(_action("storage_sense_report").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{SS_POLICY}\\AllowStorageSenseGlobal = {allow} (overrides the user setting)" in result.stdout
    assert f"{SS_POLICY}\\ConfigStorageSenseGlobalCadence = 7" in result.stdout
    assert _verdict(result.stdout).startswith(verdict)


def test_storage_sense_report_warns_about_over_the_shoulder_elevation(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg(), console="PC\\zakaznik")
    result = rig.run(_action("storage_sense_report").command)
    assert "WARNING: the signed-in user is PC\\zakaznik, but PortableFix runs as PC\\technik" in result.stdout
    # The same account in another letter case is not a different user.
    result = _StorageSenseRig(tmp_path, _reg(), console="pc\\TECHNIK").run(_action("storage_sense_report").command)
    assert "WARNING" not in result.stdout


def test_storage_sense_enable_and_undo_round_trip_from_nothing(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    action = _action("storage_sense_enable")
    result = rig.run(action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "HKCU = registry hive of PC\\technik (S-1-5-21-1000-2000-3000-1001)" in result.stdout
    assert "Storage Sense turned on for PC\\technik" in result.stdout
    assert "  01: absent -> 1" in result.stdout
    assert rig.state()[SS_KEY] == _as_state(WANT)
    backup = json.loads(rig.backup.read_text(encoding="utf-8-sig"))
    assert backup["Sid"] == TECH[1] and backup["User"] == TECH[0]
    assert backup["KeyExisted"] is False
    assert [(v["Name"], v["Existed"]) for v in backup["Values"]] == [(n, False) for n in WANT]
    assert not any(c.startswith("icacls ") for c in rig.calls())

    result = rig.run(action.undo_command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "empty StoragePolicy key removed" in result.stdout
    assert rig.state() == {}
    assert not rig.backup.exists()


def test_storage_sense_undo_restores_exact_previous_values_types_and_absence(tmp_path):
    before = {"01": ("DWord", 0), "2048": ("DWord", 7), "04": ("String", "1"), "08": ("Binary", [1, 0, 0, 0]),
              "256": ("QWord", 14), "512": ("DWord", 60), "StoragePoliciesNotified": ("DWord", 1),
              "CloudfilePolicyConsent": ("MultiString", ["a", "b"])}
    rig = _StorageSenseRig(tmp_path, _reg(before, user_sub=1, policy={"ConfigStorageSenseGlobalCadence": ("DWord", 7)}))
    action = _action("storage_sense_enable")
    result = rig.run(action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    after = rig.state()[SS_KEY]
    for name, (kind, value) in WANT.items():
        assert after[name] == [kind, value], name
    # Values the action does not own are left alone.
    assert after["512"] == ["DWord", 60]
    assert after["StoragePoliciesNotified"] == ["DWord", 1]
    assert "  04: 1 (String) -> 1" in result.stdout
    assert "  32: absent -> 0" in result.stdout

    result = rig.run(action.undo_command)
    assert result.returncode == 0, result.stdout + result.stderr
    restored = rig.state()
    assert restored[SS_KEY] == _as_state(before)
    assert restored[SS_POLICY] == {"ConfigStorageSenseGlobalCadence": ["DWord", 7]}
    assert "32 removed" in result.stdout
    assert "Remove-Item " + SS_KEY not in rig.calls()
    assert not rig.backup.exists()


def test_storage_sense_undo_refuses_without_backup(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 1)}))
    result = rig.run(_action("storage_sense_enable").undo_command)
    assert result.returncode == 1
    assert "Cannot undo: the backup" in result.stdout and "is missing" in result.stdout
    assert rig.state()[SS_KEY] == {"01": ["DWord", 1]}
    assert rig.calls() == []


def test_storage_sense_undo_refuses_a_backup_of_another_user(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    legacy = rig.backup.with_name("storage_sense_backup.json")  # the name up to 1.25.0
    rig.backup.rename(legacy)
    rig.who = ("PC\\zakaznik", "S-1-5-21-1000-2000-3000-1002")
    result = rig.run(action.undo_command)
    assert result.returncode == 1
    assert "the backup belongs to PC\\technik (S-1-5-21-1000-2000-3000-1001)" in result.stdout
    assert "Nothing was changed" in result.stdout
    assert rig.state()[SS_KEY] == _as_state(WANT)
    assert legacy.exists()
    # its owner can still undo it
    rig.who = TECH
    assert rig.run(action.undo_command).returncode == 0
    assert SS_KEY not in rig.state() and not legacy.exists()


@pytest.mark.parametrize("tamper", ["foreign_name", "foreign_key", "bad_kind", "garbage"])
def test_storage_sense_undo_refuses_a_tampered_backup(tmp_path, tamper):
    rig = _StorageSenseRig(tmp_path, _reg())
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    if tamper == "garbage":
        rig.backup.write_text("{not json", encoding="utf-8")
    else:
        b = json.loads(rig.backup.read_text(encoding="utf-8-sig"))
        if tamper == "foreign_name":
            b["Values"][0]["Name"] = "Run"
        elif tamper == "foreign_key":
            b["Key"] = "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run"
        else:
            b["Values"][0].update(Existed=True, Kind="Link", Value=1)
        rig.backup.write_text(json.dumps(b), encoding="utf-8")
    calls_before = len(rig.calls())
    result = rig.run(action.undo_command)
    assert result.returncode == 1
    assert "Cannot undo" in result.stdout and "Nothing was changed" in result.stdout
    assert len(rig.calls()) == calls_before
    assert rig.state()[SS_KEY] == _as_state(WANT)


def test_storage_sense_enable_refuses_when_policy_turns_it_off(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg(policy={"AllowStorageSenseGlobal": ("DWord", 0)}))
    action = _action("storage_sense_enable")
    result = rig.run(action.command)
    assert result.returncode == 1
    assert "turned off by policy" in result.stdout and "Nothing was changed" in result.stdout
    assert SS_KEY not in rig.state()
    assert not rig.backup.exists()
    result = rig.run(action.preview_command)
    assert result.returncode == 0
    assert "Would refuse: Storage Sense is turned off by policy" in result.stdout


def test_storage_sense_enable_refuses_without_identity(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg(), who=None)
    result = rig.run(_action("storage_sense_enable").command)
    assert result.returncode == 1
    assert "identity lookup failed" in result.stdout and "Nothing was changed" in result.stdout
    assert rig.state() == {} and not rig.backup.exists()


def test_storage_sense_second_enable_keeps_the_first_backup(tmp_path):
    # A batch re-run or a double click must not replace the original values
    # with the already-enabled ones.
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0)}))
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    first = rig.backup.read_text(encoding="utf-8-sig")
    result = rig.run(action.preview_command)
    assert "Would keep the earlier backup" in result.stdout
    result = rig.run(action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "An earlier backup of PC\\technik is kept" in result.stdout
    assert rig.backup.read_text(encoding="utf-8-sig") == first
    assert rig.run(action.undo_command).returncode == 0
    assert rig.state()[SS_KEY] == {"01": ["DWord", 0]}


def test_storage_sense_enable_keeps_a_backup_per_user(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    first = rig.backup
    rig.who = ("PC\\zakaznik", "S-1-5-21-1000-2000-3000-1002")
    result = rig.run(action.command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "earlier backup" not in result.stdout
    assert json.loads(rig.backup.read_text(encoding="utf-8-sig"))["Sid"] == "S-1-5-21-1000-2000-3000-1002"
    assert json.loads(first.read_text(encoding="utf-8-sig"))["Sid"] == TECH[1]


def test_storage_sense_identity_is_read_without_native_text_output():
    # whoami.exe text goes through a console code page; a name like "Ján"
    # could come back mangled and trip the over-the-shoulder warning.
    action = _action("storage_sense_enable")
    for script in (_action("storage_sense_report").command, action.command, action.undo_command, action.preview_command):
        assert "whoami" not in script and IDENTITY_CALL in script


def test_storage_sense_warning_compares_names_with_diacritics(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg(), who=("PC\\Ján", "S-1-5-21-1000-2000-3000-1001"))
    result = rig.run(_action("storage_sense_report").command)
    assert "HKCU = registry hive of PC\\Ján (S-1-5-21-1000-2000-3000-1001)" in result.stdout
    assert "WARNING" not in result.stdout


def test_storage_sense_enable_refuses_a_value_type_it_could_not_restore(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("Unknown", 1)}))
    result = rig.run(_action("storage_sense_enable").command)
    assert result.returncode == 1
    assert "Value 01 has registry type Unknown" in result.stdout
    assert rig.state()[SS_KEY] == {"01": ["Unknown", 1]}


def test_storage_sense_enable_warns_about_over_the_shoulder_elevation(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg(), console="PC\\zakaznik")
    result = rig.run(_action("storage_sense_enable").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: the signed-in user is PC\\zakaznik, but PortableFix runs as PC\\technik" in result.stdout


CLIENT = ("PC\\zakaznik", "S-1-5-21-1000-2000-3000-1002")
CLIENT_HIVE = "Registry::HKEY_USERS\\" + CLIENT[1]
CLIENT_PRELUDE = f"$__pfUserHive = '{CLIENT_HIVE}'; $__pfUserSid = '{CLIENT[1]}'; "
SS_KEY_CLIENT = CLIENT_HIVE + "\\Software\\Microsoft\\Windows\\CurrentVersion\\StorageSense\\Parameters\\StoragePolicy"


def test_storage_sense_enable_targets_the_signed_in_user_from_the_prelude(tmp_path):
    # Over the shoulder the prelude names the client's hive and SID: the
    # values land there, the backup carries the client's SID and the
    # "elevated with another account" warning does not apply.
    reg = _reg()
    reg[CLIENT_HIVE] = {"values": {}, "sub": 1}
    rig = _StorageSenseRig(tmp_path, reg, console=CLIENT[0])
    action = _action("storage_sense_enable")
    result = rig.run(action.preview_command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{CLIENT_HIVE} = registry hive of the signed-in user PC\\zakaznik ({CLIENT[1]})" in result.stdout
    assert "WARNING" not in result.stdout and rig.calls() == []
    result = rig.run(action.command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{CLIENT_HIVE} = registry hive of the signed-in user PC\\zakaznik ({CLIENT[1]})" in result.stdout
    assert "WARNING" not in result.stdout
    assert rig.state()[SS_KEY_CLIENT] == _as_state(WANT) and SS_KEY not in rig.state()
    client_backup = rig.backup.with_name(f"storage_sense_backup_{CLIENT[1]}.json")
    backup = json.loads(client_backup.read_text(encoding="utf-8-sig"))
    assert backup["Sid"] == CLIENT[1] and backup["Key"] == SS_KEY_CLIENT
    # Undo without the prelude (the technician's own hive) refuses; with it, restores.
    result = rig.run(action.undo_command)
    assert result.returncode == 1 and "is missing" in result.stdout
    assert rig.state()[SS_KEY_CLIENT] == _as_state(WANT)
    result = rig.run(action.undo_command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert SS_KEY_CLIENT not in rig.state() and not client_backup.exists()


def test_storage_sense_report_reads_the_signed_in_users_hive(tmp_path):
    # M9: the report read the technician's HKCU while enable wrote the client's.
    reg = _reg({"01": ("DWord", 1)})
    reg[CLIENT_HIVE] = {"values": {}, "sub": 1}
    reg[SS_KEY_CLIENT] = {"values": {"01": {"kind": "DWord", "value": 0}}, "sub": 0}
    rig = _StorageSenseRig(tmp_path, reg, console=CLIENT[0])
    result = rig.run(_action("storage_sense_report").command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{CLIENT_HIVE} = registry hive of the signed-in user PC\\zakaznik ({CLIENT[1]})" in result.stdout
    assert "WARNING" not in result.stdout
    assert _verdict(result.stdout).startswith("VERDICT: OFF - ")
    result = _StorageSenseRig(tmp_path, _reg()).run(_action("storage_sense_report").command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 1 and "Profile hive not loaded, skipped: " + CLIENT_HIVE in result.stdout


def test_storage_sense_enable_skips_a_signed_out_user(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    result = rig.run(_action("storage_sense_enable").command, prelude=CLIENT_PRELUDE)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Profile hive not loaded, skipped: " + CLIENT_HIVE in result.stdout
    assert rig.state() == {} and not rig.backup.exists()


def test_storage_sense_enable_failed_write_keeps_backup_so_undo_works(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0)}))
    action = _action("storage_sense_enable")
    result = rig.run(action.command, fail_name="2048")
    assert result.returncode == 1
    assert "Could not configure Storage Sense" in result.stdout
    assert rig.state()[SS_KEY]["01"] == ["DWord", 1]
    result = rig.run(action.undo_command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert rig.state()[SS_KEY] == {"01": ["DWord", 0]}


def test_storage_sense_enable_fails_when_a_value_does_not_stick(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg())
    result = rig.run(_action("storage_sense_enable").command, ignore_name="01")
    assert result.returncode == 1
    assert "Storage Sense values did not stick: 01." in result.stdout


def test_storage_sense_preview_lists_changes_and_changes_nothing(tmp_path):
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0), "2048": ("DWord", 1)}))
    result = rig.run(_action("storage_sense_enable").preview_command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "  01: 0 -> 1" in result.stdout
    assert "  2048: 1 -> 30" in result.stdout
    assert "  32: absent -> 0" in result.stdout
    assert "HKCU = registry hive of PC\\technik" in result.stdout
    assert rig.state()[SS_KEY] == {"01": ["DWord", 0], "2048": ["DWord", 1]}
    assert rig.calls() == []
    assert not rig.backup.exists()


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


def test_m09_catalog_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    module = load_module(CATALOG_PATH)
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in module.actions
        for field in ("command", "undo_command", "preview_command")
        if getattr(a, field)
    }
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=dict(os.environ, PFSCRIPTS_FILE=str(scripts_file)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []



# --- G10 declarative ops -----------------------------------------------------
#
# The registry tweaks whose undo used to write a fixed Windows default (or a
# single %ProgramData% backup) are `ops:` now: every run captures the exact
# previous state and undo restores it. They run here against the in-memory
# machine of tests/ops_rig.py.

from ops_rig import Machine, command_with_state  # noqa: E402

from portablefix import ops  # noqa: E402

MIGRATED_TO_OPS = {
    "tune_visual_effects_performance",
    "tune_end_task_taskbar",
    "tune_sticky_keys_disable",
    "tune_classic_context_menu",
    "tune_gpu_hardware_scheduling",
    "tune_foreground_priority",
    "tune_disable_game_dvr",
}


def test_m09_registry_tweaks_are_declarative_ops_with_generated_preview():
    module = load_module(CATALOG_PATH)
    with_ops = {a.id for a in module.actions if a.ops}
    assert with_ops == MIGRATED_TO_OPS
    for action in module.actions:
        if action.ops:
            assert action.undo_command is None and action.has_undo, action.id
            assert action.preview_command == ops.preview_script(action.ops), action.id
            assert action.risk != RiskLevel.SAFE, action.id


def test_m09_migrated_actions_keep_their_settings():
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}

    def settings(action_id):
        return {(op.path, op.name): (op.type, op.value) for op in by_id[action_id].ops}

    advanced = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced"
    assert settings("tune_visual_effects_performance") == {
        ("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\VisualEffects", "VisualFXSetting"): ("DWord", 2),
        ("HKCU\\Control Panel\\Desktop\\WindowMetrics", "MinAnimate"): ("String", "0"),
        (advanced, "TaskbarAnimations"): ("DWord", 0),
        (advanced, "ListviewAlphaSelect"): ("DWord", 0),
        (advanced, "ListviewShadow"): ("DWord", 0),
        ("HKCU\\Software\\Microsoft\\Windows\\DWM", "EnableTransparency"): ("DWord", 0),
    }
    assert settings("tune_end_task_taskbar") == {(advanced + "\\TaskbarDeveloperSettings", "TaskbarEndTask"): ("DWord", 1)}
    assert settings("tune_sticky_keys_disable") == {("HKCU\\Control Panel\\Accessibility\\StickyKeys", "Flags"): ("String", "506")}
    assert settings("tune_classic_context_menu") == {
        ("HKCU\\Software\\Classes\\CLSID\\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}\\InprocServer32", "(default)"): ("String", ""),
    }
    assert settings("tune_gpu_hardware_scheduling") == {
        ("HKLM\\SYSTEM\\CurrentControlSet\\Control\\GraphicsDrivers", "HwSchMode"): ("DWord", 2),
    }
    assert settings("tune_foreground_priority") == {
        ("HKLM\\SYSTEM\\CurrentControlSet\\Control\\PriorityControl", "Win32PrioritySeparation"): ("DWord", 38),
    }
    assert settings("tune_disable_game_dvr") == {
        ("HKCU\\System\\GameConfigStore", "GameDVR_Enabled"): ("DWord", 0),
        ("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\GameDVR", "AppCaptureEnabled"): ("DWord", 0),
    }


def test_m09_migrated_descriptions_promise_the_exact_undo_not_a_default():
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for action_id in MIGRATED_TO_OPS:
        action = by_id[action_id]
        for text in (action.description_sk, action.description_en):
            assert "(58)" not in text and "automatic mode" not in text and "automatický režim" not in text, action_id
            assert "zálohovan" not in text and "backed-up" not in text, action_id
        if any(op.path.startswith("HKCU\\") for op in action.ops):
            assert "HKCU" in action.description_sk and "HKCU" in action.description_en, action_id


def _customer_machine(tmp_path, action):
    """A PC where every value the action sets already holds a customer's
    own setting of another type - the case a fixed-default undo got wrong."""
    registry = {}
    for index, op in enumerate(action.ops):
        registry.setdefault(op.path, {})[op.name] = ("String", f"custom-{index}")
    return Machine(tmp_path, registry=registry)


def _fresh_machine(tmp_path):
    # Only the first level under the hives exists: every deeper key the
    # action needs is created by it, and undo must take all of them away.
    return Machine(tmp_path, registry={"HKCU\\Software": {}, "HKCU\\System": {}, "HKCU\\Control Panel": {},
                                       "HKLM\\SYSTEM\\CurrentControlSet\\Control": {}})


@pytest.mark.parametrize("action_id", sorted(MIGRATED_TO_OPS))
@pytest.mark.parametrize("machine_kind", ["customer", "fresh"])
def test_m09_migrated_action_round_trip_restores_the_exact_previous_state(tmp_path, action_id, machine_kind):
    action = _action(action_id)
    machine = _customer_machine(tmp_path, action) if machine_kind == "customer" else _fresh_machine(tmp_path)
    before = machine.registry()
    state_path = ops.state_file_path(tmp_path, "run1", action_id)
    result = machine.run(command_with_state(action.command, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    for op in action.ops:
        assert machine.values(op.path)[op.name] == (op.type, op.value), op
    assert "Previous state saved to" in result.stdout

    step = ops.undo_step(action_id, action.ops, state_path)
    result = machine.run(step)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FAILED" not in result.stdout
    assert machine.registry() == before


def test_m09_migrated_action_prints_its_message_and_what_changed(tmp_path):
    action = _action("tune_end_task_taskbar")
    machine = _fresh_machine(tmp_path)
    result = machine.run(command_with_state(action.command, ops.state_file_path(tmp_path, "r", action.id)))
    assert "TaskbarEndTask: absent -> 1 (DWord)" in result.stdout
    assert "End Task added to taskbar right-click menu (takes effect after Explorer restart/sign-in)." in result.stdout
    result = machine.run(action.preview_command)
    assert (
        "Would skip: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced\\TaskbarDeveloperSettings"
        "\\TaskbarEndTask is already 1 (DWord) - unchanged."
    ) in result.stdout


def test_m09_sticky_keys_undo_after_two_runs_returns_the_customer_value(tmp_path):
    # The old backup was written only on the first run and fell back to the
    # Windows default (58) without it; each run now has its own capture.
    action = _action("tune_sticky_keys_disable")
    machine = Machine(tmp_path, registry={"HKCU\\Control Panel\\Accessibility\\StickyKeys": {"Flags": ("String", "511")}})
    steps = []
    for _ in range(2):
        path = ops.state_file_path(tmp_path, "run1", action.id)
        assert machine.run(command_with_state(action.command, path)).returncode == 0
        steps.append(ops.undo_step(action.id, action.ops, path))
    for step in reversed(steps):
        assert machine.run(step).returncode == 0
    assert machine.values("HKCU\\Control Panel\\Accessibility\\StickyKeys") == {"Flags": ("String", "511")}


# --- F7: High Performance undo restores the plan that was active before ------

HP = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
OEM = "aaaaaaaa-1111-2222-3333-444444444444"


def _power_run(tmp_path, command, active, plans, set_fails=False):
    """powercfg is a stub that keeps the active plan; its text is Slovak (the
    GUID is all the command may read). Returns (result, calls, active, saved)."""
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    lg = _ps_quote(str(log))
    stub = (
        f"$global:Active = '{active}'; $global:Plans = @({', '.join(_ps_quote(p) for p in plans)}); "
        "function powercfg { $a = @($args); " + f"Add-Content -Path {lg} -Value ('powercfg ' + ($a -join ' ')); $global:LASTEXITCODE = 0; "
        "if ($a[0] -eq '/list') { foreach ($g in $global:Plans) { 'Schéma napájania - GUID: ' + $g + '  (plán)' } } "
        "elseif ($a[0] -eq '/getactivescheme') { 'GUID schémy napájania: ' + $global:Active + '  (plán)' } "
        "elseif ($a[0] -eq '/query') { if ($global:Plans -notcontains $a[1]) { $global:LASTEXITCODE = 1 } } "
        f"elseif ($a[0] -eq '/setactive') {{ if ({'$true' if set_fails else '$false'}) {{ $global:LASTEXITCODE = 1 }} else {{ $global:Active = $a[1]; Add-Content -Path {lg} -Value ('active ' + $a[1]) }} }} }}; "
        f"if ((Get-Command powercfg -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') {{ exit {STUB_GUARD_EXIT} }}; "
    )
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + stub + command
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        env=dict(os.environ, ProgramData=str(program_data)), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "powercfg was not stubbed - refusing to run the real one"
    saved = program_data / "PortableFix" / "previous_power_plan_guid.txt"
    calls = log.read_text(encoding="utf-8-sig").splitlines()
    now = [c[7:] for c in calls if c.startswith("active ")]
    return result, calls, now[-1] if now else active, saved


def test_hp_switch_saves_the_active_plan_and_undo_restores_it(tmp_path):
    action = _action("tune_power_high_performance")
    result, _, active, saved = _power_run(tmp_path, action.command, OEM, [OEM, HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == HP and saved.read_text(encoding="utf-8-sig").strip() == OEM
    result, calls, active, saved = _power_run(tmp_path, action.undo_command, HP, [OEM, HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == OEM and f"powercfg /setactive {OEM}" in calls
    assert not saved.exists()


def test_hp_switch_does_not_overwrite_the_saved_plan_when_hp_is_already_active(tmp_path):
    action = _action("tune_power_high_performance")
    saved = tmp_path / "ProgramData" / "PortableFix" / "previous_power_plan_guid.txt"
    saved.parent.mkdir(parents=True)
    saved.write_text(OEM, encoding="ascii")
    result, _, active, _ = _power_run(tmp_path, action.command, HP, [OEM, HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == HP and saved.read_text(encoding="utf-8-sig").strip() == OEM


@pytest.mark.parametrize("saved_guid", [OEM, "not a guid"])
def test_hp_undo_falls_back_to_balanced_without_a_usable_saved_plan(tmp_path, saved_guid):
    # The saved plan was deleted meanwhile (OEM not in the plan list) or the
    # file is junk: Balanced, and it says so.
    saved = tmp_path / "ProgramData" / "PortableFix" / "previous_power_plan_guid.txt"
    saved.parent.mkdir(parents=True)
    saved.write_text(saved_guid, encoding="ascii")
    result, _, active, _ = _power_run(tmp_path, _action("tune_power_high_performance").undo_command, HP, [HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == BALANCED and "Balanced" in result.stdout


def test_hp_undo_steps_of_two_runs_restore_the_plan_once_and_then_leave_it(tmp_path):
    # Two runs record two undo steps; the second found no file and switched to Balanced.
    action = _action("tune_power_high_performance")
    for active in (OEM, HP):
        assert _power_run(tmp_path, action.command, active, [OEM, HP, BALANCED])[0].returncode == 0
    undo = action.undo_command + "; " + action.undo_command + "; Write-Output 'NEXT STEP RAN'"
    result, calls, active, saved = _power_run(tmp_path, undo, HP, [OEM, HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == OEM and [c for c in calls if c.startswith("powercfg /setactive")] == [f"powercfg /setactive {OEM}"]
    assert "No saved power plan found" in result.stdout and "NEXT STEP RAN" in result.stdout


def test_hp_switch_and_undo_report_a_failed_setactive(tmp_path):
    action = _action("tune_power_high_performance")
    result, _, active, saved = _power_run(tmp_path, action.command, OEM, [OEM, HP], set_fails=True)
    assert result.returncode == 1 and "Could not activate" in result.stdout, result.stdout
    assert active == OEM
    result, _, _, _ = _power_run(tmp_path, action.undo_command, HP, [HP, BALANCED], set_fails=True)
    assert result.returncode == 1 and "Could not restore the power plan" in result.stdout, result.stdout


def test_hp_switch_without_the_plan_changes_nothing(tmp_path):
    result, calls, active, saved = _power_run(tmp_path, _action("tune_power_high_performance").command, OEM, [OEM, BALANCED])
    assert result.returncode == 0 and "not available" in result.stdout
    assert active == OEM and not saved.exists()
    assert not [c for c in calls if c.startswith("powercfg /setactive")]


def test_hp_plan_file_is_wrapped_by_the_central_backup_folder_hardening(tmp_path):
    # The saved GUID lives in %ProgramData%\PortableFix: the run is prefixed
    # with backup_acl.HARDEN_PS and so is the undo script step (undo.ps1).
    from portablefix import undo
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    action = _action("tune_power_high_performance")
    script = build_execution_plan(action.command, dry_run=False).argv[-1]
    assert script.startswith(HARDEN_PS) and script.count(HARDEN_PS) == 1
    path = undo.create_undo_script(tmp_path, "run1", steps=[action.undo_command])
    text = path.read_text(encoding="utf-8-sig")
    assert undo.SECURE_BACKUP_DIR_PS in text and text.index(undo.SECURE_BACKUP_DIR_PS) < text.index(action.undo_command)


def _junction(link: Path, target: Path) -> bool:
    target.mkdir(parents=True, exist_ok=True)
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return made.returncode == 0


def test_hp_switch_refuses_a_reparse_point_folder_before_changing_the_plan(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    link = tmp_path / "ProgramData" / "PortableFix"
    link.parent.mkdir(parents=True)
    if not _junction(link, elsewhere):
        pytest.skip("cannot create a junction here")
    result, calls, active, _ = _power_run(tmp_path, _action("tune_power_high_performance").command, OEM, [OEM, HP])
    assert result.returncode == 1 and "reparse point" in result.stdout, result.stdout
    assert active == OEM and not [c for c in calls if c.startswith("powercfg /setactive")]
    assert list(elsewhere.iterdir()) == []


def test_hp_undo_ignores_and_keeps_a_saved_plan_behind_a_reparse_point(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    (elsewhere).mkdir(parents=True)
    (elsewhere / "previous_power_plan_guid.txt").write_text(OEM, encoding="ascii")
    link = tmp_path / "ProgramData" / "PortableFix"
    link.parent.mkdir(parents=True)
    if not _junction(link, elsewhere):
        pytest.skip("cannot create a junction here")
    result, _, active, _ = _power_run(tmp_path, _action("tune_power_high_performance").undo_command, HP, [OEM, HP, BALANCED])
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == BALANCED
    assert (elsewhere / "previous_power_plan_guid.txt").exists()


# --- Wave 3 WP2: gaming pack ---------------------------------------------------
#
# The memory integrity switch and the gaming settings report run in PowerShell
# against a tiny in-memory registry (Get-/Set-ItemProperty stubs, exit 97
# unless both resolve to the stub), so the host registry is never touched.

HVCI = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\DeviceGuard\\Scenarios\\HypervisorEnforcedCodeIntegrity"
HVCI_POLICY = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\DeviceGuard"
WP2_STUBS = r"""
$global:R = @{}; if ($env:PF_REG) { $j = $env:PF_REG | ConvertFrom-Json; foreach ($k in $j.PSObject.Properties) { $h = @{}; foreach ($v in $k.Value.PSObject.Properties) { $h[$v.Name] = $v.Value }; $global:R[$k.Name] = $h } }
function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] [string] $Path, [string] $Name) if ($global:R.ContainsKey($Path)) { [pscustomobject]$global:R[$Path] } }
function Set-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name, $Value, [string] $Type) [Console]::Out.WriteLine('SET ' + $Path + ' ' + $Name + '=' + $Value); if (-not $global:R.ContainsKey($Path)) { $global:R[$Path] = @{} }; $global:R[$Path][$Name] = $Value }
function powercfg { 'Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)' }
function Get-CimInstance { [CmdletBinding()] param([string] $ClassName, [string] $Namespace, [string] $Filter) if ($ClassName -ne 'Win32_VideoController') { throw 'not stubbed' }; [pscustomobject]@{ Name = 'GPU A'; CurrentRefreshRate = 60; MaxRefreshRate = 144 }; [pscustomobject]@{ Name = 'GPU B'; CurrentRefreshRate = 144; MaxRefreshRate = 144 } }
foreach ($n in 'Get-ItemProperty', 'Set-ItemProperty', 'powercfg', 'Get-CimInstance') { if ((Get-Command $n).CommandType -ne 'Function') { exit 97 } }
"""


def _wp2_run(tmp_path, script, reg):
    full = "\n".join([
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
        f"$env:ProgramData = {_ps_quote(str(tmp_path))}",
        f"$env:PF_REG = {_ps_quote(json.dumps(reg))}",
        WP2_STUBS, helpers_for(script) + script,
    ])
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result


def test_memory_integrity_off_is_excluded_from_select_all_presets_and_warns():
    from portablefix.settings import PRESETS

    action = _action("tune_memory_integrity_off_for_gaming")
    assert action.risk == RiskLevel.REQUIRES_REBOOT
    assert action.exclude_from_select_all is True
    assert all(action.id not in ids for ids in PRESETS.values())
    assert action.description_en.startswith("WARNING: lowers security.")
    assert action.description_sk.startswith("UPOZORNENIE: znižuje zabezpečenie.")
    assert action.undo_command and action.preview_command and action.check_command


@pytest.mark.parametrize("reg", [
    {HVCI: {"Enabled": 1, "Locked": 1}},
    {HVCI: {"Enabled": 1}, HVCI_POLICY: {"HypervisorEnforcedCodeIntegrity": 1}},
    {HVCI: {"Enabled": 1}, HVCI_POLICY: {"EnableVirtualizationBasedSecurity": 1}},
], ids=["uefi-locked", "hvci-policy", "vbs-policy"])
def test_memory_integrity_off_refuses_locked_or_policy_and_changes_nothing(tmp_path, reg):
    action = _action("tune_memory_integrity_off_for_gaming")
    result = _wp2_run(tmp_path, action.command, reg)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "REFUSED" in result.stdout and "SET " not in result.stdout
    # undo.ps1 runs every step in one script, so the undo step refuses without exiting.
    result = _wp2_run(tmp_path, action.undo_command + "; Write-Output 'NEXT STEP RAN'", reg)
    assert "REFUSED" in result.stdout and "SET " not in result.stdout
    assert "NEXT STEP RAN" in result.stdout


def test_memory_integrity_off_and_undo_round_trip(tmp_path):
    action = _action("tune_memory_integrity_off_for_gaming")
    result = _wp2_run(tmp_path, action.preview_command, {HVCI: {"Enabled": 1, "Locked": 0}})
    assert "Would set" in result.stdout and "SET " not in result.stdout
    result = _wp2_run(tmp_path, action.command, {HVCI: {"Enabled": 1, "Locked": 0}})
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"SET {HVCI} Enabled=0" in result.stdout
    assert _wp2_run(tmp_path, action.check_command, {HVCI: {"Enabled": 0}}).stdout.strip() == "APPLIED"
    result = _wp2_run(tmp_path, action.undo_command, {HVCI: {"Enabled": 0}})
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"SET {HVCI} Enabled=1" in result.stdout


def test_memory_integrity_already_off_is_a_no_op_and_its_undo_turns_nothing_on(tmp_path):
    action = _action("tune_memory_integrity_off_for_gaming")
    # A real run of an earlier visit left a "Wrote = 1" marker behind.
    assert _wp2_run(tmp_path, action.command, {HVCI: {"Enabled": 1}}).returncode == 0
    bk = tmp_path / "PortableFix" / "tune_memory_integrity_off_for_gaming_backup.json"
    stamp = bk.stat().st_mtime - 13 * 3600
    os.utime(bk, (stamp, stamp))
    result = _wp2_run(tmp_path, action.command, {HVCI: {"Enabled": 0}})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SET " not in result.stdout and "nothing to turn off" in result.stdout
    result = _wp2_run(tmp_path, action.undo_command, {HVCI: {"Enabled": 0}})
    assert result.returncode == 0 and "SET " not in result.stdout, result.stdout


def test_game_settings_report_flags_a_high_refresh_display_running_at_60_hz(tmp_path):
    result = _wp2_run(tmp_path, _action("game_settings_report").command, {})
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    gpu_a = next(line for line in lines if line.startswith("Display adapter GPU A"))
    gpu_b = next(line for line in lines if line.startswith("Display adapter GPU B"))
    assert "CHECK: running at 60 Hz" in gpu_a
    assert "CHECK" not in gpu_b
    assert "Game Mode: not set (Windows default: on)" in result.stdout
    assert "Nothing was changed." in result.stdout


def test_memory_integrity_run_again_in_the_same_visit_still_undoes(tmp_path):
    action = _action("tune_memory_integrity_off_for_gaming")
    assert _wp2_run(tmp_path, action.command, {HVCI: {"Enabled": 1}}).returncode == 0
    assert "kept for undo" in _wp2_run(tmp_path, action.command, {HVCI: {"Enabled": 0}}).stdout
    result = _wp2_run(tmp_path, action.undo_command, {HVCI: {"Enabled": 0}})
    assert f"SET {HVCI} Enabled=1" in result.stdout, result.stdout + result.stderr


def test_hp_plan_of_an_earlier_visit_is_replaced_only_when_the_plan_was_changed_since(tmp_path):
    saved = tmp_path / "ProgramData" / "PortableFix" / "previous_power_plan_guid.txt"
    saved.parent.mkdir(parents=True)
    saved.write_text(OEM, encoding="ascii")
    command = _action("tune_power_high_performance").command
    stamp = saved.stat().st_mtime - 13 * 3600
    os.utime(saved, (stamp, stamp))
    # still High Performance, as PortableFix left it: the saved plan is the original
    assert _power_run(tmp_path, command, HP, [OEM, HP, BALANCED])[0].returncode == 0
    assert saved.read_text(encoding="ascii").strip() == OEM
    # somebody chose another plan since: that one is the plan to go back to
    assert _power_run(tmp_path, command, BALANCED, [OEM, HP, BALANCED])[0].returncode == 0
    assert saved.read_text(encoding="ascii").strip() == BALANCED


def test_storage_sense_enable_on_a_later_day_keeps_the_original_values(tmp_path):
    # A backup older than the visit was replaced by the values PortableFix itself had set.
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0)}))
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    first = rig.backup.read_text(encoding="utf-8-sig")
    stamp = rig.backup.stat().st_mtime - 13 * 3600
    os.utime(rig.backup, (stamp, stamp))
    assert "Would keep the earlier backup" in rig.run(action.preview_command).stdout
    result = rig.run(action.command)
    assert result.returncode == 0 and "An earlier backup of PC\\technik is kept" in result.stdout, result.stdout + result.stderr
    assert rig.backup.read_text(encoding="utf-8-sig") == first


def test_storage_sense_enable_after_an_update_takes_over_the_old_named_backup_of_the_same_user(tmp_path):
    # The run saved the already changed values under the new per-user name, and undo prefers that file.
    rig = _StorageSenseRig(tmp_path, _reg({"01": ("DWord", 0)}))
    action = _action("storage_sense_enable")
    assert rig.run(action.command).returncode == 0
    legacy = rig.backup.with_name("storage_sense_backup.json")  # the name up to 1.25.0
    rig.backup.rename(legacy)
    rig.who = ("PC\\zakaznik", "S-1-5-21-1000-2000-3000-1002")
    assert rig.run(action.command).returncode == 0 and legacy.exists()  # another user's backup is left alone
    rig.who = TECH
    result = rig.run(action.command)
    assert result.returncode == 0 and "An earlier backup of PC\\technik is kept" in result.stdout, result.stdout + result.stderr
    assert not legacy.exists()
    assert rig.run(action.undo_command).returncode == 0
    assert rig.state()[SS_KEY] == {"01": ["DWord", 0]}

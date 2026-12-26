import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix import target_user
from portablefix.executor import build_execution_plan
from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m13_debloat" / "actions.yaml"


def test_m13_catalog_loads_22_actions_in_cleanup_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m13_debloat"
    assert module.category == ModuleCategory.CLEANUP
    assert len(module.actions) == 22


def test_m13_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert by_risk[RiskLevel.SAFE] == ["debloat_list_installed"]
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "debloat_remove_promo_apps",
        "debloat_disable_telemetry",
        "debloat_disable_suggestions",
        "debloat_remove_onedrive",
        "debloat_disable_web_search",
        "debloat_disable_copilot",
        "debloat_disable_widgets",
        "debloat_disable_advertising_id",
        "debloat_remove_xbox_identity",
        "debloat_disable_diagtrack",
        "debloat_disable_ceip_tasks",
        "debloat_disable_fast_startup",
        "debloat_disable_explorer_ads",
        "debloat_block_app_reinstall",
        "debloat_disable_recall_clicktodo",
        "debloat_disable_activity_history",
        "debloat_disable_location",
        "debloat_disable_lockscreen_spotlight",
        "debloat_disable_tailored_experiences",
        "debloat_disable_feedback",
    }
    assert by_risk[RiskLevel.DESTRUCTIVE] == ["debloat_remove_provisioned"]


def test_m13_registry_tweaks_have_undo_commands_removals_do_not():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for undoable in (
        "debloat_disable_telemetry",
        "debloat_disable_suggestions",
        "debloat_disable_web_search",
        "debloat_disable_copilot",
        "debloat_disable_widgets",
        "debloat_disable_advertising_id",
        "debloat_disable_diagtrack",
        "debloat_disable_ceip_tasks",
        "debloat_disable_fast_startup",
        "debloat_disable_explorer_ads",
        "debloat_block_app_reinstall",
        "debloat_disable_recall_clicktodo",
        "debloat_disable_activity_history",
        "debloat_disable_location",
        "debloat_disable_lockscreen_spotlight",
        "debloat_disable_tailored_experiences",
        "debloat_disable_feedback",
    ):
        # has_undo: an ops action (debloat_disable_fast_startup) generates
        # its undo from the captured state instead of an undo_command.
        assert by_id[undoable].has_undo, undoable
    for not_undoable in (
        "debloat_list_installed",
        "debloat_remove_promo_apps",
        "debloat_remove_provisioned",
        "debloat_remove_onedrive",
        "debloat_remove_xbox_identity",
    ):
        assert by_id[not_undoable].undo_command is None, not_undoable


def test_m13_removal_actions_never_touch_edge_onedrive_defender_or_store():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("debloat_remove_promo_apps", "debloat_remove_provisioned"):
        action = by_id[action_id]
        command = "\n".join(t for t in (action.command, action.items_command, action.preview_command) if t).lower()
        for forbidden in ("edge", "onedrive", "defender", "windowsstore", "storepurchaseapp", "quickassist"):
            assert forbidden not in command, f"{action_id} touches {forbidden}"


def test_m13_removal_actions_share_the_same_package_list():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}

    def extract_list(command: str) -> str:
        start = command.index("@(")
        end = command.index(")", start)
        return command[start : end + 1]

    assert extract_list(by_id["debloat_remove_promo_apps"].command) == extract_list(
        by_id["debloat_remove_provisioned"].command
    )


# --- research G25: per-user settings go to the signed-in user's hive --------

CLIENT_SID = "S-1-5-21-1111-2222-3333-1002"
CLIENT_HIVE = f"Registry::HKEY_USERS\\{CLIENT_SID}"
# Every m13 action that writes the user's own registry - HKCU in the
# catalog before G25, $__pfUserHive (fallback HKCU:) now.
USER_HIVE_ACTIONS = (
    "debloat_disable_suggestions",
    "debloat_disable_web_search",
    "debloat_disable_copilot",
    "debloat_disable_advertising_id",
    "debloat_disable_explorer_ads",
    "debloat_block_app_reinstall",
)
REGISTRY_STUBS = ("New-Item", "Set-ItemProperty", "New-ItemProperty", "Remove-ItemProperty", "Get-ItemProperty")
STUB_GUARD_EXIT = 97
# What the stubbed Get-Content hands the undo commands as their backup.
BACKUP_JSON = (
    '{"SilentInstalledAppsEnabled":1,"Enabled":1,"BingSearchEnabled":1,"DisableSearchBoxSuggestions":0,'
    '"HideRecommendedSection":0,"ShowSyncProviderNotifications":1}'
)


def _m13_action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _pwsh_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _run_user_hive_command(command: str, hive: str, hive_loaded: bool = True, target=None, keys_exist: bool = True,
                           extra_stubs: tuple = ()):
    """Runs `command` the way the executor does (prelude included when
    `target` is given) with every registry and file cmdlet stubbed: each
    registry call prints "REG <cmdlet> <path>" straight to the console (a
    command's own "| Out-Null" must not hide it), nothing touches the real
    registry. Test-Path answers `hive_loaded` for the hive, `keys_exist`
    otherwise."""
    stubs = [
        f"$global:__pfTestHive = '{hive}'",
        f"$global:__pfTestLoaded = ${str(hive_loaded).lower()}",
        f"$global:__pfTestKeysExist = ${str(keys_exist).lower()}",
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) "
        "if ($Path -eq $global:__pfTestHive) { return $global:__pfTestLoaded }; $global:__pfTestKeysExist }",
        "function Get-Content { [CmdletBinding()] param([Parameter(Position=0)] $Path, [switch] $Raw) "
        f"'{BACKUP_JSON}' }}",
        "function Set-Content { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Value, $Path, $Encoding) "
        "begin { [Console]::Out.WriteLine('FILE ' + $Path) } process { } }",
    ]
    for name in REGISTRY_STUBS:
        # Writes also report "VAL <name>=<value>" so a test can check what
        # was written, not only where.
        value_line = "; [Console]::Out.WriteLine('VAL ' + $Name + '=' + $Value)" if name.startswith(("Set-", "New-ItemProperty")) else ""
        stubs.append(
            f"function {name} {{ [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name, $Value, $Type, "
            f"$PropertyType, $ItemType, [switch] $Force) [Console]::Out.WriteLine('REG {name} ' + $Path){value_line} }}"
        )
    # Copilot (F6) is an AppX package: never let a test query or remove the
    # real one. The stubs answer "not installed".
    stubs.append("function Get-AppxPackage { [CmdletBinding()] param($Name, $User) }")
    stubs.append("function Remove-AppxPackage { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Package, $User) process { } }")
    # The undo commands consume their backup.
    stubs.append("function Remove-Item { [CmdletBinding()] param($LiteralPath, [switch] $Force) }")
    stubs.extend(extra_stubs)  # a later definition of the same function wins
    stubbed = ("Test-Path", "Get-Content", "Set-Content", "Get-AppxPackage", "Remove-AppxPackage", "Remove-Item") + REGISTRY_STUBS
    guard = (
        "foreach ($n in " + ", ".join(f"'{n}'" for n in stubbed) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    plan = build_execution_plan(command, dry_run=False, target_user=target, harden_backups=False)
    script = "; ".join(stubs + [guard, plan.argv[-1]])
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    registry = [
        line.split(" ", 2)[2] for line in result.stdout.splitlines()
        if line.startswith("REG ") and ("HK" in line or "Registry::" in line)
    ]
    return result, registry


# Every action that creates a registry key (folders use New-Item -ItemType Directory).
KEY_CREATING_ACTIONS = tuple(
    a.id for a in load_module(CATALOG_PATH).actions
    if not a.ops and "New-Item -Path" in a.command + (a.undo_command or "")
)


def test_m13_key_creating_actions_are_the_known_ones():
    assert set(KEY_CREATING_ACTIONS) == {
        "debloat_disable_web_search",
        "debloat_disable_copilot",
        "debloat_disable_advertising_id",
    }


@pytest.mark.parametrize("action_id", KEY_CREATING_ACTIONS)
@pytest.mark.parametrize("keys_exist", [True, False])
def test_m13_new_item_only_creates_a_missing_key(action_id, keys_exist):
    # New-Item -Force on an existing registry key deletes all its values and
    # subkeys - e.g. telemetry would wipe feedback's DataCollection policy.
    result, _ = _run_user_hive_command(_m13_action(action_id).command, "HKCU:", keys_exist=keys_exist)
    assert result.returncode == 0, result.stdout + result.stderr
    created = [line for line in result.stdout.splitlines() if line.startswith("REG New-Item ") and "HK" in line]
    assert bool(created) == (not keys_exist), created


def _client():
    return target_user.TargetUser(
        status=target_user.DIFFERENT, process_sid="S-1-5-21-1111-2222-3333-1001", process_user="PC\\technik",
        target_sid=CLIENT_SID, target_user="PC\\klient", session_id=1,
    )


def test_m13_no_literal_hkcu_path_is_left():
    # Over-the-shoulder elevation made HKCU:\ the technician's profile.
    for action in load_module(CATALOG_PATH).actions:
        for text in (action.command, action.undo_command or "", action.preview_command or ""):
            assert "HKCU:\\" not in text, action.id


def test_m13_user_hive_actions_are_exactly_the_former_hkcu_ones():
    using = {a.id for a in load_module(CATALOG_PATH).actions if "$__pfUserHive" in a.command and not a.ops}
    assert using == set(USER_HIVE_ACTIONS)
    for action_id in USER_HIVE_ACTIONS:
        action = _m13_action(action_id)
        for text in (action.command, action.undo_command):
            # Falls back to HKCU: when run outside PortableFix (no prelude).
            assert text.startswith("$uh = if ($__pfUserHive) { $__pfUserHive } else { 'HKCU:' }; "), action_id
            assert "Profile hive not loaded, skipped" in text, action_id
        # undo.ps1 runs every step in one script: an exit there would stop
        # all the steps after it.
        assert "exit" not in action.undo_command, action_id


@pytest.mark.parametrize("action_id", USER_HIVE_ACTIONS)
@pytest.mark.parametrize("field", ["command", "undo_command"])
def test_m13_user_settings_go_to_the_target_hive(action_id, field):
    result, registry = _run_user_hive_command(getattr(_m13_action(action_id), field), CLIENT_HIVE, target=_client())
    assert result.returncode == 0, result.stdout + result.stderr
    assert registry, result.stdout
    for path in registry:
        assert path.startswith(CLIENT_HIVE + "\\") or path.startswith("HKLM:\\"), path
    assert any(path.startswith(CLIENT_HIVE + "\\") for path in registry)


@pytest.mark.parametrize("action_id", USER_HIVE_ACTIONS)
def test_m13_without_prelude_falls_back_to_hkcu(action_id):
    result, registry = _run_user_hive_command(_m13_action(action_id).command, "HKCU:")
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(path.startswith("HKCU:\\") for path in registry), registry
    assert not any("HKEY_USERS" in path for path in registry)


@pytest.mark.parametrize("action_id", USER_HIVE_ACTIONS)
def test_m13_signed_out_user_is_skipped_with_failure(action_id):
    result, registry = _run_user_hive_command(
        _m13_action(action_id).command, CLIENT_HIVE, hive_loaded=False, target=_client(),
    )
    assert result.returncode != 0
    assert "Profile hive not loaded, skipped: " + CLIENT_HIVE in result.stdout
    # Nothing changed - not even the HKLM half of a mixed action.
    assert registry == []


@pytest.mark.parametrize("action_id", USER_HIVE_ACTIONS)
def test_m13_undo_for_signed_out_user_skips_without_ending_undo_script(action_id):
    command = _m13_action(action_id).undo_command + "; Write-Output 'NEXT STEP RAN'"
    result, registry = _run_user_hive_command(command, CLIENT_HIVE, hive_loaded=False, target=_client())
    assert "Profile hive not loaded, skipped" in result.stdout
    assert "NEXT STEP RAN" in result.stdout
    assert registry == []


def test_m13_recall_policy_forbids_recall_instead_of_allowing_it():
    # AllowRecallEnablement is an allow-policy: 1 explicitly ALLOWS Recall. It
    # must be 0, the three disable-policies 1 - in HKLM and in the user hive.
    written = {}
    for op in _m13_action("debloat_disable_recall_clicktodo").ops:
        written.setdefault(op.path.split("\\")[0], {})[op.name] = op.value
    policy = {"DisableAIDataAnalysis": 1, "AllowRecallEnablement": 0, "TurnOffSavingSnapshots": 1, "DisableClickToDo": 1}
    assert written == {"HKLM": policy, "HKCU": policy}


# --- per-user backups are keyed by the target user's SID -------------------

BACKED_UP_USER_ACTIONS = (
    "debloat_disable_suggestions",
    "debloat_disable_web_search",
    "debloat_disable_advertising_id",
    "debloat_disable_explorer_ads",
    "debloat_disable_copilot",
    "debloat_block_app_reinstall",
)


def _backup_files(stdout: str) -> list[str]:
    return [line[5:] for line in stdout.splitlines() if line.startswith("FILE ")]


@pytest.mark.parametrize("action_id", BACKED_UP_USER_ACTIONS)
def test_m13_user_backups_are_named_by_the_target_sid(action_id):
    # One fixed backup path meant: run for user A, later for user B, and
    # B's undo restored A's values into B's hive.
    paths = []
    for sid in ("S-1-5-21-1111-2222-3333-1002", "S-1-5-21-1111-2222-3333-1003"):
        target = target_user.TargetUser(
            status=target_user.DIFFERENT, process_sid="S-1-5-21-1111-2222-3333-1001", process_user="PC\\technik",
            target_sid=sid, target_user="PC\\klient", session_id=1,
        )
        result, _ = _run_user_hive_command(
            _m13_action(action_id).command, target.hive, target=target, keys_exist=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        files = _backup_files(result.stdout)
        assert len(files) == 1 and sid in files[0], files
        paths.append(files[0])
    assert len(set(paths)) == 2
    # The undo reads the same SID-keyed file.
    undo = _m13_action(action_id).undo_command
    assert "_backup_' + $sid + '.json'" in undo and "$__pfUserSid" in undo


def test_m13_explorer_ads_no_longer_writes_the_11_se_only_policy():
    action = _m13_action("debloat_disable_explorer_ads")
    for text in (action.command, action.undo_command):
        assert "HideRecommendedSection" not in text
        assert "HKLM" not in text


# --- DiagTrack / CEIP: null-safe captures, tasks addressed by folder --------


def _run_with_stubs(tmp_path, command: str, stubs: list[str], stubbed: tuple):
    """Runs `command` with %ProgramData% redirected into tmp_path and the
    given stub functions in front; refuses (exit 97) when a stub did not take."""
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    guard = (
        "foreach ($n in " + ", ".join(f"'{n}'" for n in stubbed) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}"
    )
    script = "; ".join([helpers_for(command) + f"$env:ProgramData = '{program_data}'", *stubs, guard, command])
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result, program_data / "PortableFix"


def test_m13_diagtrack_survives_a_missing_service_and_records_delayed_start(tmp_path):
    # $null.StartType.ToString() aborted the whole command on 24H2, where
    # dmwappushservice no longer exists - before the backup, before anything.
    stubs = [
        "function Get-Service { [CmdletBinding()] param($Name) if ($Name -eq 'DiagTrack') { [pscustomobject]@{ Name = $Name; StartType = 'Automatic' } } }",
        "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) [pscustomobject]@{ DelayedAutostart = 1 } }",
        "function Stop-Service { [CmdletBinding()] param($Name, [switch] $Force) [Console]::Out.WriteLine('STUB Stop-Service ' + $Name) }",
        "function Set-Service { [CmdletBinding()] param($Name, $StartupType) [Console]::Out.WriteLine('STUB Set-Service ' + $Name + ' ' + $StartupType) }",
    ]
    result, folder = _run_with_stubs(
        tmp_path, _m13_action("debloat_disable_diagtrack").command, stubs,
        ("Get-Service", "Get-ItemProperty", "Stop-Service", "Set-Service"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STUB Set-Service DiagTrack Disabled" in result.stdout
    assert "STUB Set-Service dmwappushservice" not in result.stdout
    assert "dmwappushservice: not installed" in result.stdout
    backup = json.loads((folder / "diagtrack_backup.json").read_text(encoding="utf-8-sig"))
    assert backup == {"DiagTrack": "AutomaticDelayedStart", "dmwappushservice": None}
    undo = _m13_action("debloat_disable_diagtrack").undo_command
    assert "sc.exe config $n start= delayed-auto" in undo


def test_m13_ceip_tasks_are_addressed_by_folder(tmp_path):
    # Get-ScheduledTask -TaskName alone returns every task of that name in
    # any folder (an array whose .State.ToString() fails).
    stubs = [
        "$global:__pfTasks = @{}",
        "function Get-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) if (-not $TaskPath) { throw 'TaskPath missing' }; "
        "$s = $global:__pfTasks[$TaskPath + $TaskName]; if (-not $s) { $s = 'Ready' }; [pscustomobject]@{ TaskPath = $TaskPath; TaskName = $TaskName; State = $s } }",
        "function Disable-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) $global:__pfTasks[$TaskPath + $TaskName] = 'Disabled' }",
        "function Enable-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) [Console]::Out.WriteLine('STUB Enable ' + $TaskPath + $TaskName) }",
    ]
    action = _m13_action("debloat_disable_ceip_tasks")
    stubbed = ("Get-ScheduledTask", "Disable-ScheduledTask", "Enable-ScheduledTask")
    result, folder = _run_with_stubs(tmp_path, action.command, stubs, stubbed)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Found 7 task(s), disabled 7." in result.stdout
    backup = json.loads((folder / "ceip_tasks_backup.json").read_text(encoding="utf-8-sig"))
    assert "\\Microsoft\\Windows\\Customer Experience Improvement Program\\Consolidator" in backup
    assert all(key.startswith("\\Microsoft\\Windows\\") and value == "Ready" for key, value in backup.items())
    result, _ = _run_with_stubs(tmp_path, action.undo_command, stubs, stubbed)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STUB Enable \\Microsoft\\Windows\\Feedback\\Siuf\\DmClient" in result.stdout
    assert "Restored 7 task(s)" in result.stdout


# --- debloat_disable_fast_startup is an ops action --------------------------

from ops_rig import Machine, command_with_state  # noqa: E402

from portablefix import ops  # noqa: E402


def test_m13_fast_startup_undo_restores_the_real_prior_value(tmp_path):
    # The old undo wrote HiberbootEnabled = 1 unconditionally - also on a PC
    # where it was 0 before (hibernation_off ran, or the value was absent).
    action = _m13_action("debloat_disable_fast_startup")
    assert action.ops and action.undo_command is None and action.has_undo and action.check_command
    power = "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Power"
    machine = Machine(tmp_path, registry={power: {"HiberbootEnabled": ("DWord", 0)}})
    state_path = ops.state_file_path(tmp_path, "run1", action.id)
    result = machine.run(command_with_state(action.command, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Fast Startup disabled (HiberbootEnabled = 0)." in result.stdout
    result = machine.run(ops.undo_step(action.id, action.ops, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert machine.values(power) == {"HiberbootEnabled": ("DWord", 0)}


# --- policy actions: undo gives back the prior value, not "no policy" --------

POLICY_OPS_ACTIONS = (
    "debloat_disable_telemetry",
    "debloat_disable_widgets",
    "debloat_disable_recall_clicktodo",
    "debloat_disable_activity_history",
    "debloat_disable_location",
    "debloat_disable_lockscreen_spotlight",
    "debloat_disable_tailored_experiences",
    "debloat_disable_feedback",
)


@pytest.mark.parametrize("action_id", POLICY_OPS_ACTIONS)
def test_m13_policy_undo_restores_the_value_an_administrator_had_set(tmp_path, action_id):
    # The old undo deleted the value - also one that was there before the run.
    action = _m13_action(action_id)
    assert action.ops and action.undo_command is None
    registry = {}
    for op in action.ops:  # the opposite value was set, next to another policy of the same key
        registry.setdefault(op.path, {"Other": ("String", "kept")})[op.name] = ("DWord", 1 - op.value)
    machine = Machine(tmp_path, registry=registry)
    state_path = ops.state_file_path(tmp_path, "run1", action.id)
    result = machine.run(command_with_state(action.command, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    for op in action.ops:
        assert machine.values(op.path)[op.name] == ("DWord", op.value)
        assert machine.values(op.path)["Other"] == ("String", "kept")
    result = machine.run(ops.undo_step(action.id, action.ops, state_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert {path: machine.values(path) for path in registry} == registry


@pytest.mark.parametrize("action_id, value, prior", [
    ("debloat_disable_copilot", "TurnOffWindowsCopilot", 0), ("debloat_disable_copilot", "TurnOffWindowsCopilot", 1),
    ("debloat_disable_copilot", "TurnOffWindowsCopilot", None),
    ("debloat_block_app_reinstall", "workCompleted", 1), ("debloat_block_app_reinstall", "workCompleted", None),
    ("debloat_disable_advertising_id", "Enabled", 1), ("debloat_disable_advertising_id", "Enabled", None),
])
@pytest.mark.parametrize("age_hours", [None, 1, 13])
def test_m13_user_value_undo_restores_what_this_visit_found(tmp_path, action_id, value, prior, age_hours):
    # age_hours: a backup already there, made that long ago, with another value (5).
    action = _m13_action(action_id)
    stubs = [
        f"$global:v = {'$null' if prior is None else prior}",
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) "
        "if ($Path -like 'HKCU:*') { return $true }; Microsoft.PowerShell.Management\\Test-Path -LiteralPath $Path }",
        "function Get-ItemProperty { [CmdletBinding()] param($Path, $Name) if ($null -ne $global:v) { [pscustomobject]@{ $Name = $global:v } } }",
        "function Set-ItemProperty { [CmdletBinding()] param($Path, $Name, $Value, $Type) [Console]::Out.WriteLine('SET ' + $Name + '=' + $Value) }",
        "function New-ItemProperty { [CmdletBinding()] param($Path, $Name, $Value, $PropertyType, [switch] $Force) }",
        "function Remove-ItemProperty { [CmdletBinding()] param($Path, $Name) [Console]::Out.WriteLine('REMOVE ' + $Name) }",
        "function Get-AppxPackage { [CmdletBinding()] param($Name, $User) }",
        "function Remove-AppxPackage { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Package, $User) process { } }",
    ]
    stubbed = ("Test-Path", "Get-ItemProperty", "Set-ItemProperty", "New-ItemProperty", "Remove-ItemProperty",
               "Get-AppxPackage", "Remove-AppxPackage")
    folder = tmp_path / "ProgramData" / "PortableFix"
    if age_hours is not None:
        _run_with_stubs(tmp_path, action.command, [*stubs, "$global:v = 5"], stubbed)
        [backup] = folder.iterdir()
        stamp = backup.stat().st_mtime - age_hours * 3600
        os.utime(backup, (stamp, stamp))
    result, _ = _run_with_stubs(tmp_path, action.command, stubs, stubbed)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = 5 if age_hours == 1 else prior
    result, _ = _run_with_stubs(tmp_path, action.undo_command, stubs, stubbed)
    assert result.returncode == 0, result.stdout + result.stderr
    changed = {line for line in result.stdout.splitlines() if line.startswith(("SET ", "REMOVE "))}
    assert changed == {f"REMOVE {value}" if expected is None else f"SET {value}={expected}"}, result.stdout
    assert list(folder.iterdir()) == []


def test_m13_diagtrack_backup_of_an_earlier_visit_is_not_undone(tmp_path):
    action = _m13_action("debloat_disable_diagtrack")

    def stubs(start_type):
        return [
            f"function Get-Service {{ [CmdletBinding()] param($Name) [pscustomobject]@{{ Name = $Name; StartType = '{start_type}' }} }}",
            "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) }",
            "function Stop-Service { [CmdletBinding()] param($Name, [switch] $Force) }",
            "function Start-Service { [CmdletBinding()] param($Name) [Console]::Out.WriteLine('START ' + $Name) }",
            "function Set-Service { [CmdletBinding()] param($Name, $StartupType) [Console]::Out.WriteLine('SET ' + $StartupType) }",
        ]

    stubbed = ("Get-Service", "Get-ItemProperty", "Stop-Service", "Start-Service", "Set-Service")
    _, folder = _run_with_stubs(tmp_path, action.command, stubs("Automatic"), stubbed)
    backup = folder / "diagtrack_backup.json"
    stamp = backup.stat().st_mtime - 13 * 3600
    os.utime(backup, (stamp, stamp))
    _run_with_stubs(tmp_path, action.command, stubs("Disabled"), stubbed)
    result, _ = _run_with_stubs(tmp_path, action.undo_command, stubs("Disabled"), stubbed)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "START" not in result.stdout and "SET Automatic" not in result.stdout


def test_m13_diagtrack_rerun_after_a_partial_run_keeps_the_original_state(tmp_path):
    action = _m13_action("debloat_disable_diagtrack")

    def stubs(diagtrack):
        return [
            f"function Get-Service {{ [CmdletBinding()] param($Name) [pscustomobject]@{{ Name = $Name; StartType = $(if ($Name -eq 'DiagTrack') {{ '{diagtrack}' }} else {{ 'Manual' }}) }} }}",
            "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) }",
            "function Stop-Service { [CmdletBinding()] param($Name, [switch] $Force) }",
            "function Start-Service { [CmdletBinding()] param($Name) }",
            "function Set-Service { [CmdletBinding()] param($Name, $StartupType) [Console]::Out.WriteLine('SET ' + $Name + ' ' + $StartupType) }",
        ]

    stubbed = ("Get-Service", "Get-ItemProperty", "Stop-Service", "Start-Service", "Set-Service")
    _run_with_stubs(tmp_path, action.command, stubs("Automatic"), stubbed)
    # DiagTrack was disabled, dmwappushservice could not be: the second run sees a mix.
    result, _ = _run_with_stubs(tmp_path, action.command, stubs("Disabled"), stubbed)
    assert "kept for undo" in result.stdout, result.stdout + result.stderr
    result, _ = _run_with_stubs(tmp_path, action.undo_command, stubs("Disabled"), stubbed)
    assert "SET DiagTrack Automatic" in result.stdout and "SET dmwappushservice Manual" in result.stdout, result.stdout + result.stderr


def test_m13_ceip_rerun_after_a_partial_run_keeps_the_original_state(tmp_path):
    action = _m13_action("debloat_disable_ceip_tasks")

    def stubs(consolidator):
        return [
            f"function Get-ScheduledTask {{ [CmdletBinding()] param($TaskPath, $TaskName) [pscustomobject]@{{ State = $(if ($TaskName -eq 'Consolidator') {{ '{consolidator}' }} else {{ 'Ready' }}) }} }}",
            "function Disable-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) }",
            "function Enable-ScheduledTask { [CmdletBinding()] param($TaskPath, $TaskName) [Console]::Out.WriteLine('ENABLE ' + $TaskName) }",
        ]

    stubbed = ("Get-ScheduledTask", "Disable-ScheduledTask", "Enable-ScheduledTask")
    _run_with_stubs(tmp_path, action.command, stubs("Ready"), stubbed)
    result, _ = _run_with_stubs(tmp_path, action.command, stubs("Disabled"), stubbed)
    assert "kept for undo" in result.stdout, result.stdout + result.stderr
    result, _ = _run_with_stubs(tmp_path, action.undo_command, stubs("Disabled"), stubbed)
    assert "ENABLE Consolidator" in result.stdout and "Restored 7 task(s)" in result.stdout, result.stdout + result.stderr


# --- debloat_remove_onedrive: refuses over-the-shoulder, checks the exit code -

IDENTITY_CALL = "[Security.Principal.WindowsIdentity]::GetCurrent()"
PROCESS_SID = "S-1-5-21-1111-2222-3333-1001"


def _same_user():
    return target_user.TargetUser(
        status=target_user.SAME, process_sid=PROCESS_SID, process_user="PC\\technik",
        target_sid=PROCESS_SID, target_user="PC\\technik", session_id=1,
    )


def _run_onedrive(target, setup_exit: int):
    """OneDriveSetup, Stop-Process and the identity lookup stubbed; every
    stub prints "STUB <cmdlet> ..." so the test sees what ran."""
    command = _m13_action("debloat_remove_onedrive").command.replace(IDENTITY_CALL, "(Pf-WindowsIdentity)")
    assert "WindowsIdentity]" not in command
    stubbed = ("Test-Path", "Stop-Process", "Start-Process", "Pf-WindowsIdentity")
    stubs = [
        f"function Pf-WindowsIdentity {{ [pscustomobject]@{{ User = [pscustomobject]@{{ Value = '{PROCESS_SID}' }} }} }}",
        "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $true }",
        "function Stop-Process { [CmdletBinding()] param($Name, [switch] $Force) [Console]::Out.WriteLine('STUB Stop-Process ' + $Name) }",
        "function Start-Process { [CmdletBinding()] param([Parameter(Position=0)] $FilePath, $ArgumentList, [switch] $Wait, [switch] $PassThru) "
        f"[Console]::Out.WriteLine('STUB Start-Process ' + $FilePath + ' ' + $ArgumentList); [pscustomobject]@{{ ExitCode = {setup_exit} }} }}",
        "foreach ($n in " + ", ".join(f"'{n}'" for n in stubbed) + ") { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}",
    ]
    plan = build_execution_plan(command, dry_run=False, target_user=target, harden_backups=False)
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(stubs + [plan.argv[-1]])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result, [line for line in result.stdout.splitlines() if line.startswith("STUB ")]


def test_m13_onedrive_removal_refuses_when_the_signed_in_user_is_someone_else():
    # OneDriveSetup /uninstall removes the per-user install of the account
    # running it - over the shoulder that is the technician's, not the client's.
    result, ran = _run_onedrive(_client(), setup_exit=0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing was changed." in result.stdout
    assert ran == []


@pytest.mark.parametrize("setup_exit, expected", [(0, 0), (1, 1)])
def test_m13_onedrive_removal_reports_the_installer_exit_code(setup_exit, expected):
    result, ran = _run_onedrive(_same_user(), setup_exit=setup_exit)
    assert result.returncode == expected, result.stdout + result.stderr
    assert any(line.startswith("STUB Start-Process ") and line.endswith(" /uninstall") for line in ran), ran
    assert ("failed with exit code 1" in result.stdout) == (setup_exit == 1)


# --- Appx removals count successes, not attempts, and target the user ------


def _run_appx_removal(action_id: str, target=None, fail_names=("Bad",)):
    """Get-AppxPackage answers two packages for the first list entry (Good
    and Bad); Remove-AppxPackage raises an error for `fail_names`. Each stub
    reports the -User it was given."""
    command = _m13_action(action_id).command
    if action_id == "debloat_remove_promo_apps":
        # A per-item action: the executor puts the picked ids in $__pfItems.
        command = "$__pfItems = [string[]]@('Microsoft.549981C3F5F10'); " + command
    fail = ", ".join(f"'{n}'" for n in fail_names)
    stubs = [
        "function Get-AppxPackage { [CmdletBinding()] param($Name, $User) [Console]::Out.WriteLine('STUB Get-AppxPackage user=' + $User); "
        "if ($Name -eq 'Microsoft.XboxIdentityProvider' -or $Name -eq 'Microsoft.549981C3F5F10') { @([pscustomobject]@{ Name = 'Good' }, [pscustomobject]@{ Name = 'Bad' }) } }",
        "function Remove-AppxPackage { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Package, $User) "
        f"process {{ [Console]::Out.WriteLine('STUB Remove-AppxPackage ' + $Package.Name + ' user=' + $User); if (@({fail}) -contains $Package.Name) {{ Write-Error ('locked: ' + $Package.Name) }} }} }}",
        "foreach ($n in 'Get-AppxPackage', 'Remove-AppxPackage') { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}",
    ]
    plan = build_execution_plan(command, dry_run=False, target_user=target, harden_backups=False)
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(stubs + [plan.argv[-1]])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result, [line for line in result.stdout.splitlines() if line.startswith("STUB ")]


@pytest.mark.parametrize("action_id", ["debloat_remove_promo_apps", "debloat_remove_xbox_identity"])
def test_m13_appx_removal_counts_only_real_successes(action_id):
    # $removed++ used to run after Remove-AppxPackage -EA SilentlyContinue,
    # so a package that failed (in use, policy-blocked) counted as removed.
    result, ran = _run_appx_removal(action_id)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Removed packages: 1, errors: 1" in result.stdout
    assert all(line.endswith(" user=") for line in ran), ran


@pytest.mark.parametrize("action_id", ["debloat_remove_promo_apps", "debloat_remove_xbox_identity"])
def test_m13_appx_removal_fails_when_nothing_was_removed_and_errors_occurred(action_id):
    result, _ = _run_appx_removal(action_id, fail_names=("Good", "Bad"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Removed packages: 0, errors: 2" in result.stdout


@pytest.mark.parametrize("action_id", ["debloat_remove_promo_apps", "debloat_remove_xbox_identity"])
def test_m13_appx_removal_targets_the_signed_in_user(action_id):
    # Over the shoulder, Get-AppxPackage without -User lists the technician's
    # packages - nothing is removed from the client's account.
    result, ran = _run_appx_removal(action_id, target=_client())
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran and all(line.endswith(" user=" + CLIENT_SID) for line in ran), ran


def test_m13_catalog_parses_in_powershell(tmp_path):
    texts = []
    for action in load_module(CATALOG_PATH).actions:
        for text in (action.command, action.undo_command, action.preview_command, action.items_command, action.check_command):
            if text:
                texts.append(base64.b64encode(text.encode("utf-8")).decode())
    # Through a file: inlined, the catalog outgrows the 32K command-line limit.
    data = tmp_path / "texts.txt"
    data.write_text("\n".join(texts), encoding="ascii")
    script = (
        f"$bad = 0; foreach ($b in (Get-Content -LiteralPath '{data}')) {{ "
        "$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)); $errs = $null; "
        "[void][System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$errs); "
        "if ($errs.Count) { $bad++; Write-Output $errs[0].Message } }; exit $bad"
    )
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr


# --- F6: Copilot is a Store app on 24H2+, the policy alone does not remove it -


def _copilot_stubs(installed: bool = True, remove_fails: bool = False, query_fails: bool = False):
    """Get-AppxPackage answers one Microsoft.Copilot package while
    `installed`; Remove-AppxPackage uninstalls it (or raises). Each call
    reports the -User it was given. Get-ItemProperty answers "policy set"."""
    return (
        f"$global:__pfCopilot = ${str(installed).lower()}",
        "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) "
        "[pscustomobject]@{ TurnOffWindowsCopilot = 1 } }",
        "function Get-AppxPackage { [CmdletBinding()] param($Name, $User) "
        + ("throw 'appx unavailable'; " if query_fails else "")
        + "[Console]::Out.WriteLine('APPX Get ' + $Name + ' user=' + $User); "
        "if ($Name -eq 'Microsoft.Copilot' -and $global:__pfCopilot) { [pscustomobject]@{ Name = 'Microsoft.Copilot' } } }",
        "function Remove-AppxPackage { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Package, $User) "
        "process { [Console]::Out.WriteLine('APPX Remove ' + $Package.Name + ' user=' + $User); "
        + ("Write-Error 'locked' } }" if remove_fails else "$global:__pfCopilot = $false } }"),
    )


def test_m13_removal_list_has_the_copilot_store_app():
    for action_id in ("debloat_remove_promo_apps", "debloat_remove_provisioned"):
        assert "'Microsoft.Copilot'" in _m13_action(action_id).command, action_id


def test_m13_disable_copilot_removes_the_store_app_for_the_signed_in_user():
    action = _m13_action("debloat_disable_copilot")
    result, _ = _run_user_hive_command(action.command, CLIENT_HIVE, target=_client(), extra_stubs=_copilot_stubs())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "APPX Remove Microsoft.Copilot user=" + CLIENT_SID in result.stdout
    assert "APPX Get Microsoft.Copilot user=" + CLIENT_SID in result.stdout


def test_m13_disable_copilot_fails_honestly_when_the_app_stays_installed():
    action = _m13_action("debloat_disable_copilot")
    result, _ = _run_user_hive_command(
        action.command, CLIENT_HIVE, target=_client(), extra_stubs=_copilot_stubs(remove_fails=True),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Microsoft.Copilot) is still installed" in result.stdout


@pytest.mark.parametrize("kwargs, state", [
    ({"installed": False}, "APPLIED"),
    ({"installed": True}, "NOT_APPLIED"),
    ({"query_fails": True}, "UNKNOWN"),
])
def test_m13_disable_copilot_check_tests_the_package_not_only_the_policy(kwargs, state):
    action = _m13_action("debloat_disable_copilot")
    result, _ = _run_user_hive_command(
        action.check_command, CLIENT_HIVE, target=_client(), extra_stubs=_copilot_stubs(**kwargs),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().splitlines()[-1] == state, result.stdout


def test_m13_disable_copilot_check_is_unknown_for_a_signed_out_user():
    action = _m13_action("debloat_disable_copilot")
    result, _ = _run_user_hive_command(
        action.check_command, CLIENT_HIVE, hive_loaded=False, target=_client(), extra_stubs=_copilot_stubs(installed=False),
    )
    assert result.stdout.strip().splitlines()[-1] == "UNKNOWN", result.stdout


# --- F2: location policy also blinds PortableFix's own Wi-Fi diagnostics -----


@pytest.mark.parametrize("field", ["description_sk", "description_en"])
def test_m13_disable_location_warns_that_it_blinds_the_wifi_diagnostics(field):
    text = getattr(_m13_action("debloat_disable_location"), field)
    assert "netsh wlan" in text and "24H2" in text and "Wi-Fi" in text


# --- M7: promo-app removal is a per-item pick with a preview ------------------


def _run_promo(field: str, items=None, target=None):
    """Runs a field of debloat_remove_promo_apps with Get-AppxPackage
    answering one installed package per known name (and nothing for the
    rest); Remove-AppxPackage only reports. `items` become $__pfItems."""
    command = getattr(_m13_action("debloat_remove_promo_apps"), field)
    if items is not None:
        command = "$__pfItems = [string[]]@(" + ", ".join(f"'{i}'" for i in items) + "); " + command
    stubs = [
        "$global:__pfInstalled = @{ 'Microsoft.BingNews' = '4.1'; 'Microsoft.MicrosoftStickyNotes' = '6.0'; "
        "'SpotifyAB.SpotifyMusic' = '1.2'; 'Contoso.Notes' = '9.9' }",
        "function Get-AppxPackage { [CmdletBinding()] param($Name, $User) "
        "foreach ($k in @($global:__pfInstalled.Keys)) { if ($k -like $Name) { [pscustomobject]@{ Name = $k; Version = $global:__pfInstalled[$k]; IsFramework = $false } } } }",
        "function Remove-AppxPackage { [CmdletBinding()] param([Parameter(ValueFromPipeline=$true)] $Package, $User) "
        "process { [Console]::Out.WriteLine('STUB Remove-AppxPackage ' + $Package.Name + ' user=' + $User) } }",
        "foreach ($n in 'Get-AppxPackage', 'Remove-AppxPackage') { "
        "if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }} }}",
    ]
    plan = build_execution_plan(command, dry_run=False, target_user=target, harden_backups=False)
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(stubs + [plan.argv[-1]])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != STUB_GUARD_EXIT, "a cmdlet was not stubbed - refusing to run the real one"
    return result, [line for line in result.stdout.splitlines() if line.startswith("STUB ")]


def test_m13_promo_apps_is_a_per_item_action_with_a_preview():
    action = _m13_action("debloat_remove_promo_apps")
    assert action.items_command and action.preview_command
    assert action.undo_command is None
    for text in (action.items_command, action.preview_command):
        assert "Remove-AppxPackage" not in text


def test_m13_promo_apps_lists_installed_matches_with_a_data_hint():
    from portablefix import items as items_mod

    result, ran = _run_promo("items_command", target=_client())
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == []
    assert "AppX packages of the signed-in user " + CLIENT_SID in result.stdout
    found = {i.id: i for i in items_mod.parse_items(result.stdout.splitlines())}
    assert set(found) == {"Microsoft.BingNews", "Microsoft.MicrosoftStickyNotes", "SpotifyAB.SpotifyMusic"}
    assert found["Microsoft.BingNews"].risk_hint == "SAFE"
    assert found["Microsoft.MicrosoftStickyNotes"].risk_hint == "MODERATE"
    assert found["SpotifyAB.SpotifyMusic"].risk_hint == "MODERATE"
    assert "user's data" in found["Microsoft.MicrosoftStickyNotes"].detail


def test_m13_promo_apps_removes_only_picked_listed_apps():
    result, ran = _run_promo("command", items=["Microsoft.BingNews", "Contoso.Notes"], target=_client())
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == ["STUB Remove-AppxPackage Microsoft.BingNews user=" + CLIENT_SID]
    assert "Skipped Contoso.Notes: not on the removal list." in result.stdout
    assert "Removed packages: 1, errors: 0" in result.stdout


def test_m13_promo_apps_preview_names_what_would_go_and_removes_nothing():
    result, ran = _run_promo("preview_command", items=["Microsoft.MicrosoftStickyNotes", "Microsoft.BingWeather"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == []
    assert "Would remove: Microsoft.MicrosoftStickyNotes 6.0" in result.stdout
    assert "Not installed, nothing to do: Microsoft.BingWeather" in result.stdout


def test_m13_provisioning_removal_keeps_apps_that_hold_user_data():
    command = _m13_action("debloat_remove_provisioned").command
    for kept in ("StickyNotes", "windowscommunicationsapps", "OutlookForWindows", "ZuneMusic", "Spotify", "Xbox", "YourPhone"):
        assert kept not in command, kept


def test_m13_list_installed_reads_the_signed_in_users_packages():
    command = _m13_action("debloat_list_installed").command
    stubs = [
        "function Get-AppxPackage { [CmdletBinding()] param($Name, $User) "
        "[Console]::Out.WriteLine('STUB Get-AppxPackage user=' + $User) }",
        "if ((Get-Command Get-AppxPackage | Select-Object -First 1).CommandType -ne 'Function') "
        f"{{ exit {STUB_GUARD_EXIT} }}",
    ]
    plan = build_execution_plan(command, dry_run=False, target_user=_client(), harden_backups=False)
    result = subprocess.run(
        [_pwsh_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(stubs + [plan.argv[-1]])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AppX packages of the signed-in user " + CLIENT_SID in result.stdout
    assert "STUB Get-AppxPackage user=" + CLIENT_SID in result.stdout


def test_get_help_is_not_a_safe_promo_app_nor_removed_for_new_users():
    # Review 2 M2-20: Windows 11 Settings troubleshooters open in Get Help.
    actions = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for field in ("items_command", "command"):
        text = getattr(actions["debloat_remove_promo_apps"], field)
        promo = text.split("$promo = @(", 1)[1].split(")", 1)[0]
        user = text.split("$userApps = @(", 1)[1].split(")", 1)[0]
        assert "Microsoft.GetHelp" not in promo and "'Microsoft.GetHelp'" in user, field
    assert "Microsoft.GetHelp" not in actions["debloat_remove_provisioned"].command

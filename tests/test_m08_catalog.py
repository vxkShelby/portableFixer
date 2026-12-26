import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from report_rig import ps_quote, registry_stub, run_ps

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m08_security" / "actions.yaml"


def test_m08_catalog_loads_30_actions_in_security_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m08_security"
    assert module.category == ModuleCategory.SECURITY
    assert len(module.actions) == 30


def test_m08_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert len(by_risk[RiskLevel.SAFE]) == 21
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "hard_uac_restore_default",
        "sec_wpbt_disable",
        "sec_restore_taskmgr_regedit",
        "hard_disable_smb1",
        "hard_disable_rdp",
        "hard_firewall_enable_all",
        "hard_smartscreen_default",
    }
    assert set(by_risk[RiskLevel.REQUIRES_REBOOT]) == {"hard_lsa_protection_enable"}
    assert by_risk[RiskLevel.DESTRUCTIVE] == ["hard_disable_autologon"]


def test_m08_catalog_only_hardening_actions_have_undo_command():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for undoable in (
        "hard_uac_restore_default",
        "sec_wpbt_disable",
        "sec_restore_taskmgr_regedit",
        "hard_disable_smb1",
        "hard_disable_rdp",
        "hard_firewall_enable_all",
        "hard_lsa_protection_enable",
        "hard_smartscreen_default",
    ):
        assert by_id[undoable].undo_command is not None, undoable
    for not_undoable in (
        "sec_firewall_status",
        "sec_uac_status",
        "sec_rdp_status",
        "sec_autologon_check",
        "sec_listening_ports_audit",
        "sec_root_cert_audit",
        "sec_bootsector_check",
        "sec_hidden_process_heuristic",
        "sec_process_signature_audit",
        "sec_local_admins",
        "sec_recent_local_accounts",
        "sec_password_never_expires",
        "sec_windows_update_last",
        "sec_hosts_anomaly",
        "sec_suspicious_scheduled_tasks",
        "sec_wdigest_status",
        "sec_exploit_mitigation_baseline",
        "hello_pin_status_report",
    ):
        assert by_id[not_undoable].undo_command is None, not_undoable


def test_m08_catalog_rdp_and_lsa_protection_excluded_from_select_all():
    # hard_disable_rdp can self-lockout an active RDP session the instant it
    # runs, and hard_lsa_protection_enable can break older AV/backup/VPN
    # drivers at the *next* boot when the technician may not be present -
    # both must require a deliberate, individual checkbox, never get swept
    # in by a bulk "select all" in their risk tab or category.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["hard_disable_rdp"].exclude_from_select_all is True
    assert by_id["hard_lsa_protection_enable"].exclude_from_select_all is True
    for action_id in (
        "hard_disable_smb1",
        "hard_firewall_enable_all",
        "hard_smartscreen_default",
    ):
        assert by_id[action_id].exclude_from_select_all is False, action_id


def test_m08_catalog_lsa_protection_uses_reversible_non_uefi_locked_value():
    # Per Microsoft's LSA protection docs it is RunAsPPL=1 that sets a UEFI
    # variable (on Secure Boot PCs) which a registry delete cannot clear -
    # 2 is the no-UEFI-lock value a registry undo can really turn off, but
    # Windows only enforces 2 from Windows 11 22H2 (build 22621). Older
    # builds must be refused outright rather than quietly given 1.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "hard_lsa_protection_enable")
    assert "-Value 2" in action.command
    assert "-Value 1" not in action.command
    assert "[Environment]::OSVersion.Version.Build" in action.command
    assert "-ge 22621" in action.command
    refusal = action.command.split("if (-not $supported)", 1)[1].split("}", 1)[0]
    assert "exit 1" in refusal
    assert "RunAsPPL=2" in action.description_en
    assert "22621" in action.description_en
    assert "22621" in action.description_sk


def test_m08_catalog_autologon_is_confirmed_as_irreversible():
    # The deleted password is deliberately saved nowhere (that would only move
    # the secret), so no undo can bring autologon back: the review must ask
    # for the "irreversible" tick and select-all must skip it.
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "hard_disable_autologon")
    assert action.risk == RiskLevel.DESTRUCTIVE and not action.has_undo
    assert action.exclude_from_select_all
    assert "CANNOT BE UNDONE" in action.description_en and "NEDÁ SA VRÁTIŤ" in action.description_sk


FIREWALL_STUBS = [
    # The parameter type of the real Set-NetFirewallProfile: PowerShell
    # converts text to it, but not a [bool].
    "Add-Type 'public enum GpoBoolean { False = 0, True = 1, NotConfigured = 2 }'",
    "function Get-NetFirewallProfile { foreach ($p in @(@('Domain', 'True'), @('Private', 'False'), @('Public', 'NotConfigured'))) "
    "{ [pscustomobject]@{ Name = $p[0]; Enabled = [GpoBoolean]$p[1] } } }",
    "function Set-NetFirewallProfile { [CmdletBinding()] param([string[]] $Name, [switch] $All, [GpoBoolean] $Enabled) "
    "Write-Output ('SET ' + $(if ($All) { 'all' } else { $Name }) + ' ' + $Enabled) }",
]


def test_m08_firewall_undo_restores_every_saved_profile_state(tmp_path):
    from report_rig import ps_quote, run_ps

    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "hard_firewall_enable_all")
    stubs = [f"$env:ProgramData = {ps_quote(tmp_path)}", *FIREWALL_STUBS]
    names = ("Get-NetFirewallProfile", "Set-NetFirewallProfile")
    result = run_ps(action.command, stubs, names)
    assert result.returncode == 0 and "SET all True" in result.stdout, result.stdout + result.stderr
    result = run_ps(action.undo_command, stubs, names)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("SET ")] == [
        "SET Domain True", "SET Private False", "SET Public NotConfigured"]


def test_m08_catalog_autologon_check_never_prints_the_password_itself():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "sec_autologon_check")
    assert "DefaultPassword" in action.command
    assert "+ $p.DefaultPassword" not in action.command
    assert "[bool]$p.DefaultPassword" in action.command


def test_m08_catalog_covers_expected_audit_surfaces():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "sec_local_accounts_report",
        "sec_firewall_status",
        "sec_uac_status",
        "sec_rdp_status",
        "sec_autologon_check",
        "hard_uac_restore_default",
        "sec_wpbt_disable",
        "sec_listening_ports_audit",
        "sec_root_cert_audit",
        "sec_bootsector_check",
        "sec_hidden_process_heuristic",
        "sec_process_signature_audit",
        "sec_restore_taskmgr_regedit",
        "sec_local_admins",
        "sec_recent_local_accounts",
        "sec_password_never_expires",
        "sec_windows_update_last",
        "sec_hosts_anomaly",
        "sec_suspicious_scheduled_tasks",
        "hard_disable_smb1",
        "hard_disable_rdp",
        "hard_firewall_enable_all",
        "hard_disable_autologon",
        "hard_lsa_protection_enable",
        "hard_smartscreen_default",
        "sec_wdigest_status",
        "sec_exploit_mitigation_baseline",
        "sec_lsa_runasppl_status",
        "sec_smart_app_control_status",
        "hello_pin_status_report",
    }


def test_m08_catalog_wdigest_and_exploit_baseline_are_read_only_with_a_clear_verdict():
    # research-security-audit.md 5.10/5.12: status reads only (disabling
    # WDigest or applying mitigations is hardening, not audit). Each emits a
    # security finding so the dashboard tile gets a verdict, not a raw value.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id, finding_id in (
        ("sec_wdigest_status", "security.wdigest"),
        ("sec_exploit_mitigation_baseline", "security.exploit_protection"),
    ):
        action = by_id[action_id]
        assert action.risk == RiskLevel.SAFE, action_id
        assert action.undo_command is None and action.check_command is None, action_id
        assert f"id = '{finding_id}'" in action.command, action_id
        assert "area = 'security'" in action.command, action_id
        for verb in ("Set-ItemProperty", "Remove-ItemProperty", "New-Item", "Set-ProcessMitigation"):
            assert verb not in action.command, (action_id, verb)

    wdigest = by_id["sec_wdigest_status"].command
    assert "SecurityProviders\\WDigest" in wdigest
    assert "-Name UseLogonCredential" in wdigest
    # Only the value 1 is the credential-caching state; absent/0 is off.
    assert "if ($v -eq 1) { $sev = 'critical'" in wdigest

    baseline = by_id["sec_exploit_mitigation_baseline"].command
    assert "Get-ProcessMitigation -System -EA Stop" in baseline
    # Reshaped into named rows, not a dump of the nested policy objects.
    for prop in ("$m.Dep.Enable", "$m.Aslr.ForceRelocateImages", "$m.Aslr.BottomUp",
                 "$m.Aslr.HighEntropy", "$m.Cfg.Enable"):
        assert prop in baseline, prop
    assert "Format-List *" not in baseline
    assert "DataExecutionPrevention_SupportPolicy" in baseline


def test_m08_catalog_rootkit_adjacent_heuristics_disclose_their_own_limits():
    # These three deliberately do NOT claim to be real kernel-level rootkit
    # detection (that needs a signed kernel driver, which this app does not
    # have) - each description must say so explicitly rather than let a user
    # assume PortableFix caught something it structurally cannot catch.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "kernel" in by_id["sec_hidden_process_heuristic"].description_en.lower()
    assert "not real bootkit detection" in by_id["sec_bootsector_check"].description_en.lower()
    for action_id in ("sec_bootsector_check", "sec_hidden_process_heuristic", "sec_process_signature_audit"):
        assert by_id[action_id].risk == RiskLevel.SAFE, action_id


def test_m08_catalog_new_account_and_network_audits_are_safe_and_reversible_dont_apply():
    # sec_local_admins / sec_recent_local_accounts / sec_password_never_expires /
    # sec_windows_update_last / sec_hosts_anomaly / sec_suspicious_scheduled_tasks
    # are read-only account/network audit additions (research-security-additions.md
    # Bucket A) - all SAFE, none mutate anything so none need an undo_command.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in (
        "sec_local_admins",
        "sec_recent_local_accounts",
        "sec_password_never_expires",
        "sec_windows_update_last",
        "sec_hosts_anomaly",
        "sec_suspicious_scheduled_tasks",
    ):
        assert by_id[action_id].risk == RiskLevel.SAFE, action_id
        assert by_id[action_id].undo_command is None, action_id


def test_m08_catalog_noisy_new_audits_disclose_their_false_positive_risk():
    # Both of these routinely flag entirely benign, common cases (a household
    # with its own ad-block hosts file; legit auto-updaters running from
    # AppData) - the description must say so, not present raw output as a verdict.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "benign" in by_id["sec_hosts_anomaly"].description_en.lower()
    assert "not an automatic verdict" in by_id["sec_suspicious_scheduled_tasks"].description_en.lower()


def test_m08_catalog_password_never_expires_only_flags_enabled_accounts():
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "sec_password_never_expires")
    assert "$_.Enabled -eq $true" in action.command


def test_m08_catalog_uac_restore_verifies_the_registry_write_actually_worked():
    # Set-ItemProperty on this HKLM policy key throws a non-terminating
    # SecurityException without administrator, which -EA SilentlyContinue
    # (or no -EA at all) would swallow while still claiming success.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "hard_uac_restore_default")
    assert "-EA Stop" in action.command
    assert "exit 1" in action.command
    assert "-EA Stop" in action.undo_command
    assert "throw 'see the message above'" in action.undo_command


# --- Hardening undos restore the captured prior state ---

# Each of these used to undo to a fixed weak state (SMB1 on, RDP on,
# AutoAdminLogon '1', RunAsPPL/DisableWpbtExecution removed), and undo.ps1
# records an undo for every exit-0 run - so re-running the batch on an
# already-hardened PC and then running undo.ps1 left it *less* secure than
# before PortableFix touched it.
BACKED_UP_HARDENING_IDS = (
    "hard_disable_smb1",
    "hard_disable_rdp",
    "sec_wpbt_disable",
    "hard_lsa_protection_enable",
)


def test_m08_catalog_hardening_actions_save_prior_state_and_undo_reads_it_conditionally():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in BACKED_UP_HARDENING_IDS:
        action = by_id[action_id]
        backup = f"{action_id}_backup.json"
        assert backup in action.command, action_id
        assert backup in action.undo_command, action_id
        # Kept only within the visit (Test-PfFresh), and written with
        # -EA Stop so a backup that can't be written aborts the run before
        # anything changes instead of leaving undo to act on a stale file.
        assert "if (-not (Test-Path $bk))" not in action.command, action_id
        assert "Set-Content -Path $bk -Encoding UTF8 -EA Stop" in action.command, action_id
        assert "if (Test-Path $bk)" in action.undo_command, action_id
        assert "No backup found - nothing changed." in action.undo_command, action_id


def test_m08_catalog_hardening_backups_live_in_the_locked_down_programdata_folder():
    # The backup decides whether undo weakens security, so a standard user
    # must not be able to edit it between the run and the undo: the central
    # prelude (backup_acl.HARDEN_PS) locks the folder to SYSTEM/Administrators
    # and no per-action icacls re-grants the invoking user.
    from portablefix.backup_acl import HARDEN_PS
    from portablefix.executor import build_execution_plan

    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in BACKED_UP_HARDENING_IDS:
        command = by_id[action_id].command
        assert "icacls" not in command and "$env:USERNAME" not in command, action_id
        assert build_execution_plan(command, dry_run=False).argv[-1].startswith(HARDEN_PS), action_id


def test_m08_catalog_hardening_backup_is_written_before_the_change():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    first_change = {
        "hard_disable_smb1": "Set-SmbServerConfiguration",
        "hard_disable_rdp": "Set-ItemProperty",
        "sec_wpbt_disable": "Set-ItemProperty",
        "hard_lsa_protection_enable": "Set-ItemProperty",
    }
    for action_id, change in first_change.items():
        command = by_id[action_id].command
        assert command.index("Set-Content -Path $bk") < command.index(change), action_id


def test_m08_catalog_hardening_undos_only_weaken_when_the_saved_state_was_weak():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}

    smb1 = by_id["hard_disable_smb1"].undo_command
    assert "if ($b.EnableSMB1Protocol -eq $true)" in smb1
    assert smb1.index("$b.EnableSMB1Protocol -eq $true") < smb1.index("-EnableSMB1Protocol $true")

    rdp = by_id["hard_disable_rdp"]
    assert "EnabledRuleNames" in rdp.command
    assert "'absent' -eq $b.fDenyTSConnections" in rdp.undo_command
    assert "-Value ([int]$b.fDenyTSConnections)" in rdp.undo_command
    assert "-Value 0" not in rdp.undo_command
    # Re-enables exactly the rules that were enabled before, never the
    # whole group (which would also open rules that were deliberately off).
    assert "Enable-NetFirewallRule -Name $names" in rdp.undo_command
    assert "Enable-NetFirewallRule -Group" not in rdp.undo_command

    wpbt = by_id["sec_wpbt_disable"].undo_command
    assert "'absent' -eq $b.DisableWpbtExecution" in wpbt
    assert wpbt.index("'absent' -eq $b.DisableWpbtExecution") < wpbt.index("Remove-ItemProperty")

    lsa = by_id["hard_lsa_protection_enable"].undo_command
    assert "[string]$b.Wrote -ne '2'" in lsa
    assert "'absent' -eq $b.RunAsPPL" in lsa
    assert lsa.index("$b.Wrote -ne '2'") < lsa.index("Remove-ItemProperty")


def test_m08_catalog_lsa_protection_leaves_an_already_enabled_setting_alone():
    # 1 (possibly UEFI-locked on purpose by the owner/IT) or 2 already
    # protects LSASS - overwriting either is pointless at best; the backup
    # still records 'unchanged' so an undo recorded for this no-op run
    # changes nothing.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "hard_lsa_protection_enable")
    assert "$already = ($v -eq 1 -or $v -eq 2)" in action.command
    assert "'unchanged'" in action.command
    already = action.command.split("if ($already)", 1)[1].split("}", 1)[0]
    assert "exit 0" in already
    assert action.command.index("if ($already)") < action.command.index("-Value 2")


def test_m08_catalog_autologon_never_reads_or_saves_the_password():
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "hard_disable_autologon")
    assert "Remove-ItemProperty -Path $w -Name DefaultPassword" in action.command
    assert "Get-ItemProperty -Path $w -Name AutoAdminLogon" in action.command
    assert action.command.count("Get-ItemProperty") == 1
    assert "Set-Content" not in action.command and "$bk" not in action.command


def test_m08_catalog_autologon_clears_the_lsa_secret_too():
    # Sysinternals Autologon keeps the password in the LSA secret
    # DefaultPassword, not in the registry value - clearing the Winlogon
    # values alone leaves it readable by SYSTEM/administrators.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "hard_disable_autologon")
    assert "LsaStorePrivateData" in action.command
    assert "[PfLsa]::Clear('DefaultPassword')" in action.command
    # STATUS_OBJECT_NAME_NOT_FOUND counts as cleared; other failures warn, never fail.
    assert "-1073741772" in action.command
    lsa_part = action.command[action.command.index("Add-PfType"):]
    assert "exit 1" not in lsa_part and "WARNING" in lsa_part
    assert "LSA" in action.description_en and "LSA" in action.description_sk


def test_m08_catalog_undos_never_exit_0_early():
    # undo.ps1 concatenates every recorded undo_command into one script, so
    # an `exit 0` in one step ("nothing to do") would silently skip every
    # undo step after it.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        if action.undo_command:
            assert "exit 0" not in action.undo_command, action.id


def test_m08_catalog_selectors_are_locale_independent():
    # Display names are translated on non-English Windows (the Remote
    # Desktop rule group and the Administrators group both have Slovak
    # names), so -DisplayGroup 'Remote Desktop' / -Group 'Administrators'
    # silently matched nothing there. The resource ID and well-known SID
    # are the same on every language.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action in module.actions:
        for text in (action.command, action.undo_command, action.preview_command):
            if text:
                assert "-DisplayGroup '" not in text, action.id
                assert "-Group 'Administrators'" not in text, action.id
    assert "-Group '@FirewallAPI.dll,-28752'" in by_id["sec_rdp_status"].command
    assert "$grp = '@FirewallAPI.dll,-28752'" in by_id["hard_disable_rdp"].command
    assert "Get-NetFirewallRule -Group $grp" in by_id["hard_disable_rdp"].command
    assert "Disable-NetFirewallRule -Group $grp" in by_id["hard_disable_rdp"].command
    assert "Get-LocalGroupMember -SID 'S-1-5-32-544'" in by_id["sec_local_admins"].command


def test_m08_catalog_changed_undo_descriptions_mention_the_saved_prior_state():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in BACKED_UP_HARDENING_IDS:
        action = by_id[action_id]
        assert "undo restores the state saved before the run" in action.description_en, action_id
        assert "undo obnoví stav uložený pred behom" in action.description_sk, action_id
        assert f"{action_id}_backup.json" in action.description_en, action_id
        assert f"{action_id}_backup.json" in action.description_sk, action_id


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


# The target is Windows PowerShell 5.1: every script must parse, and none may
# use PS7-only syntax (??, ?., ternary, &&/||) that pwsh accepts but 5.1
# rejects at run time - so the check still means something under pwsh.
# Scripts go through a file, not an env var: together they exceed the
# 32767-character limit of a single Windows environment variable.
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


def test_m08_catalog_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    module = load_module(CATALOG_PATH)
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in module.actions
        for field in ("command", "undo_command", "preview_command")
        if getattr(a, field)
    }
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    env = os.environ.copy()
    env["PFSCRIPTS_FILE"] = str(scripts_file)
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=env, capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


# --- sec_lsa_runasppl_status ------------------------------------------------------

LSA_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Lsa"


def _lsa_run(values):
    from report_rig import registry_stub, run_ps

    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "sec_lsa_runasppl_status")
    return action, run_ps(action.command, [registry_stub({LSA_KEY: values} if values is not None else {})])


def test_m08_lsa_status_is_a_read_only_locale_free_registry_report():
    action, _ = _lsa_run({})
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None and action.items_command is None
    assert "RunAsPPL" in action.command
    for verb in ("Set-ItemProperty", "Remove-ItemProperty", "New-Item", "Set-ProcessMitigation", "reg ", "bcdedit"):
        assert verb not in action.command, verb


def test_m08_lsa_status_reports_each_registry_state():
    expected = {1: "configured on", 2: "configured on", 0: "switched off (RunAsPPL=0)"}
    for value, text in expected.items():
        _, result = _lsa_run({"RunAsPPL": value})
        assert result.returncode == 0, result.stderr
        assert f"RunAsPPL: {value}" in result.stdout and text in result.stdout, value
    _, result = _lsa_run(None)
    assert "RunAsPPL: not set" in result.stdout and "RunAsPPL is not set" in result.stdout


# --- sec_smart_app_control_status ---------------------------------------------------

CI_POLICY_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy"
CI_CONFIG_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\CI\\Config"
HVCI_KEY = "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\DeviceGuard\\Scenarios\\HypervisorEnforcedCodeIntegrity"


def _sac_run(policy=None, config=None, hvci=None, running="@(1, 2)", events=0):
    from report_rig import registry_stub, run_ps

    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "sec_smart_app_control_status")
    tables = {}
    for key, values in ((CI_POLICY_KEY, policy), (CI_CONFIG_KEY, config), (HVCI_KEY, hvci)):
        if values is not None:
            tables[key] = values
    cim = ("function Get-CimInstance { [CmdletBinding()] param([string] $Namespace, [string] $ClassName) "
           + ("throw 'denied' }" if running is None else f"[pscustomobject]@{{ SecurityServicesRunning = {running} }} }}"))
    winevent = ("function Get-WinEvent { [CmdletBinding()] param($FilterHashtable, $MaxEvents) "
                f"if ({events} -gt 0) {{ 1..{events} | ForEach-Object {{ [pscustomobject]@{{ Id = 3077 }} }} }} }}")
    result = run_ps(action.command, [registry_stub(tables), cim, winevent],
                    names=("Get-ItemProperty", "Get-CimInstance", "Get-WinEvent"))
    assert result.returncode == 0, result.stderr
    return action, result.stdout


def test_m08_smart_app_control_report_is_read_only_and_explains_the_repair_tool_impact():
    action, _ = _sac_run()
    assert action.risk == RiskLevel.SAFE
    assert action.undo_command is None and action.check_command is None and action.items_command is None
    for verb in ("Set-ItemProperty", "Remove-ItemProperty", "New-Item", "Set-MpPreference", "Get-Tpm", "reg "):
        assert verb not in action.command, verb
    assert "VerifiedAndReputablePolicyState" in action.command
    assert "unsigned" in action.description_en and "Smart App Control" in action.description_en
    assert "nepodpísané" in action.description_sk


def test_m08_smart_app_control_report_reads_each_state():
    expected = {1: "ON (enforcement)", 2: "EVALUATION mode", 0: "OFF"}
    for value, text in expected.items():
        _, out = _sac_run(policy={"VerifiedAndReputablePolicyState": value})
        assert f"Smart App Control: {text}" in out and f"VerifiedAndReputablePolicyState={value}" in out, value
    _, out = _sac_run(policy={"VerifiedAndReputablePolicyState": 1})
    assert "can block unsigned or unreputable repair tools" in out
    _, out = _sac_run(policy={"VerifiedAndReputablePolicyState": 0})
    assert "it is not the cause of a blocked tool" in out
    _, out = _sac_run()
    assert "Smart App Control: not present" in out and "not active on this PC" in out


def test_m08_smart_app_control_report_shows_hvci_blocklist_and_event_count():
    _, out = _sac_run(policy={"VerifiedAndReputablePolicyState": 0}, hvci={"Enabled": 1},
                      config={"VulnerableDriverBlocklistEnable": 0}, events=4)
    assert "Memory Integrity (HVCI): RUNNING; configured value Enabled=1" in out
    assert "Vulnerable driver blocklist: OFF" in out
    assert "last 7 days (ID 3077 = blocked, 3076 = would have blocked): 4" in out
    _, out = _sac_run(running="@(1)", config={"VulnerableDriverBlocklistEnable": 1})
    assert "Memory Integrity (HVCI): not running; configured value Enabled=not set" in out
    assert "Vulnerable driver blocklist: ON" in out and "PawnIO" in out
    _, out = _sac_run(running=None, events=0)
    assert "Memory Integrity (HVCI): unknown" in out
    assert "Vulnerable driver blocklist: not set" in out


# --- sec_local_accounts_report (review group H) -------------------------------------

def test_local_accounts_report_matches_admins_by_sid_and_flags_risky_accounts():
    from report_rig import run_ps

    base = "S-1-5-21-1-2-3-"
    users = [
        # name, rid, enabled, password required, source, last logon days ago
        ("Spravca", 500, True, True, "Local", 1),
        ("Hosť", 501, False, False, "Local", None),
        ("jana", 1001, True, True, "MicrosoftAccount", 2),
        ("stary", 1002, True, False, "Local", 400),
    ]
    rows = ", ".join(
        f"[pscustomobject]@{{ Name = '{n}'; SID = '{base}{rid}'; Enabled = ${str(e).lower()}; "
        f"PasswordRequired = ${str(p).lower()}; PrincipalSource = '{s}'; "
        f"LastLogon = {'$null' if d is None else f'(Get-Date).AddDays(-{d})'}; PasswordLastSet = $null }}"
        for n, rid, e, p, s, d in users
    )
    stubs = [
        f"function Get-LocalUser {{ [CmdletBinding()] param() @({rows}) }}",
        f"function Get-LocalGroupMember {{ [CmdletBinding()] param([string] $SID) "
        f"[pscustomobject]@{{ Name = 'PC\\Spravca'; SID = '{base}500' }}, [pscustomobject]@{{ Name = 'PC\\jana'; SID = '{base}1001' }} }}",
    ]
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "sec_local_accounts_report")
    assert action.risk == RiskLevel.SAFE and action.undo_command is None
    result = run_ps(action.command, stubs, ("Get-LocalUser", "Get-LocalGroupMember"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Enabled accounts: 3, of them administrators: 2." in result.stdout
    assert " - built-in Administrator (RID 500) is ENABLED: Spravca" in result.stdout
    assert " - no password required: stary" in result.stdout
    assert " - enabled but unused for over 180 days: stary" in result.stdout
    assert "Guest" not in result.stdout.split("CHECK:")[1]  # disabled guest is fine


# --- WP1: Windows Hello PIN status ------------------------------------------

def _hello_run(start_types=None, tpm="ready", ngc="present", events=()):
    """start_types: {service: start type} (None = service missing); tpm:
    ready / notready / denied; ngc: present / missing / denied; events: IDs."""
    from report_rig import run_ps

    types = {"NgcSvc": "Manual", "NgcCtnrSvc": "Manual", "KeyIso": "Manual", "WbioSrvc": "Automatic"}
    types.update(start_types or {})
    table = "; ".join(f"'{n}' = '{t}'" for n, t in types.items() if t)
    service = ("function Get-Service { [CmdletBinding()] param([string] $Name) $t = @{ " + table + " }; "
               "if ($t.ContainsKey($Name)) { [pscustomobject]@{ Name = $Name; Status = 'Stopped'; StartType = $t[$Name] } } }")
    tpm_stub = ("function Get-Tpm { [CmdletBinding()] param() "
                + {"ready": "[pscustomobject]@{ TpmPresent = $true; TpmReady = $true } }",
                   "notready": "[pscustomobject]@{ TpmPresent = $true; TpmReady = $false } }",
                   "denied": "throw 'Prístup zamietnutý' }"}[tpm])
    item = ("function Get-Item { [CmdletBinding()] param([string] $LiteralPath, [switch] $Force) "
            + {"present": "[pscustomobject]@{ FullName = $LiteralPath } }",
               "missing": "throw [System.Management.Automation.ItemNotFoundException]::new('Nenájdené') }",
               "denied": "throw [UnauthorizedAccessException]::new('Prístup zamietnutý') }"}[ngc])
    ids = ", ".join(f"[pscustomobject]@{{ Id = {i} }}" for i in events)
    winevent = ("function Get-WinEvent { [CmdletBinding()] param($FilterHashtable) "
                + (f"@({ids}) }}" if events else "throw 'Nenašli sa žiadne udalosti.' }"))
    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "hello_pin_status_report")
    result = run_ps(action.command, [service, tpm_stub, item, winevent],
                    names=("Get-Service", "Get-Tpm", "Get-Item", "Get-WinEvent"))
    assert result.returncode == 0, result.stdout + result.stderr
    verdicts = [line for line in result.stdout.splitlines() if line.startswith("VERDICT: ")]
    assert len(verdicts) == 1, result.stdout
    return result.stdout, verdicts[0]


def test_hello_pin_all_fine_is_ok_and_points_to_i_forgot_my_pin():
    out, verdict = _hello_run(events=(1, 2, 2))
    assert verdict.startswith("VERDICT: OK")
    assert "NgcSvc: Stopped, start type Manual" in out
    assert "Windows Hello errors in the last 7 days (event ID: count): 2: 2, 1: 1" in out
    assert "I forgot my PIN" in out and "account password is known" in out


def test_hello_pin_disabled_service_or_tpm_not_ready_is_attention():
    _, verdict = _hello_run(start_types={"NgcCtnrSvc": "Disabled"})
    assert verdict.startswith("VERDICT: ATTENTION") and "NgcCtnrSvc is disabled" in verdict
    _, verdict = _hello_run(start_types={"KeyIso": None}, tpm="notready")
    assert "KeyIso is missing" in verdict and "TPM is present but not ready" in verdict
    # The biometric service alone never blocks the PIN.
    _, verdict = _hello_run(start_types={"WbioSrvc": "Disabled"})
    assert verdict.startswith("VERDICT: OK")


@pytest.mark.parametrize("ngc, text", [("missing", "no PIN is set up"), ("denied", "belongs to SYSTEM")])
def test_hello_pin_reports_the_ngc_folder_without_touching_it(ngc, text):
    out, _ = _hello_run(ngc=ngc, tpm="denied")
    assert text in out and "TPM: not readable" in out
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "hello_pin_status_report").command
    for word in ("Remove-Item", "takeown", "icacls", "Set-Acl", ".Message"):
        assert word not in command


# --- Review 3 M2/M3: undo backups of a repeated run, live against stubs ------

POLICY = "\\Software\\Microsoft\\Windows\\CurrentVersion\\Policies\\System"
REG_STUBS = (
    "function Set-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name, $Value, $Type) "
    "if (-not $global:PfReg.ContainsKey($Path)) { $global:PfReg[$Path] = @{} }; $global:PfReg[$Path][$Name] = $Value }; "
    "function Remove-ItemProperty { [CmdletBinding()] param([string] $Path, [string] $Name) if ($global:PfReg.ContainsKey($Path)) { $global:PfReg[$Path].Remove($Name) } }; "
    "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] [string] $Path, [string] $LiteralPath) $p = $Path + $LiteralPath; "
    "if ($p -like '*.json') { Microsoft.PowerShell.Management\\Test-Path -LiteralPath $p } else { ($p -match '^Registry::HKEY_USERS.S-[\\d-]+$') -or $global:PfReg.ContainsKey($p) } }"
)


def _reg_run(tmp_path, script, table, sid=None):
    """Runs a script against an in-memory registry; returns (result, registry after)."""
    prelude = f"$__pfUserHive = 'Registry::HKEY_USERS\\{sid}'; $__pfUserSid = '{sid}'; " if sid else ""
    result = run_ps(
        f"{prelude}{script}; Write-Output ('STATE ' + (ConvertTo-Json $global:PfReg -Compress -Depth 4))",
        [f"$env:ProgramData = {ps_quote(tmp_path)}", registry_stub(table), REG_STUBS],
        ("Get-ItemProperty", "Set-ItemProperty", "Remove-ItemProperty", "Test-Path"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result, json.loads(next(line for line in result.stdout.splitlines() if line.startswith("STATE "))[6:])


def _by_id(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def test_uac_undo_after_two_runs_restores_the_state_before_the_first(tmp_path):
    action, key = _by_id("hard_uac_restore_default"), "HKLM:" + POLICY
    weak = {key: {"EnableLUA": 0, "ConsentPromptBehaviorAdmin": 0, "PromptOnSecureDesktop": 0}}
    _, state = _reg_run(tmp_path, action.command, weak)
    # partly reverted between the runs: still the first-seen values are kept
    state[key]["PromptOnSecureDesktop"] = 0
    result, state = _reg_run(tmp_path, action.command, state)
    assert "kept for undo" in result.stdout and state[key]["EnableLUA"] == 1
    _, state = _reg_run(tmp_path, action.undo_command, state)
    assert state == weak
    result, _ = _reg_run(tmp_path, action.undo_command, state)
    assert "No backup found" in result.stdout


@pytest.mark.parametrize("offset_hours", [-13, 24 * 365], ids=["older-visit", "clock-was-ahead"])
def test_uac_backup_of_another_visit_is_replaced(tmp_path, offset_hours):
    action, key = _by_id("hard_uac_restore_default"), "HKLM:" + POLICY
    _reg_run(tmp_path, action.command, {key: {"EnableLUA": 0}})
    bk = tmp_path / "PortableFix" / "uac_backup.json"
    stamp = bk.stat().st_mtime + offset_hours * 3600
    os.utime(bk, (stamp, stamp))
    result, _ = _reg_run(tmp_path, action.command, {key: {"EnableLUA": 1}})
    assert "kept for undo" not in result.stdout
    assert json.loads(bk.read_text(encoding="utf-8-sig"))["EnableLUA"] == 1


def test_taskmgr_backup_is_per_user_and_the_old_name_still_restores(tmp_path):
    action = _by_id("sec_restore_taskmgr_regedit")
    a, b = "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1002"
    keys = {sid: f"Registry::HKEY_USERS\\{sid}{POLICY}" for sid in (a, b)}
    before = {keys[a]: {"DisableTaskMgr": 1}, keys[b]: {"DisableRegistryTools": 1}}
    _, state = _reg_run(tmp_path, action.command, before, sid=a)
    _, state = _reg_run(tmp_path, action.command, state, sid=b)
    assert state == {keys[a]: {}, keys[b]: {}}
    _, state = _reg_run(tmp_path, action.undo_command, state, sid=b)
    assert state == {keys[a]: {}, keys[b]: {"DisableRegistryTools": 1}}
    # the file a release up to 1.25.0 wrote for user A
    folder = tmp_path / "PortableFix"
    (folder / f"taskmgr_regedit_backup_{a}.json").rename(folder / "taskmgr_regedit_backup.json")
    foreign, state = _reg_run(tmp_path, f"try {{ {action.undo_command} }} catch {{ 'THROWN' }}", state, sid=b)
    assert "belongs to another user" in foreign.stdout and "THROWN" in foreign.stdout
    _, state = _reg_run(tmp_path, action.undo_command, state, sid=a)
    assert state == before and list(folder.iterdir()) == []


def test_taskmgr_run_again_after_an_update_takes_over_the_old_named_backup_of_the_same_user(tmp_path):
    # The run saved the already cleared values under the new per-user name, and undo prefers that file.
    action = _by_id("sec_restore_taskmgr_regedit")
    a, b = "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1002"
    keys = {sid: f"Registry::HKEY_USERS\\{sid}{POLICY}" for sid in (a, b)}
    folder = tmp_path / "PortableFix"
    folder.mkdir()
    legacy = folder / "taskmgr_regedit_backup.json"  # written by 1.25.0 for user A earlier in the visit
    legacy.write_text(json.dumps([{"Path": keys[a], "DisableTaskMgr": 1, "DisableRegistryTools": None}]), encoding="utf-8")
    cleared = {keys[a]: {}, keys[b]: {}}
    _reg_run(tmp_path, action.command, cleared, sid=b)
    assert legacy.exists()  # another user's backup is left alone
    result, state = _reg_run(tmp_path, action.command, cleared, sid=a)
    assert "kept for undo" in result.stdout and not legacy.exists()
    _, state = _reg_run(tmp_path, action.undo_command, state, sid=a)
    assert state[keys[a]] == {"DisableTaskMgr": 1}


@pytest.mark.parametrize("record, restored", [
    ({"RunAsPPL": 2, "Wrote": "unchanged"}, {"RunAsPPL": 0}),  # a no-op run's record: replaced by a run that writes
    ({"RunAsPPL": "absent", "Wrote": 2}, {}),  # the visit's first real change: kept
], ids=["after-a-no-op-run", "after-a-real-run"])
def test_lsa_protection_undo_works_after_a_second_run_in_the_visit_that_writes(tmp_path, record, restored):
    action, lsa = _by_id("hard_lsa_protection_enable"), "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Lsa"
    command = action.command.replace("[Environment]::OSVersion.Version.Build", "22631")  # CI is Server 2022
    assert command != action.command
    bk = tmp_path / "PortableFix" / "hard_lsa_protection_enable_backup.json"
    bk.parent.mkdir()
    bk.write_text(json.dumps(record), encoding="utf-8")
    _, state = _reg_run(tmp_path, command, {lsa: {"RunAsPPL": 0}})  # turned off by hand since the first run
    assert state == {lsa: {"RunAsPPL": 2}}
    _, state = _reg_run(tmp_path, action.undo_command, state)
    assert state == {lsa: restored} and not bk.exists()

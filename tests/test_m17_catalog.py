from pathlib import Path

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m17_browser_deep" / "actions.yaml"


def test_m17_catalog_loads_6_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m17_browser_deep"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 6


def test_m17_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "browser_extensions_report",
        "browser_policy_report",
        "browser_homepage_search_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "browser_reset_chrome_profile",
        "browser_reset_edge_profile",
    }
    assert set(by_risk[RiskLevel.DESTRUCTIVE]) == {"browser_clear_policy_keys"}
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m17_catalog_only_policy_clear_has_undo():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["browser_clear_policy_keys"].undo_command is not None
    for not_undoable in (
        "browser_extensions_report",
        "browser_policy_report",
        "browser_homepage_search_report",
        "browser_reset_chrome_profile",
        "browser_reset_edge_profile",
    ):
        assert by_id[not_undoable].undo_command is None, not_undoable


def test_m17_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "browser_extensions_report",
        "browser_policy_report",
        "browser_homepage_search_report",
        "browser_reset_chrome_profile",
        "browser_reset_edge_profile",
        "browser_clear_policy_keys",
    }


def test_m17_catalog_reports_guard_against_suppressed_error_exit_code_1():
    # Get-ChildItem/-Content on a missing path with -EA SilentlyContinue still
    # leaves $? = $false; as the final statement that flips the process exit
    # code to 1 even though nothing actually failed. Each report guards this.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "if (Test-Path -LiteralPath $ffDir -PathType Container)" in by_id["browser_extensions_report"].command
    assert "'--- End ---'" in by_id["browser_policy_report"].command
    assert "'--- End ---'" in by_id["browser_homepage_search_report"].command


def test_m17_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m17_catalog_profile_resets_fail_the_action_if_rename_fails():
    # Same discipline as the Outlook profile reset: Rename-Item's default
    # ErrorActionPreference is Continue, so without -EA Stop + a catch a
    # failed rename (browser still running, file locked) would still print
    # the success message and exit 0.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("browser_reset_chrome_profile", "browser_reset_edge_profile"):
        command = by_id[action_id].command
        assert "-EA Stop" in command, action_id
        assert "catch" in command, action_id
        assert "exit 1" in command, action_id


def test_m17_clear_policy_keys_verifies_the_keys_are_actually_gone():
    # Remove-Item on an HKLM key with -EA SilentlyContinue silently no-ops
    # without administrator - the command must Test-Path each key
    # afterward and only claim success if it is actually gone.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "browser_clear_policy_keys")
    assert "if (Test-Path -Path $e.P) { $failed += $e.R }" in action.command
    # Domain refusal, old backup not set aside, failed backup, failed removal.
    assert action.command.count("exit 1") == 4
    assert action.command.index("reg export") < action.command.index("Remove-Item")


def test_m17_clear_policy_keys_refuses_on_domain_joined_or_mdm_enrolled_machine():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    command = by_id["browser_clear_policy_keys"].command
    assert "dsregcmd" in command
    assert "PartOfDomain" in command
    assert "exit 1" in command


# --- G23: every profile, every Chromium browser; resets never kill ----------
#
# The extensions and homepage/search reports used to read only
# "User Data\Default" of Chrome and Edge. They now share the m02
# browser_cache_sweep enumeration (Chrome, Edge, Brave, Vivaldi, Opera,
# Opera GX; every profile folder with a Preferences file, Opera's main
# profile and _side_profiles) - a hijacker that lands in "Profile 2" or in
# Brave is no longer invisible. The profile resets used to Stop-Process the
# browser without asking; they now refuse (exit 1, nothing changed) while it
# runs - see the action descriptions for why.

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

from test_m02_catalog import _chromium_profile, _run_browser_ps  # noqa: E402
from test_safe_delete import PARSE_CHECKER, _powershell_or_skip  # noqa: E402

M02_PATH = CATALOG_PATH.parent.parent / "m02_cleanup" / "actions.yaml"


def _m17(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _prefs(profile: Path, data: dict, name: str = "Preferences") -> None:
    profile.mkdir(parents=True, exist_ok=True)
    (profile / name).write_text(json.dumps(data), encoding="utf-8")


def _ext(name: str, state: int) -> dict:
    return {"manifest": {"name": name}, "state": state}


def test_m17_commands_parse_without_powershell_7_only_syntax(tmp_path):
    scripts = {a.id: a.command for a in load_module(CATALOG_PATH).actions}
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=dict(os.environ, PFSCRIPTS_FILE=str(scripts_file)),
        capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


def test_m17_reports_share_the_cache_sweep_profile_enumeration():
    # One enumeration for the whole app: the reports cannot drift from the
    # sweep (a browser or profile layout added to one but not the other).
    sweep = next(a for a in load_module(M02_PATH).actions if a.id == "browser_cache_sweep").command
    # The helpers (Test-PfRealDir, Get-PfProfiles) are the shared prelude's.
    shared = sweep[sweep.index("$la = $env:LOCALAPPDATA") : sweep.index("$cacheRels = ")]
    assert "$browsers = @(" in shared
    for action_id in ("browser_extensions_report", "browser_homepage_search_report"):
        command = _m17(action_id).command
        assert command.startswith(shared), action_id
        assert "Get-PfProfiles" in helpers_for(command), action_id
        assert "User Data\\Default" not in command, action_id
        # Windows PowerShell 5.1 reads a BOM-less file as ANSI - non-ASCII
        # extension names and homepages would come out garbled.
        assert "-Raw -EA Stop" not in command, action_id
        assert "-Raw -Encoding UTF8 -EA Stop" in command, action_id


def test_m17_no_action_closes_a_browser():
    for action in load_module(CATALOG_PATH).actions:
        assert "Stop-Process" not in action.command, action.id
        assert "taskkill" not in action.command.lower(), action.id


def test_m17_extensions_report_lists_every_profile_of_every_browser(tmp_path):
    local = tmp_path / "Local"
    roaming = tmp_path / "Roaming"
    chrome = local / "Google" / "Chrome" / "User Data"
    # Secure Preferences and Preferences each hold part of the list; an
    # entry without a manifest in one file is filled from the other.
    _prefs(chrome / "Default", {"extensions": {"settings": {"aaa": _ext("Good Ext", 1), "bbb": {"state": 1}}}},
           "Secure Preferences")
    _prefs(chrome / "Default", {"extensions": {"settings": {"bbb": _ext("Evil Toolbar", 0)}}})
    # Newer Chromium drops "state": no disable_reasons means enabled.
    _prefs(chrome / "Profile 2", {"extensions": {"settings": {
        "ccc": {"manifest": {"name": "Coupon Helper"}},
        "ddd": {"manifest": {"name": "Blocked Addon"}, "disable_reasons": [1]},
        "ggg": {"state": 1},
    }}})
    (chrome / "Profile 3").mkdir(parents=True)
    (chrome / "Profile 3" / "Preferences").write_text("{not json", encoding="utf-8")
    (chrome / "Crashpad").mkdir()  # no Preferences - not a profile
    _prefs(local / "BraveSoftware" / "Brave-Browser" / "User Data" / "Default",
           {"extensions": {"settings": {"ddd": _ext("Brave Addon", 1)}}})
    opera = roaming / "Opera Software" / "Opera Stable"
    _prefs(opera, {"extensions": {"settings": {"eee": _ext("Opera Main Ext", 1)}}})
    _prefs(opera / "_side_profiles" / "77", {"extensions": {"settings": {"fff": _ext("Opera Side Ext", 1)}}})
    for fx, addon, active in (("a1.default-release", "uBlock", True), ("b2.work", "Shady VPN", False)):
        p = roaming / "Mozilla" / "Firefox" / "Profiles" / fx
        p.mkdir(parents=True)
        (p / "extensions.json").write_text(json.dumps({"addons": [{"defaultLocale": {"name": addon}, "active": active}]}),
                                           encoding="utf-8")
    result, _ = _run_browser_ps(tmp_path, _m17("browser_extensions_report").command, local, roaming)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    for header in (
        "--- Chrome / Default (2 extensions) ---",
        "--- Chrome / Profile 2 (3 extensions) ---",
        "--- Brave / Default (1 extensions) ---",
        "--- Opera / (main) (1 extensions) ---",
        "--- Opera / _side_profiles\\77 (1 extensions) ---",
        "--- Firefox / a1.default-release (1 extensions) ---",
        "--- Firefox / b2.work (1 extensions) ---",
    ):
        assert header in out, header + "\n" + out
    for name in ("Good Ext", "Evil Toolbar", "Coupon Helper", "Brave Addon", "Opera Main Ext", "Opera Side Ext",
                 "uBlock", "Shady VPN"):
        assert name in out, name
    lines = out.splitlines()
    for line in ("  enabled   Good Ext", "  disabled  Evil Toolbar", "  enabled   Coupon Helper", "  disabled  Blocked Addon",
                 "  enabled   (ggg)", "  enabled   Opera Side Ext", "  enabled   uBlock", "  disabled  Shady VPN"):
        assert line in lines, line + "\n" + out
    assert "Chrome / Profile 3: could not parse preferences file." in out
    assert "Crashpad" not in out
    assert out.rstrip().endswith("--- End ---")


def test_m17_extensions_report_with_no_browsers_and_no_appdata_exits_zero(tmp_path):
    result, _ = _run_browser_ps(tmp_path, _m17("browser_extensions_report").command, tmp_path / "Local", None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "--- End ---"


def test_m17_homepage_report_shows_every_profile_of_every_browser(tmp_path):
    local = tmp_path / "Local"
    roaming = tmp_path / "Roaming"
    _prefs(local / "Google" / "Chrome" / "User Data" / "Default",
           {"homepage": "https://www.google.com", "default_search_provider": {"name": "Google"}})
    _prefs(local / "Google" / "Chrome" / "User Data" / "Profile 1", {
        "homepage": "http://search.hijacker.example",
        "default_search_provider": {"name": "HijackSearch"},
        "default_search_provider_data": {"template_url_data": {"url": "http://search.hijacker.example/?q={searchTerms}"}},
        "session": {"restore_on_startup": 4, "startup_urls": ["http://a.example", "http://b.example"]},
    })
    _prefs(local / "Microsoft" / "Edge" / "User Data" / "Profile 4", {"homepage": "https://www.msn.com"})
    _prefs(local / "Vivaldi" / "User Data" / "Default", {"homepage": "https://vivaldi.com"})
    _prefs(roaming / "Opera Software" / "Opera GX Stable", {"homepage": "https://gx.example"})
    bad = local / "BraveSoftware" / "Brave-Browser" / "User Data" / "Default"
    bad.mkdir(parents=True)
    (bad / "Preferences").write_text("{broken", encoding="utf-8")
    result, _ = _run_browser_ps(tmp_path, _m17("browser_homepage_search_report").command, local, roaming)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    blocks = re.split(r"(?m)^--- ", out)
    by_name = {b.split(" ---", 1)[0]: b for b in blocks if " ---" in b}
    assert "Homepage: https://www.google.com" in by_name["Chrome / Default"]
    hijacked = by_name["Chrome / Profile 1"]
    assert "Homepage: http://search.hijacker.example" in hijacked
    assert "Default search: HijackSearch" in hijacked
    assert "Search URL: http://search.hijacker.example/?q={searchTerms}" in hijacked
    assert "Startup URLs: http://a.example, http://b.example" in hijacked
    assert "Homepage: https://www.msn.com" in by_name["Edge / Profile 4"]
    assert "Homepage: https://vivaldi.com" in by_name["Vivaldi / Default"]
    assert "Homepage: https://gx.example" in by_name["Opera GX / (main)"]
    assert "Brave / Default: could not parse preferences file." in out
    assert out.rstrip().endswith("--- End ---")


def test_m17_homepage_report_falls_back_to_the_search_engine_short_name(tmp_path):
    # Current Chromium mostly drops default_search_provider.name; the engine's
    # name lives only in template_url_data.short_name.
    local = tmp_path / "Local"
    _prefs(local / "Google" / "Chrome" / "User Data" / "Default", {
        "default_search_provider_data": {"template_url_data": {
            "short_name": "HijackSearch", "url": "http://search.hijacker.example/?q={searchTerms}"}},
    })
    result, _ = _run_browser_ps(tmp_path, _m17("browser_homepage_search_report").command, local, None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Default search: HijackSearch" in result.stdout.splitlines(), result.stdout


def test_m17_extensions_report_finds_firefox_profiles_under_a_path_with_brackets(tmp_path):
    # A user name with [ ] must not turn the Firefox profile path into a
    # wildcard that silently matches nothing.
    roaming = tmp_path / "Roaming [x]"
    p = roaming / "Mozilla" / "Firefox" / "Profiles" / "a1.default-release"
    p.mkdir(parents=True)
    (p / "extensions.json").write_text(json.dumps({"addons": [{"defaultLocale": {"name": "uBlock"}, "active": True}]}),
                                       encoding="utf-8")
    result, _ = _run_browser_ps(tmp_path, _m17("browser_extensions_report").command, tmp_path / "Local", roaming)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--- Firefox / a1.default-release (1 extensions) ---" in result.stdout, result.stdout
    assert "  enabled   uBlock" in result.stdout.splitlines(), result.stdout


# --- browser_clear_policy_keys: export verified per key, every policy hive --

POLICY_KEYS = {
    "HKLM:\\SOFTWARE\\Policies\\Google\\Chrome", "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Edge",
    "HKLM:\\SOFTWARE\\WOW6432Node\\Policies\\Google\\Chrome", "HKLM:\\SOFTWARE\\WOW6432Node\\Policies\\Microsoft\\Edge",
    "HKCU:\\SOFTWARE\\Policies\\Google\\Chrome", "HKCU:\\SOFTWARE\\Policies\\Microsoft\\Edge",
}
POLICY_STUBS = r"""
function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $p = $(if ($LiteralPath) { $LiteralPath } else { $Path }); if ($p -like 'HK*:*') { return $global:__pfKeys.Contains($p) }; Microsoft.PowerShell.Management\Test-Path -LiteralPath $p }
function Remove-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, [switch] $Recurse, [switch] $Force) if ($LiteralPath) { [IO.File]::Delete($LiteralPath); return }; [Console]::Out.WriteLine('STUB Remove-Item ' + $Path); $global:__pfKeys.Remove($Path) | Out-Null }
function reg { $a = @($args); [Console]::Out.WriteLine('STUB reg ' + ($a -join ' ')); if ($a[0] -eq 'export') { if ($env:PF_EXPORT_FAIL) { [IO.File]::WriteAllText($a[2], 'half'); $global:LASTEXITCODE = 1; return }; [IO.File]::WriteAllText($a[2], 'Windows Registry Editor Version 5.00') }; $global:LASTEXITCODE = 0 }
function dsregcmd { 'AzureAdJoined : NO'; $global:LASTEXITCODE = 0 }
function Get-CimInstance { [CmdletBinding()] param($ClassName) [pscustomobject]@{ PartOfDomain = $false } }
foreach ($n in 'Test-Path', 'Remove-Item', 'reg', 'dsregcmd', 'Get-CimInstance') { if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') { exit 97 } }
"""

# Copied from the 1.26.0 catalog.
UNDO_1_26_0 = (
    r"""$dir = "$env:ProgramData\PortableFix\browser_policy"; $restored = @(); """
    r"""foreach ($n in 'chrome_hklm', 'edge_hklm', 'chrome_wow', 'edge_wow', 'chrome_user', 'edge_user') { $f = Join-Path $dir ($n + '.reg'); """
    r"""if (-not (Test-Path -LiteralPath $f)) { continue }; reg import $f 2>$null | Out-Null; """
    r"""if ($LASTEXITCODE -eq 0) { $restored += $n } else { Write-Output ('reg import of ' + $f + ' failed (exit code ' + $LASTEXITCODE + ').') } }; """
    r"""if ($restored.Count) { Write-Output ('Browser policy keys restored from: ' + ($restored -join ', ') + '.') } else { Write-Output 'No browser policy backup found - nothing to restore.' }"""
)


def _run_policy_clear(tmp_path, field="command", keys=POLICY_KEYS, export_fail=False, sid="S-1-5-21-1", undo=None):
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    script = "\n".join([
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8",
        f"$env:ProgramData = '{program_data}'", f"$env:PF_EXPORT_FAIL = '{'1' if export_fail else ''}'",
        "$global:__pfKeys = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)",
        *[f"[void]$global:__pfKeys.Add('{k}')" for k in sorted(keys)],
        POLICY_STUBS, f"$__pfUserSid = '{sid}'", undo or getattr(_m17("browser_clear_policy_keys"), field),
    ])
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", helpers_for(script) + script],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != 97, "a system tool was not stubbed - refusing to run the real one"
    return result, [line for line in result.stdout.splitlines() if line.startswith("STUB ")], program_data / "PortableFix" / "browser_policy"


def test_m17_clear_policy_keys_does_not_remove_a_key_whose_backup_failed(tmp_path):
    # reg export of a key used to be fire-and-forget (2>$null | Out-Null):
    # with no .reg file the key was deleted anyway and undo imported nothing.
    result, ran, folder = _run_policy_clear(tmp_path, export_fail=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "failed - not removing it. Nothing was changed." in result.stdout
    assert [line for line in ran if line.startswith("STUB Remove-Item")] == []
    assert list(folder.iterdir()) == []  # a rerun must not keep a half-written file as the first backup


CHROME = {"HKLM:\\SOFTWARE\\Policies\\Google\\Chrome", "HKCU:\\SOFTWARE\\Policies\\Google\\Chrome"}


def _imported(ran):
    return sorted(line.rsplit("\\", 1)[1] for line in ran if line.startswith("STUB reg import"))


def test_m17_clear_policy_keys_rerun_keeps_the_first_export_for_undo(tmp_path):
    _, _, folder = _run_policy_clear(tmp_path, keys=CHROME)
    first = ["chrome_hklm.reg", "chrome_user_S-1-5-21-1.reg"]
    for name in first:
        (folder / name).write_text("original", encoding="utf-8")
    result, _, _ = _run_policy_clear(tmp_path, keys=CHROME)
    assert result.returncode == 0 and "kept for undo" in result.stdout, result.stdout + result.stderr
    assert [(folder / name).read_text(encoding="utf-8") for name in first] == ["original"] * 2
    assert len(list(folder.glob("chrome_*_????????_??????.reg"))) == 2
    _, ran, _ = _run_policy_clear(tmp_path, field="undo_command")
    assert _imported(ran) == first


def test_m17_clear_policy_keys_keeps_two_users_apart_and_the_files_of_1_26_0(tmp_path):
    folder = tmp_path / "ProgramData" / "PortableFix" / "browser_policy"
    folder.mkdir(parents=True)
    old = folder / "chrome_user.reg"
    old.write_text("saved by 1.26.0", encoding="utf-8")
    user_key = {"HKCU:\\SOFTWARE\\Policies\\Google\\Chrome"}
    for sid in ("S-1-5-21-1", "S-1-5-21-2"):
        result, _, _ = _run_policy_clear(tmp_path, keys=user_key, sid=sid)
        assert result.returncode == 0 and "kept for undo" not in result.stdout, result.stdout + result.stderr
    _, ran, _ = _run_policy_clear(tmp_path, field="undo_command", sid="S-1-5-21-2")
    assert _imported(ran) == ["chrome_user_S-1-5-21-2.reg"]
    assert (folder / "chrome_user_S-1-5-21-1.reg").exists()
    # The undo.ps1 of 1.26.0 carries its own command, with the old names.
    assert old.read_text(encoding="utf-8") == "saved by 1.26.0"
    _, ran, _ = _run_policy_clear(tmp_path, undo=UNDO_1_26_0)
    assert _imported(ran) == ["chrome_user.reg"]


def test_m17_clear_policy_keys_backs_up_and_removes_every_policy_hive(tmp_path):
    result, ran, folder = _run_policy_clear(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    removed = {line.split(" ", 2)[2] for line in ran if line.startswith("STUB Remove-Item")}
    assert removed == POLICY_KEYS
    assert sorted(p.name for p in folder.iterdir()) == [
        "chrome_hklm.reg", "chrome_user_S-1-5-21-1.reg", "chrome_wow.reg",
        "edge_hklm.reg", "edge_user_S-1-5-21-1.reg", "edge_wow.reg",
    ]
    assert "STUB reg export HKU\\S-1-5-21-1\\SOFTWARE\\Policies\\Google\\Chrome" in "\n".join(ran)
    assert "HKLM\\SOFTWARE\\WOW6432Node\\Policies\\Microsoft\\Edge" in result.stdout
    # Undo imports only the files that exist.
    (folder / "edge_wow.reg").unlink()
    result, ran, _ = _run_policy_clear(tmp_path, field="undo_command")
    assert result.returncode == 0, result.stdout + result.stderr
    imported = [line.rsplit("\\", 1)[1] for line in ran if line.startswith("STUB reg import")]
    assert sorted(imported) == [
        "chrome_hklm.reg", "chrome_user_S-1-5-21-1.reg", "chrome_wow.reg", "edge_hklm.reg", "edge_user_S-1-5-21-1.reg",
    ]


@pytest.mark.parametrize("age_hours, imports", [(1, 6), (13, 0)])
def test_m17_undo_never_imports_the_backups_of_an_earlier_visit(tmp_path, age_hours, imports):
    _, _, folder = _run_policy_clear(tmp_path)
    for backup in folder.iterdir():
        stamp = backup.stat().st_mtime - age_hours * 3600
        os.utime(backup, (stamp, stamp))
    result, ran, _ = _run_policy_clear(tmp_path, keys=set())  # nothing left to remove: exit 0, so undo is recorded
    assert result.returncode == 0 and ran == [], result.stdout + result.stderr
    # Set aside, not deleted: they may be the only copy of the old policy.
    assert len(list(folder.glob("*.reg.old"))) == 6 - imports
    result, ran, _ = _run_policy_clear(tmp_path, field="undo_command")
    assert len([line for line in ran if line.startswith("STUB reg import")]) == imports, result.stdout + result.stderr
    assert list(folder.glob("*.reg")) == []  # imported once, then consumed


def test_m17_clear_policy_keys_with_no_policy_present_removes_nothing(tmp_path):
    result, ran, _ = _run_policy_clear(tmp_path, keys=set())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing to remove" in result.stdout and ran == []
    result, ran, _ = _run_policy_clear(tmp_path, field="undo_command")
    assert "No browser policy backup found" in result.stdout and ran == []


def test_m17_policy_report_lists_the_same_keys_the_clear_action_removes():
    report = _m17("browser_policy_report").command
    clear = _m17("browser_clear_policy_keys").command
    for key in POLICY_KEYS:
        text = key.replace("HKCU:", "' + $uh + '")
        assert text in clear.replace("($uh + '", "' + $uh + '"), key
        assert text in report.replace("($uh + '", "' + $uh + '"), key
    assert "HKCU:\\" not in report and "HKCU:\\" not in clear


def _reset_tree(local: Path, rel: str) -> Path:
    root = local.joinpath(*rel.split("/"))
    _chromium_profile(root / "Default")
    _prefs(root / "Profile 1", {})
    _prefs(root / "Default.bak-20250101_000000", {})
    return root


RESETS = [
    ("browser_reset_chrome_profile", "chrome", "Chrome", "Google/Chrome/User Data"),
    ("browser_reset_edge_profile", "msedge", "Edge", "Microsoft/Edge/User Data"),
]


@pytest.mark.parametrize("action_id, proc, label, rel", RESETS)
def test_m17_profile_reset_refuses_while_the_browser_runs_and_changes_nothing(tmp_path, action_id, proc, label, rel):
    # Killing the browser discards the client's open tabs and unsaved form
    # input and can cut a Preferences write in half; the reset's job is the
    # profile, not closing the browser - the technician closes it first.
    local = tmp_path / "Local"
    root = _reset_tree(local, rel)
    before = sorted(p.name for p in root.iterdir())
    result, stops = _run_browser_ps(tmp_path, _m17(action_id).command, local, None, running=(proc,))
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"{label} is running - refusing to reset the profile" in result.stdout
    assert "Nothing was changed." in result.stdout
    # Startup boost keeps msedge alive with every window closed and out of the
    # tray - "close Edge" alone would send the technician into the same refusal.
    assert ("Startup boost" in result.stdout) == (proc == "msedge"), result.stdout
    assert sorted(p.name for p in root.iterdir()) == before
    assert (root / "Default" / "Preferences").exists()
    assert stops == []


@pytest.mark.parametrize("action_id, proc, label, rel", RESETS)
def test_m17_profile_reset_renames_default_and_names_the_profiles_it_left(tmp_path, action_id, proc, label, rel):
    local = tmp_path / "Local"
    root = _reset_tree(local, rel)
    other = "msedge" if proc == "chrome" else "chrome"
    result, stops = _run_browser_ps(tmp_path, _m17(action_id).command, local, None, running=(other,))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (root / "Default").exists()
    backups = sorted(p.name for p in root.iterdir() if p.name.startswith("Default.bak-") and p.name != "Default.bak-20250101_000000")
    assert len(backups) == 1 and (root / backups[0] / "Cookies").exists()
    assert f"{label} profile reset. Old profile saved as " in result.stdout
    # Other profiles are not reset - they are named so the technician knows.
    assert "Other profiles left unchanged: Profile 1" in result.stdout, result.stdout
    assert (root / "Profile 1" / "Preferences").exists()
    assert stops == []


@pytest.mark.parametrize("action_id, proc, label, rel", RESETS)
def test_m17_profile_reset_without_a_default_profile_says_so(tmp_path, action_id, proc, label, rel):
    result, _ = _run_browser_ps(tmp_path, _m17(action_id).command, tmp_path / "Local", None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{label} default profile not found." in result.stdout


def test_m17_profile_reset_descriptions_state_the_refusal_instead_of_closing():
    for action_id in ("browser_reset_chrome_profile", "browser_reset_edge_profile"):
        action = _m17(action_id)
        assert "bez varovania" not in action.description_sk and "without asking" not in action.description_en
        assert "odmietne" in action.description_sk and "refuses" in action.description_en
        assert "Default" in action.description_sk and "Default" in action.description_en


def test_m17_report_descriptions_name_all_profiles_and_browsers():
    for action_id in ("browser_extensions_report", "browser_homepage_search_report"):
        action = _m17(action_id)
        assert "len profil Default" not in action.description_sk
        assert "Default profile only" not in action.description_en
        for browser in ("Brave", "Vivaldi", "Opera"):
            assert browser in action.description_sk and browser in action.description_en, (action_id, browser)
        assert "všetk" in action.description_sk and "every profile" in action.description_en


# --- the profile folder is the signed-in user's, not the technician's -------

PROFILE_ROOT_SNIPPET = (
    "$pfUserLocal = $env:LOCALAPPDATA; $pfUserRoaming = $env:APPDATA; $pfProfile = ''; if ($__pfUserSid) { "
    "$pfProfile = [string](Get-ItemProperty -Path ('Registry::HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\ProfileList\\' + $__pfUserSid) "
    "-Name ProfileImagePath -EA SilentlyContinue).ProfileImagePath; if ($pfProfile) { $pfUserLocal = $pfProfile + '\\AppData\\Local'; "
    "$pfUserRoaming = $pfProfile + '\\AppData\\Roaming' } }; "
)
PROFILE_ACTIONS = ("browser_reset_chrome_profile", "browser_reset_edge_profile", "browser_extensions_report", "browser_homepage_search_report")


def test_m17_profile_actions_share_the_profile_root_snippet():
    # Over the shoulder $env:LOCALAPPDATA is the technician's; the signed-in
    # user's profile comes from ProfileList\<sid>\ProfileImagePath.
    for action_id in PROFILE_ACTIONS:
        command = _m17(action_id).command
        assert PROFILE_ROOT_SNIPPET in command, action_id
        assert "$env:LOCALAPPDATA\\" not in command and "$env:APPDATA\\" not in command, action_id


def _client_profile_script(action_id: str, profile: Path, own_sid: bool = False) -> str:
    # The executor's prelude names the client's SID; ProfileList answers
    # with the client's profile folder.
    sid = "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value" if own_sid else "'S-1-5-21-7777-8888-9999-1002'"
    return (
        f"$__pfUserSid = {sid}; "
        "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) "
        "if ($Path -like ('*ProfileList\\' + $__pfUserSid)) { [pscustomobject]@{ ProfileImagePath = "
        + "'" + str(profile).replace("'", "''") + "' } } }; "
        + _m17(action_id).command
    )


@pytest.mark.parametrize("action_id, proc, label, rel", RESETS)
def test_m17_profile_reset_targets_the_signed_in_users_profile_folder(tmp_path, action_id, proc, label, rel):
    # The folder comes from ProfileList, never from $env:LOCALAPPDATA.
    technician = tmp_path / "Local-technician"
    technician_root = _reset_tree(technician, rel)
    client = tmp_path / "Users" / "klient"
    client_root = _reset_tree(client / "AppData" / "Local", rel)
    result, _ = _run_browser_ps(tmp_path, _client_profile_script(action_id, client, own_sid=True), technician, None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (client_root / "Default").exists()
    assert (technician_root / "Default" / "Preferences").exists()
    assert str(client_root) in result.stdout


@pytest.mark.parametrize("action_id, proc, label, rel", RESETS)
def test_m17_profile_reset_refuses_when_the_signed_in_user_is_another_account(tmp_path, action_id, proc, label, rel):
    # Over the shoulder the client controls the profile an admin rename would
    # run in - refused, as the m02 per-user cleanups do.
    technician_root = _reset_tree(tmp_path / "Local-technician", rel)
    client = tmp_path / "Users" / "klient"
    client_root = _reset_tree(client / "AppData" / "Local", rel)
    result, _ = _run_browser_ps(tmp_path, _client_profile_script(action_id, client), tmp_path / "Local-technician", None)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Signed-in user differs from the elevated account" in result.stdout
    assert "Nothing was changed." in result.stdout
    assert (client_root / "Default" / "Preferences").exists()
    assert (technician_root / "Default" / "Preferences").exists()


def test_m17_reports_read_the_signed_in_users_browsers(tmp_path):
    technician = tmp_path / "Local-technician"
    _prefs(technician / "Google" / "Chrome" / "User Data" / "Default",
           {"extensions": {"settings": {"ttt": _ext("Technician Ext", 1)}}, "homepage": "https://technician.example"})
    client = tmp_path / "Users" / "klient"
    _prefs(client / "AppData" / "Local" / "Google" / "Chrome" / "User Data" / "Default",
           {"extensions": {"settings": {"ccc": _ext("Client Ext", 1)}}, "homepage": "http://hijack.example"})
    _prefs(client / "AppData" / "Roaming" / "Opera Software" / "Opera Stable",
           {"extensions": {"settings": {"ooo": _ext("Client Opera Ext", 1)}}})
    ff = client / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles" / "c1.default"
    ff.mkdir(parents=True)
    (ff / "extensions.json").write_text(json.dumps({"addons": [{"defaultLocale": {"name": "Client FF Ext"}, "active": True}]}),
                                        encoding="utf-8")
    result, _ = _run_browser_ps(tmp_path, _client_profile_script("browser_extensions_report", client), technician, tmp_path / "Roaming-technician")
    assert result.returncode == 0, result.stdout + result.stderr
    for name in ("Client Ext", "Client Opera Ext", "Client FF Ext"):
        assert name in result.stdout, name + "\n" + result.stdout
    assert "Technician Ext" not in result.stdout
    result, _ = _run_browser_ps(tmp_path, _client_profile_script("browser_homepage_search_report", client), technician, None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Homepage: http://hijack.example" in result.stdout and "technician.example" not in result.stdout

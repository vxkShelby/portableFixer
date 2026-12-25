"""Every script of the shipped catalog - command, preview, undo, check,
item listing and cleanup of every action - parses with the Windows
PowerShell 5.1 parser and uses no PowerShell 7-only syntax (review T3),
together with the shared helper functions PortableFix puts in front of it
(portablefix/ps_helpers.py, review A1). One powershell.exe per module; the
per-module catalog tests keep their own, narrower checks."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.module_engine import load_catalog
from portablefix.ps_helpers import HELPERS, helpers_for
from test_m05_catalog import PARSE_CHECKER

REPO_ROOT = Path(__file__).resolve().parent.parent
FIELDS = ("command", "preview_command", "undo_command", "check_command", "items_command", "cleanup_command")
MODULES, LOAD_ERRORS = load_catalog(REPO_ROOT)
# CreateProcess caps a whole command line at 32767 characters, the
# terminating NUL included.
MAX_COMMAND_LINE_CHARS = 32766


def _scripts(modules):
    for module in modules:
        for a in module.actions:
            for field in FIELDS:
                script = getattr(a, field)
                if script:
                    yield module, a, field, script


def _parse(scripts: dict, tmp_path) -> None:
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 (powershell.exe) not available")
    assert scripts
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=dict(os.environ, PFSCRIPTS_FILE=str(scripts_file)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


def test_the_whole_catalog_loads():
    assert LOAD_ERRORS == []
    assert len(MODULES) > 20


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.module_id)
def test_catalog_scripts_parse_on_powershell_5_1(module, tmp_path):
    _parse({f"{a.id}.{field}": helpers_for(s) + s for _, a, field, s in _scripts([module])}, tmp_path)


def test_the_shared_helpers_parse_on_powershell_5_1(tmp_path):
    _parse({name: body for name, body in HELPERS.items()} | {"all": helpers_for(" ".join(HELPERS))}, tmp_path)


def test_no_action_defines_its_own_copy_of_a_shared_helper():
    copies = [
        f"{a.id}.{field}: {name}"
        for _, a, field, script in _scripts(MODULES)
        for name in HELPERS
        if re.search(r"(?i)\bfunction\s+" + re.escape(name) + r"(?![\w-])", script)
    ]
    assert copies == []


def test_no_script_compiles_in_the_users_temp_folder():
    # Add-Type compiles in %TEMP%, which the signed-in user can write even while
    # the action runs elevated. Add-PfType compiles in an administrators-only folder.
    compiles = re.compile(r"(?i)\bAdd-Type\s+[^\w\s]|\bcsc\.exe|CodeDom")
    sources = {f"{a.id}.{field}": script for _, a, field, script in _scripts(MODULES)}
    sources |= {p.name: p.read_text(encoding="utf-8") for p in (REPO_ROOT / "Modules").rglob("*.ps1")}
    assert [name for name, text in sources.items() if compiles.search(text)] == []


def test_add_pftype_compiles_in_an_administrators_only_folder_and_restores_temp(tmp_path):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 (powershell.exe) not available")
    # The stub stands in for the compiler and shows the folder it would write to.
    script = (
        "$admin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole('Administrators'); "
        "$real = Get-Command Add-Type -CommandType Cmdlet; "
        "function Add-Type([string]$TypeDefinition) { $script:seen = $env:TEMP; $f = $env:TEMP + '\\probe.txt'; [IO.File]::WriteAllText($f, 'x'); "
        "$script:sddl = @($env:TEMP, $f | ForEach-Object { if ([IO.Directory]::Exists($_)) { $i = New-Object IO.DirectoryInfo $_ } else { $i = New-Object IO.FileInfo $_ }; "
        "$i.GetAccessControl().GetSecurityDescriptorSddlForm('Owner, Access') }); "
        "$script:same = $env:TMP -eq $env:TEMP; & $real -TypeDefinition $TypeDefinition -EA Stop }; "
        + helpers_for("Add-PfType")
        + "Add-PfType 'public static class PfProbe { public static int Two() { return 2; } }'; $two = [PfProbe]::Two(); "
        "$failed = $false; try { Add-PfType 'not C#' } catch { $failed = $true }; "
        "ConvertTo-Json @{ admin = $admin; seen = $seen; sddl = $sddl; same = $same; two = $two; failed = $failed; "
        "tmp = $env:TMP; temp = $env:TEMP; left = [IO.Directory]::Exists($seen) }"
    )
    temp, tmp = tmp_path / "temp", tmp_path / "tmp"
    temp.mkdir()
    tmp.mkdir()
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=dict(os.environ, TEMP=str(temp), TMP=str(tmp)), capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    got = json.loads(result.stdout)
    assert got["two"] == 2 and got["failed"]
    assert (got["temp"], got["tmp"]) == (str(temp), str(tmp))
    if not got["admin"]:
        assert got["seen"] == str(temp)
        return
    assert got["same"] and not got["left"]
    assert Path(got["seen"]).parent == Path(os.environ["SystemRoot"])
    for sddl in got["sddl"]:
        assert set(re.findall(r";([^;)]+)\)", sddl)) == {"SY", "BA", "OW"}, sddl
        assert re.search(r"\(A;[^;]*;RC;;;OW\)", sddl), sddl
    # The file's owner may be the user's own account: only the owner rights entry keeps it out.
    assert got["sddl"][0].startswith("O:BA") and "D:P" in got["sddl"][0], got["sddl"][0]


def test_every_shared_helper_is_used_by_at_least_two_actions():
    users = {name: set() for name in HELPERS}
    for _, a, _, script in _scripts(MODULES):
        added = helpers_for(script)
        for name, body in HELPERS.items():
            if body in added:
                users[name].add(a.id)
    assert {name: ids for name, ids in users.items() if len(ids) < 2} == {}


def test_helpers_for_adds_only_what_a_script_calls_and_what_those_call():
    assert helpers_for("Write-Output 'hello'") == ""
    assert helpers_for("$x = Get-PfVal 'HKLM:\\X' 'Y'") == HELPERS["Get-PfVal"] + "; "
    # Get-PfProfiles calls Test-PfRealDir, Grant-PfAdminTree calls Get-PfOwnerSid.
    assert helpers_for("Get-PfProfiles $r $false") == HELPERS["Test-PfRealDir"] + "; " + HELPERS["Get-PfProfiles"] + "; "
    assert helpers_for("Grant-PfAdminTree $p") == HELPERS["Get-PfOwnerSid"] + "; " + HELPERS["Grant-PfAdminTree"] + "; "
    # A longer name that only starts with a helper's is not a call of it.
    assert helpers_for("Get-PfValue 'x'") == ""


def test_every_catalog_script_fits_one_command_line_with_everything_a_run_adds():
    # Imported here: executor needs Qt, the rest of this file does not.
    from portablefix.executor import build_execution_plan
    from portablefix.target_user import DIFFERENT, TargetUser

    long_path = Path("C:\\" + "p" * 256)
    sid = "S-1-5-21-4294967295-4294967295-4294967295-4294967295"
    user = TargetUser(status=DIFFERENT, target_sid=sid, admin_protection=True, profile=str(long_path))
    variables = {name: str(long_path) for name in ("__pfScannersLib", "__pfScannerCache", "__pfJobDir")}
    too_long = []
    for _, a, field, script in _scripts(MODULES):
        plan = build_execution_plan(
            script, dry_run=False, temp_protect=long_path, ops_state=long_path, target_user=user,
            items_file=long_path, item_ids=["x"], variables=variables, cleanup_command=a.cleanup_command if field == "command" else None,
        )
        for argv in filter(None, (plan.argv, plan.cleanup_argv)):
            # What subprocess passes to CreateProcess, quotes escaped.
            length = len(subprocess.list2cmdline(argv))
            if length > MAX_COMMAND_LINE_CHARS:
                too_long.append(f"{a.id}.{field}: {length}")
    assert too_long == []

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
# CreateProcess caps a whole command line at 32767 characters; the script
# goes in as one -Command argument next to the prelude variables.
MAX_SCRIPT_CHARS = 30000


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


def test_every_catalog_script_with_its_helpers_fits_one_command_line():
    too_long = [
        f"{a.id}.{field}: {len(helpers_for(s) + s)}"
        for _, a, field, s in _scripts(MODULES)
        if len(helpers_for(s) + s) > MAX_SCRIPT_CHARS
    ]
    assert too_long == []

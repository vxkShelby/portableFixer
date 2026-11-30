"""Every script of the shipped catalog - command, preview, undo, check and
item listing of every action - parses with the Windows PowerShell 5.1 parser
and uses no PowerShell 7-only syntax (review T3). One powershell.exe per
module; the per-module catalog tests keep their own, narrower checks."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from portablefix.module_engine import load_catalog
from test_m05_catalog import PARSE_CHECKER

REPO_ROOT = Path(__file__).resolve().parent.parent
FIELDS = ("command", "preview_command", "undo_command", "check_command", "items_command")
MODULES, LOAD_ERRORS = load_catalog(REPO_ROOT)


def test_the_whole_catalog_loads():
    assert LOAD_ERRORS == []
    assert len(MODULES) > 20


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.module_id)
def test_catalog_scripts_parse_on_powershell_5_1(module, tmp_path):
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 (powershell.exe) not available")
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in module.actions
        for field in FIELDS
        if getattr(a, field)
    }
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

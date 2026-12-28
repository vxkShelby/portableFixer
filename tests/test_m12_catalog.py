from pathlib import Path

from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m12_online" / "actions.yaml"


def test_m12_catalog_loads_5_actions_in_diagnostics_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m12_online"
    assert module.category == ModuleCategory.DIAGNOSTICS
    assert len(module.actions) == 5


def test_m12_catalog_risk_and_undo():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    for action_id in ("online_connectivity_ladder", "online_dns_benchmark", "online_proxy_check", "online_speed_test"):
        assert by_id[action_id].risk == RiskLevel.SAFE, action_id
        assert by_id[action_id].undo_command is None, action_id
    assert by_id["online_proxy_reset"].risk == RiskLevel.MODERATE
    assert by_id["online_proxy_reset"].undo_command is not None


def test_m12_catalog_covers_connectivity_dns_and_proxy():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "online_connectivity_ladder",
        "online_dns_benchmark",
        "online_proxy_check",
        "online_proxy_reset",
        "online_speed_test",
    }


# --- online_proxy_reset: per-run backup that includes the WinHTTP proxy --------
#
# Runs in Windows PowerShell with the registry cmdlets and netsh shadowed by
# functions (the script exits 97 unless each name resolves to its stub), so
# nothing on the host changes; %ProgramData% points into tmp_path.

import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

WINHTTP = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Internet Settings\\Connections"
USER_KEY = "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings"
STUBS = r"""
$global:R = @{}; $global:R['HKCU:'] = @{}; $global:R[$env:PF_USER] = @{ ProxyEnable = 1; ProxyServer = '127.0.0.1:8080' }; $global:R[$env:PF_WINHTTP] = @{ WinHttpSettings = [byte[]](1, 2, 3) }
function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath) $p = if ($LiteralPath) { $LiteralPath } else { $Path }; if ($p -like 'HK*') { return $global:R.ContainsKey($p) }; Microsoft.PowerShell.Management\Test-Path -LiteralPath $p }
function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, $Name) $p = if ($LiteralPath) { $LiteralPath } else { $Path }; if ($global:R.ContainsKey($p)) { [pscustomobject]$global:R[$p] } }
function Set-ItemProperty { [CmdletBinding()] param($Path, $LiteralPath, $Name, $Value, $Type) $p = if ($LiteralPath) { $LiteralPath } else { $Path }; $global:R[$p][$Name] = $Value }
function Remove-ItemProperty { [CmdletBinding()] param($Path, $LiteralPath, $Name) $p = if ($LiteralPath) { $LiteralPath } else { $Path }; if ($global:R.ContainsKey($p)) { $global:R[$p].Remove($Name) } }
function netsh { [Console]::Out.WriteLine('NETSH ' + ($args -join ' ')); $global:LASTEXITCODE = [int]$env:PF_NETSH_EXIT; if ($LASTEXITCODE -eq 0) { $global:R[$env:PF_WINHTTP]['WinHttpSettings'] = [byte[]](9) } }
function Pf-Dump { foreach ($k in $env:PF_USER, $env:PF_WINHTTP) { $h = $global:R[$k]; [Console]::Out.WriteLine('STATE ' + $k + '|' + (($h.Keys | Sort-Object | ForEach-Object { $v = $h[$_]; if ($v -is [byte[]]) { $v = [Convert]::ToBase64String($v) }; $_ + '=' + $v }) -join ';')) } }
foreach ($n in 'Test-Path', 'Get-ItemProperty', 'Set-ItemProperty', 'Remove-ItemProperty', 'netsh') { if ((Get-Command $n -EA SilentlyContinue | Select-Object -First 1).CommandType -ne 'Function') { exit 97 } }
"""


def _run_proxy(tmp_path, body: str, netsh_exit=0):
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    env = dict(os.environ, PF_USER=USER_KEY, PF_WINHTTP=WINHTTP, PF_NETSH_EXIT=str(netsh_exit))
    script = f"$env:ProgramData = '{program_data}'\n{STUBS}\n{body}\nPf-Dump"
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode != 97, "a stub did not take effect - refusing to touch the real registry"
    state = dict(line[6:].split("|", 1) for line in result.stdout.splitlines() if line.startswith("STATE "))
    return result, state


def _proxy():
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == "online_proxy_reset")


def test_proxy_reset_undo_also_restores_the_winhttp_proxy(tmp_path):
    # Review M13: netsh winhttp reset proxy was neither backed up nor undone.
    action = _proxy()
    result, state = _run_proxy(tmp_path, f"& {{ {action.command} }}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state[WINHTTP] == "WinHttpSettings=CQ==" and state[USER_KEY] == "ProxyEnable=0"
    result, state = _run_proxy(tmp_path, f"& {{ {action.command} }}; & {{ {action.undo_command} }}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state[WINHTTP] == "WinHttpSettings=AQID"
    assert state[USER_KEY] == "ProxyEnable=1;ProxyServer=127.0.0.1:8080"
    folder = tmp_path / "ProgramData" / "PortableFix"
    assert len(list(folder.glob("proxy_backup_*.json"))) == 1  # the first run's, for its own undo
    assert len(list(folder.glob("restored_proxy_backup_*.json"))) == 1


def test_proxy_reset_changes_nothing_when_the_winhttp_reset_fails(tmp_path):
    action = _proxy()
    result, state = _run_proxy(tmp_path, f"& {{ {action.command} }}", netsh_exit=5)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "nothing changed" in result.stdout
    assert list((tmp_path / "ProgramData" / "PortableFix").glob("proxy_backup_*")) == []


def test_speed_test_that_cannot_connect_is_a_failure(tmp_path):
    command = next(a for a in load_module(CATALOG_PATH).actions if a.id == "online_speed_test").command
    url = "https://speed.cloudflare.com/__down?bytes=25000000"
    assert url in command
    result = _run_proxy(tmp_path, command.replace(url, "http://127.0.0.1:9/"))  # nothing listens there
    result = result[0] if isinstance(result, tuple) else result
    assert result.returncode == 1 and "Speed test failed" in result.stdout, result.stdout + result.stderr

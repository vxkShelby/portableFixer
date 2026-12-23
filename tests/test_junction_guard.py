# tests/test_junction_guard.py
"""An elevated run must never follow a junction/symlink a standard user (or
malware in their session) planted in place of a per-user folder: Get-ChildItem
on a linked cache folder lists the link target's children and Remove-PfSafe
then deletes them as administrator (Remove-PfSafe only protects what is
below the item it is given). Every destructive catalog script that touches a
user-writable root resolves the folder with Test-PfRealDir (or an equivalent
reparse check) first."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from test_m02_catalog import EXPLORER_NAMES, EXPLORER_STUBS, OWN_USER, _run_m02
from test_safe_delete import _powershell_or_skip, _ps_quote

MODULES_DIR = Path(__file__).resolve().parent.parent / "Modules"
FIELDS = ("command", "preview_command", "check_command", "undo_command", "items_command")
USER_ROOT = re.compile(
    r"\$env:(LOCALAPPDATA|APPDATA|TEMP|TMP|USERPROFILE)\b|\$__pfUserProfile\b|\$pfUser(Local|Roaming)\b|GetTempPath\(", re.I
)
DESTRUCTIVE = re.compile(r"Remove-PfSafe|Remove-Item|Rename-Item|Move-Item|Clear-Content|\[IO\.(File|Directory)\]::Delete", re.I)
GUARD = re.compile(r"Test-PfRealDir|Test-PfReparse|ReparsePoint|LinkType", re.I)

# Destructive scripts under a user-writable root that need no link check.
ALLOWED = {
    ("m15_boot_platform", "boot_winre_status", "command"):
        "deletes only its own reagentc output file, created under a fresh random GUID name, by -LiteralPath",
    ("m21_hardware_sensors", "battery_wear", "command"):
        "deletes only its own powercfg report file, created under a fresh random GUID name, by -LiteralPath",
}


def _unguarded():
    hits = set()
    for catalog in sorted(MODULES_DIR.glob("*/actions.yaml")):
        for action in yaml.safe_load(catalog.read_text(encoding="utf-8"))["actions"]:
            command = action.get("command") or ""
            destructive = bool(USER_ROOT.search(command) and DESTRUCTIVE.search(command))
            for field in FIELDS:
                script = action.get(field) or ""
                if not USER_ROOT.search(script):
                    continue
                # A preview of a destructive action must not list through the
                # link either - it would report the target's files as "would go".
                enumerates = destructive and field == "preview_command" and "Get-ChildItem" in script
                if (DESTRUCTIVE.search(script) or enumerates) and not GUARD.search(script):
                    hits.add((catalog.parent.name, action["id"], field))
    return hits


def test_no_destructive_script_under_a_user_writable_root_skips_the_link_check():
    hits = _unguarded()
    assert hits - set(ALLOWED) == set()
    assert set(ALLOWED) - hits == set(), "stale allow-list entry"


def test_temp_log_names_are_never_predictable():
    # An elevated -RedirectStandardOutput into %TEMP% under a guessable name
    # (the PID) lets a planted link redirect the write.
    for catalog in MODULES_DIR.glob("*/actions.yaml"):
        assert "+ $PID + '.txt'" not in catalog.read_text(encoding="utf-8"), catalog


# --- real Windows PowerShell runs: a junction in place of the folder ---------


def _action(module_id, action_id):
    data = yaml.safe_load((MODULES_DIR / module_id / "actions.yaml").read_text(encoding="utf-8"))
    return next(a for a in data["actions"] if a["id"] == action_id)


def _junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command",
         f"New-Item -ItemType Junction -Path {_ps_quote(str(link))} -Target {_ps_quote(str(target))} | Out-Null"],
        capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if not os.path.isdir(link):
        pytest.skip("cannot create a junction here")


def _victim(tmp_path: Path, files) -> tuple[Path, list]:
    victim = tmp_path / "victim"
    for rel in files:
        f = victim / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("precious", encoding="utf-8")
        os.utime(f, (0, 0))  # past every age cutoff
    return victim, sorted(str(p.relative_to(victim)) for p in victim.rglob("*"))


def _assert_intact(victim: Path, before: list) -> None:
    assert sorted(str(p.relative_to(victim)) for p in victim.rglob("*")) == before
    for f in victim.rglob("*"):
        if f.is_file():
            assert f.read_text(encoding="utf-8") == "precious", f


@pytest.mark.parametrize("where", ["D3DSCache", "NVIDIA"])
def test_directx_shader_cache_skips_a_junction_and_keeps_its_target(tmp_path, where):
    local = tmp_path / "Local"
    victim, before = _victim(tmp_path, ["x.bin", "DXCache/x.bin", "GLCache/x.bin", "sub/y.bin"])
    _junction(local / where, victim)
    real = local / "AMD" / "DxCache"
    real.mkdir(parents=True)
    (real / "shader.bin").write_bytes(b"\0" * 10)
    action = _action("m02_cleanup", "directx_shader_cache")
    preview, _ = _run_m02(tmp_path, [], [], OWN_USER + action["preview_command"], {"LOCALAPPDATA": local})
    assert "Would skip, junction/symbolic link not followed: " in preview.stdout and where in preview.stdout, preview.stdout
    assert "Would delete 1 files" in preview.stdout, preview.stdout
    result, _ = _run_m02(tmp_path, [], [], OWN_USER + action["command"], {"LOCALAPPDATA": local})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout and where in result.stdout, result.stdout
    assert "Cleared 1 shader cache folder(s), skipped/locked: 0" in result.stdout, result.stdout
    _assert_intact(victim, before)
    assert os.path.isdir(local / where)  # the link itself is left alone
    assert not (real / "shader.bin").exists()


def _profile(path: Path) -> str:
    return f"$__pfUserProfile = {_ps_quote(str(path))}; "


@pytest.mark.parametrize("where", ["root", "parent"])
def test_user_temp_skips_a_junction_anywhere_on_the_temp_path(tmp_path, where):
    # Every component from the drive root down is checked, not just the last.
    if where == "root":
        victim, before = _victim(tmp_path, ["old.tmp", "dir/old.tmp"])
        temp = tmp_path / "Temp"
        _junction(temp, victim)
    else:
        victim, before = _victim(tmp_path, ["Temp/old.tmp", "Temp/dir/old.tmp"])
        _junction(tmp_path / "AppData", victim)
        temp = tmp_path / "AppData" / "Temp"
    action = _action("m02_cleanup", "user_temp")
    preview, _ = _run_m02(tmp_path, [], [], _profile(tmp_path) + action["preview_command"], {"TEMP": temp})
    assert "Would skip, junction/symbolic link not followed: " in preview.stdout, preview.stdout + preview.stderr
    result, _ = _run_m02(tmp_path, [], [], _profile(tmp_path) + action["command"], {"TEMP": temp})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout, result.stdout
    _assert_intact(victim, before)


@pytest.mark.parametrize("profile", ["elsewhere", None])
def test_user_temp_refuses_a_temp_outside_the_signed_in_users_profile(tmp_path, profile):
    victim, before = _victim(tmp_path, ["Temp/old.tmp"])
    prefix = _profile(tmp_path / "elsewhere") if profile else ""
    action = _action("m02_cleanup", "user_temp")
    preview, _ = _run_m02(tmp_path, [], [], prefix + action["preview_command"], {"TEMP": victim / "Temp"})
    assert preview.returncode == 0 and "Would refuse" in preview.stdout, preview.stdout + preview.stderr
    result, _ = _run_m02(tmp_path, [], [], prefix + action["command"], {"TEMP": victim / "Temp"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "nothing was deleted" in result.stdout, result.stdout
    _assert_intact(victim, before)


def test_wer_reports_skips_a_junction_on_the_way_to_the_user_queue(tmp_path):
    victim, before = _victim(tmp_path, ["ReportQueue/r.wer", "ReportArchive/a.wer"])
    local = tmp_path / "Local"
    _junction(local / "Microsoft" / "Windows" / "WER", victim)
    machine = tmp_path / "PD" / "Microsoft" / "Windows" / "WER" / "ReportQueue"
    machine.mkdir(parents=True)
    (machine / "m.wer").write_bytes(b"x")
    env = {"LOCALAPPDATA": local, "ProgramData": tmp_path / "PD"}
    action = _action("m02_cleanup", "wer_reports")
    preview, _ = _run_m02(tmp_path, [], [], OWN_USER + action["preview_command"], env)
    assert "Would skip, junction/symbolic link not followed: " in preview.stdout, preview.stdout + preview.stderr
    assert "Would delete 1 files" in preview.stdout, preview.stdout
    result, _ = _run_m02(tmp_path, [], [], OWN_USER + action["command"], env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout, result.stdout
    _assert_intact(victim, before)
    assert not machine.exists()


def test_thumbnail_cache_skips_a_junctioned_explorer_folder_without_restarting_explorer(tmp_path):
    victim, before = _victim(tmp_path, ["thumbcache_256.db", "thumbcache_idx.db"])
    local = tmp_path / "Local"
    _junction(local / "Microsoft" / "Windows" / "Explorer", victim)
    action = _action("m02_cleanup", "thumbnail_cache")
    preview, _ = _run_m02(tmp_path, [], [], OWN_USER + action["preview_command"], {"LOCALAPPDATA": local})
    assert "Would skip, junction/symbolic link not followed: " in preview.stdout, preview.stdout + preview.stderr
    result, calls = _run_m02(tmp_path, EXPLORER_STUBS, EXPLORER_NAMES, OWN_USER + action["command"], {"LOCALAPPDATA": local})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout, result.stdout
    assert calls == []
    _assert_intact(victim, before)


@pytest.mark.parametrize("module_id, action_id, rel", [
    ("m17_browser_deep", "browser_reset_chrome_profile", ("Google", "Chrome", "User Data")),
    ("m17_browser_deep", "browser_reset_edge_profile", ("Microsoft", "Edge", "User Data")),
])
def test_browser_profile_reset_refuses_a_junctioned_user_data(tmp_path, module_id, action_id, rel):
    victim, before = _victim(tmp_path, ["Default/Preferences", "Default/keep.txt"])
    local = tmp_path / "Local"
    _junction(local.joinpath(*rel), victim)
    command = _action(module_id, action_id)["command"]
    result, _ = _run_m02(tmp_path, ["function Get-Process { @() }"], ["Get-Process"], command, {"LOCALAPPDATA": local})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout, result.stdout
    _assert_intact(victim, before)


@pytest.mark.parametrize("action_id, rel", [
    ("browser_reset_chrome_profile", ("Google", "Chrome", "User Data")),
    ("browser_reset_edge_profile", ("Microsoft", "Edge", "User Data")),
])
def test_browser_profile_reset_checks_from_the_profile_root(tmp_path, action_id, rel):
    # The signed-in user's profile (ProfileList) is the walk's start: a
    # junctioned AppData above User Data is caught too.
    victim, before = _victim(tmp_path, [str(Path("Local", *rel, "Default", "Preferences"))])
    profile = tmp_path / "Users" / "klient"
    _junction(profile / "AppData", victim)
    script = (
        "$__pfUserSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "function Get-ItemProperty { [CmdletBinding()] param([Parameter(Position=0)] $Path, $Name) "
        f"if ($Path -like ('*ProfileList\\' + $__pfUserSid)) {{ [pscustomobject]@{{ ProfileImagePath = {_ps_quote(str(profile))} }} }} }}; "
        + _action("m17_browser_deep", action_id)["command"]
    )
    result, _ = _run_m02(tmp_path, ["function Get-Process { @() }"], ["Get-Process"], script, {"LOCALAPPDATA": tmp_path / "tech"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Skipped, junction/symbolic link not followed: " in result.stdout and "AppData" in result.stdout, result.stdout
    _assert_intact(victim, before)

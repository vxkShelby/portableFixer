import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from portablefix import target_user
from portablefix.models import ModuleCategory, RiskLevel
from portablefix.module_engine import load_module
from portablefix.ps_helpers import helpers_for

CATALOG_PATH = Path(__file__).resolve().parent.parent / "Modules" / "m18_user_backup" / "actions.yaml"


def test_m18_catalog_loads_12_actions_in_repair_category():
    module = load_module(CATALOG_PATH)
    assert module.module_id == "m18_user_backup"
    assert module.category == ModuleCategory.REPAIR
    assert len(module.actions) == 12


def test_m18_catalog_risk_distribution():
    module = load_module(CATALOG_PATH)
    by_risk = {}
    for action in module.actions:
        by_risk.setdefault(action.risk, []).append(action.id)
    assert set(by_risk[RiskLevel.SAFE]) == {
        "backup_list_existing", "backup_verify_external", "backup_bitlocker_state", "backup_onedrive_state",
        "onedrive_sync_blockers_report",
    }
    assert set(by_risk[RiskLevel.MODERATE]) == {
        "backup_user_folders",
        "backup_restore_latest",
        "backup_user_data_external",
        "backup_restore_from_other_pc",
        "backup_wifi_profiles",
        "backup_oem_product_key",
        "system_protection_enable",
    }
    assert RiskLevel.DESTRUCTIVE not in by_risk
    assert RiskLevel.REQUIRES_REBOOT not in by_risk


def test_m18_catalog_only_backup_creation_has_undo_and_preview():
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert by_id["backup_user_folders"].undo_command is not None
    assert by_id["backup_user_folders"].preview_command is not None
    assert by_id["backup_list_existing"].undo_command is None
    assert by_id["backup_restore_latest"].undo_command is None


def test_m18_catalog_robocopy_exit_code_normalized_to_strict_zero():
    # robocopy's own exit codes 0-7 are success (bitflags), only 8+ is a real
    # failure - the command must translate that before the app's strict
    # exit_code == 0 check treats a normal robocopy run as a failure.
    module = load_module(CATALOG_PATH)
    action = next(a for a in module.actions if a.id == "backup_user_folders")
    assert "$LASTEXITCODE -ge 8" in action.command


def test_m18_catalog_covers_expected_ids():
    module = load_module(CATALOG_PATH)
    ids = {a.id for a in module.actions}
    assert ids == {
        "system_protection_enable",
        "backup_user_folders",
        "backup_list_existing",
        "backup_restore_latest",
        "backup_user_data_external",
        "backup_verify_external",
        "backup_restore_from_other_pc",
        "backup_wifi_profiles",
        "backup_oem_product_key",
        "backup_bitlocker_state",
        "backup_onedrive_state",
        "onedrive_sync_blockers_report",
    }


def test_m18_catalog_every_action_has_both_language_labels_and_descriptions():
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        assert action.label_sk
        assert action.label_en
        assert action.description_sk
        assert action.description_en


def test_m18_catalog_backup_folder_is_locked_by_the_executor_not_re_granted():
    # The executor's HARDEN_PS locks %ProgramData%\PortableFix to SYSTEM and
    # Administrators before the command runs; the command's own icacls used
    # to grant the elevated account Full Control on top of that.
    from portablefix.backup_acl import references_backup_dir

    action = next(a for a in load_module(CATALOG_PATH).actions if a.id == "backup_user_folders")
    assert "icacls" not in action.command
    assert "$env:USERNAME" not in action.command
    assert references_backup_dir(action.command)


def test_m18_backups_never_read_the_process_accounts_profile():
    # Over-the-shoulder elevation / Administrator Protection: HKCU and
    # $env:USERPROFILE are the technician's, never the client's (C1).
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for aid in ("backup_user_folders", "backup_restore_latest", "backup_user_data_external", "backup_restore_from_other_pc"):
        action = by_id[aid]
        for script in (action.command, action.preview_command, action.undo_command):
            if script is None:
                continue
            for env in ("HKCU:", "$env:USERPROFILE", "$env:LOCALAPPDATA", "$env:APPDATA", "$env:USERNAME"):
                assert env not in script, (aid, env)
            assert "$__pfUserProfile" in script, aid


def test_m18_catalog_restore_paths_check_robocopy_exit_code_too():
    # The forward backup command already translates robocopy's bitflag exit
    # codes (0-7 = success, 8+ = real failure) - both restore paths
    # (backup_user_folders' undo, and the standalone backup_restore_latest)
    # run the identical robocopy call and must apply the same check, not
    # just claim "Restored..." unconditionally.
    module = load_module(CATALOG_PATH)
    by_id = {a.id: a for a in module.actions}
    assert "$LASTEXITCODE -ge 8" in by_id["backup_user_folders"].undo_command
    assert "$LASTEXITCODE -ge 8" in by_id["backup_restore_latest"].command


def test_m18_catalog_restore_and_external_backup_exclude_from_select_all():
    # backup_restore_latest is a standalone "restore an old backup" recovery
    # action, and backup_user_data_external needs PortableFix on an external
    # drive and can run for hours - neither may fire as a side effect of
    # "select all" for this category, only when checked deliberately.
    module = load_module(CATALOG_PATH)
    for action in module.actions:
        expected = action.id in {
            "backup_restore_latest", "backup_user_data_external", "backup_wifi_profiles", "backup_oem_product_key",
            "backup_restore_from_other_pc",
        }
        assert action.exclude_from_select_all is expected, action.id


# --- G14: backup to another drive with a SHA-256 manifest, and its verify ---
#
# The commands run below in PowerShell against stubs: robocopy, the volume
# lookups (Get-Partition, Get-CimInstance), the Shell Folders registry read
# and Get-FileHash are functions (functions win command lookup), and the
# script exits 97 unless each name really resolves to the stub. The
# PortableFix drive is a PSDrive E: rooted in tmp_path, named by PORTABLEFIX_ROOT
# alone: the script starts in the Windows folder, as under `pfx engine`. The robocopy stub prints Slovak lines on purpose - nothing may key
# off them.

BACKUP_ID = "backup_user_data_external"
VERIFY_ID = "backup_verify_external"
CLIENT_SID = "S-1-5-21-4444-5555-6666-1002"
CLIENT_HIVE = target_user.hive_path(CLIENT_SID)
USF_KEY = CLIENT_HIVE + "\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders"


def _client(profile) -> target_user.TargetUser:
    return target_user.TargetUser(
        status=target_user.DIFFERENT, process_sid="S-1-5-21-4444-5555-6666-1001", process_user="PC\\technik",
        target_sid=CLIENT_SID, target_user="PC\\klient", session_id=1, profile=str(profile),
    )
STUB_GUARD_EXIT = 97


def _powershell_or_skip() -> str:
    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def _action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def _ps_quote(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


class Box:
    """A fake PC: profile folders, browser profiles and the PortableFix drive."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.drive = tmp_path / "E"
        # The client's profile (from the prelude) - and the technician's, which
        # $env:USERPROFILE & co. point at and nothing may read (C1).
        self.profile = tmp_path / "profile"
        self.local = self.profile / "AppData" / "Local"
        self.roaming = self.profile / "AppData" / "Roaming"
        self.technician = tmp_path / "technik"
        for p in (self.drive, self.profile, self.local, self.roaming, self.technician):
            p.mkdir(parents=True)
        for name in ("Desktop", "Documents", "Downloads", "AppData/Local/Google/Chrome/User Data/Default"):
            _write(self.technician / name / "Bookmarks", b"technician's own file")
        self.log = tmp_path / "calls.log"
        self.log.write_text("", encoding="utf-8")

    def backups(self) -> list[Path]:
        base = self.drive / "PortableFix_Backups"
        return sorted(base.iterdir()) if base.exists() else []

    def calls(self, prefix: str) -> list[str]:
        return [c for c in self.log.read_text(encoding="utf-8-sig").splitlines() if c.startswith(prefix)]

    def run(self, command: str, *, system_drive="C:", partitions=None, free_space=500 * 1024**3,
            usf=None, robocopy_exit=None, root="E:\\", computer="PC1", extra_stubs=(), extra_names=(),
            env=None, user_env=None, prelude=True):
        """partitions: drive letter -> disk number (a missing letter makes
        Get-Partition throw, as for a network drive). usf: registry value ->
        raw path (None = key absent). user_env: the client's Environment
        key. robocopy_exit: target folder name -> exit code (default 1,
        "files copied", which must count as success). prelude: the client's
        hive and profile, as TargetUser.prelude() hands them over."""
        lg = _ps_quote(self.log)
        partitions = {"C": 0, "E": 1} if partitions is None else partitions
        part_map = "@{ " + "; ".join(f"{_ps_quote(k)} = {v}" for k, v in partitions.items()) + " }"
        def key_map(values):
            return "@{ " + "; ".join(f"{_ps_quote(k)} = {_ps_quote(v)}" for k, v in (values or {}).items()) + " }"
        rc_map = "@{ " + "; ".join(f"{_ps_quote(k)} = {v}" for k, v in (robocopy_exit or {}).items()) + " }"
        free = "$null" if free_space is None else f"[pscustomobject]@{{ DeviceID = 'E:'; FreeSpace = [uint64]{free_space} }}"
        stubs = [
            "function icacls { Add-Content -LiteralPath " + lg + " -Value ('icacls ' + (@($args) -join '|')) }",
            # Registry keys of the client's hive: raw (unexpanded) values, as
            # GetValue(..., 'DoNotExpandEnvironmentNames') returns them. Any
            # other key (HKCU: above all) does not exist. Files: the real one.
            "function Get-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, [switch] $Force) "
            "$p = if ($LiteralPath) { [string]$LiteralPath } else { [string]$Path }; "
            f"if (-not ($p -like 'Registry::*' -or $p -like 'HK*:*')) {{ Add-Content -LiteralPath {lg} -Encoding UTF8 -Value ('item ' + $p); "
            "return (Microsoft.PowerShell.Management\\Get-Item -LiteralPath $p -Force:$Force) }; "
            f"Add-Content -LiteralPath {lg} -Value ('regkey ' + $p); "
            f"$keys = @{{ {_ps_quote(USF_KEY)} = {key_map(usf) if usf is not None else '$null'}; "
            f"{_ps_quote(CLIENT_HIVE + chr(92) + 'Environment')} = {key_map(user_env)} }}; "
            "$v = $keys[$p]; if ($null -eq $v) { return }; "
            "$o = [pscustomobject]@{ V = $v }; "
            "$o | Add-Member ScriptMethod GetValue { param($n, $d, $opt) if ($this.V.ContainsKey($n)) { $this.V[$n] } else { $d } }; $o }",
            "function Get-Partition { [CmdletBinding()] param([char] $DriveLetter) "
            f"$m = {part_map}; $k = [string]$DriveLetter; "
            "if ($m.ContainsKey($k)) { [pscustomobject]@{ DiskNumber = $m[$k] } } else { throw 'Nenájdené' } }",
            "function Get-CimInstance { [CmdletBinding()] param([string] $ClassName, [string] $Filter) "
            f"Add-Content -LiteralPath {lg} -Value ('cim ' + $ClassName + ' ' + $Filter); {free} }}",
            "function robocopy { $a = @($args); "
            f"Add-Content -LiteralPath {lg} -Value ('robocopy ' + ($a -join '|')); "
            "New-Item -ItemType Directory -Force -Path $a[1] | Out-Null; "
            "if ($a[2] -notlike '/*') { Copy-Item -LiteralPath (Join-Path $a[0] $a[2]) -Destination $a[1] } "
            "else { Get-ChildItem -LiteralPath $a[0] -Force | Copy-Item -Destination $a[1] -Recurse -Force }; "
            # A file robocopy leaves out without raising its exit code (as /XJ
            # does with a reparse-point folder).
            "Get-ChildItem -LiteralPath $a[1] -Recurse -File -Force -Filter '*robocopy-skips*' | Remove-Item -Force; "
            "'  Nový súbor    dokument.txt'; '100%'; "
            f"$m = {rc_map}; $n = Split-Path -Leaf $a[1]; "
            "if ($m.ContainsKey($n)) { $global:LASTEXITCODE = $m[$n] } else { $global:LASTEXITCODE = 1 } }",
            # Real hashing, except for files named *locked* (held open elsewhere).
            # Hashed with .NET rather than by delegating to the real command:
            # in Windows PowerShell 5.1 Get-FileHash lives in the Utility
            # module's nested script module, so the module-qualified name
            # Microsoft.PowerShell.Utility\\Get-FileHash does not resolve.
            "function Get-FileHash { [CmdletBinding()] param([string] $LiteralPath, [string] $Algorithm) "
            "if ((Split-Path -Leaf $LiteralPath) -like '*locked*') { throw 'Proces nemá prístup k súboru.' }; "
            # .NET resolves paths without PowerShell drives (E: is a PSDrive here).
            "$pfStubSt = [IO.File]::OpenRead((Resolve-Path -LiteralPath $LiteralPath -EA Stop).ProviderPath); "
            "try { $pfStubH = [Security.Cryptography.SHA256]::Create().ComputeHash([IO.Stream]$pfStubSt) } "
            "finally { $pfStubSt.Dispose() }; "
            "[pscustomobject]@{ Algorithm = 'SHA256'; Hash = ([BitConverter]::ToString($pfStubH) -replace '-', ''); "
            "Path = $LiteralPath } }",
        ]
        names = ["Get-Item", "Get-Partition", "Get-CimInstance", "robocopy", "Get-FileHash", "icacls",
                 *extra_names]
        # In Windows PowerShell 5.1 Get-FileHash is a function exported by the
        # autoloading Utility module: the first Utility cmdlet the script calls
        # would import it and overwrite a stub defined earlier. Loading the
        # module first makes the stub the later definition. The guard also
        # demands an empty Source, so a module-exported function (the real
        # 5.1 Get-FileHash, the CDXML Get-Partition) never passes as a stub.
        preload = ["Import-Module Microsoft.PowerShell.Utility"]
        guard = (
            "foreach ($n in " + ", ".join(_ps_quote(n) for n in names) + ") { "
            "$c = Get-Command $n -EA SilentlyContinue | Select-Object -First 1; "
            "if (-not $c -or $c.CommandType -ne 'Function' -or $c.Source -or $c.Module) "
            f"{{ exit {STUB_GUARD_EXIT} }} }}"
        )
        # Redirected inside the script, not in the child environment: Windows
        # PowerShell cannot even start with a fake SystemRoot, so no test
        # hands it a doctored environment.
        env_vars = {
            "SystemDrive": system_drive, "USERPROFILE": self.technician,
            "LOCALAPPDATA": self.technician / "AppData" / "Local", "APPDATA": self.technician / "AppData" / "Roaming",
            "COMPUTERNAME": computer, "USERNAME": "technik",
            "ProgramData": self.tmp / "ProgramData", "PORTABLEFIX_ROOT": root, **(env or {}),
        }
        env_lines = [f"$env:{k} = {_ps_quote(v)}" for k, v in env_vars.items()]
        if prelude:
            env_lines.append(_client(self.profile).prelude().rstrip("; "))
        setup = [
            f"New-PSDrive -Name E -PSProvider FileSystem -Root {_ps_quote(self.drive)} -Scope Global | Out-Null",
            "Set-Location $env:SystemRoot",
        ]
        script = "; ".join(
            ["[Console]::OutputEncoding=[Text.Encoding]::UTF8"] + env_lines + preload + stubs + list(extra_stubs) + [guard] + setup + [helpers_for(command) + command]
        )
        result = subprocess.run(
            [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert result.returncode != STUB_GUARD_EXIT, "a system tool was not stubbed - refusing to run the real one"
        return result


def _populate(box: Box) -> dict[str, bytes]:
    """A typical profile; returns the expected manifest (relative path -> bytes)."""
    docs = box.profile / "OneDrive" / "Dokumenty"
    chrome = box.local / "Google" / "Chrome" / "User Data"
    firefox = box.roaming / "Mozilla" / "Firefox" / "Profiles" / "ab12.default-release"
    expected = {
        "Desktop/poznámky.txt": (box.profile / "Desktop" / "poznámky.txt", b"desktop note"),
        "Documents/faktúry/2026.pdf": (docs / "faktúry" / "2026.pdf", b"%PDF-1.7 invoice" * 50),
        "Pictures/dovolenka.jpg": (box.profile / "Pictures" / "dovolenka.jpg", b"\xff\xd8\xff" + b"x" * 300),
        "Downloads/setup.exe": (box.profile / "Downloads" / "setup.exe", b"MZ" + b"\0" * 64),
        "Favorites/Banka.url": (box.profile / "Favorites" / "Banka.url", b"[InternetShortcut]\r\nURL=https://example.org\r\n"),
        "Bookmarks/Chrome/Default/Bookmarks": (chrome / "Default" / "Bookmarks", b'{"roots": {}}'),
        "Bookmarks/Edge/Profile 1/Bookmarks": (
            box.local / "Microsoft" / "Edge" / "User Data" / "Profile 1" / "Bookmarks", b'{"edge": 1}'),
        "Bookmarks/Firefox/ab12.default-release/bookmarks-2026-09-24.jsonlz4": (
            firefox / "bookmarkbackups" / "bookmarks-2026-09-24.jsonlz4", b"mozLz40\0data"),
    }
    for path, data in expected.values():
        _write(path, data)
    # Only the Bookmarks file of a browser profile is copied, never its history.
    _write(chrome / "Default" / "History", b"not copied")
    _write(firefox / "places.sqlite", b"locked while Firefox runs")
    # Pre-redirect Documents: the registry value (OneDrive) wins over it.
    _write(box.profile / "Documents" / "stale.txt", b"old")
    return {rel: data for rel, (_, data) in expected.items()}


def _usf(box: Box) -> dict:
    return {"Personal": str(box.profile / "OneDrive" / "Dokumenty")}


def _manifest(backup: Path) -> dict[str, tuple[str, str]]:
    with (backup / "manifest-sha256.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return {r["Path"].replace("\\", "/"): (r["Size"], r["SHA256"]) for r in rows}


def _status(backup: Path) -> list[str]:
    return (backup / "backup-status.txt").read_text(encoding="utf-8-sig").splitlines()


def _backup(box: Box) -> Path:
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    assert result.returncode == 0, result.stdout + result.stderr
    return box.backups()[-1]


def test_g14_backup_copies_every_source_and_writes_a_matching_manifest(tmp_path):
    box = Box(tmp_path)
    expected = _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    assert result.returncode == 0, result.stdout + result.stderr
    [backup] = box.backups()
    assert backup.name.startswith("PC1_")
    assert "Backup complete: " in result.stdout
    assert _manifest(backup) == {rel: (str(len(data)), _sha(data)) for rel, data in expected.items()}
    for rel, data in expected.items():
        assert (backup / "Files" / rel).read_bytes() == data
    assert not (backup / "Files" / "Documents" / "stale.txt").exists()
    # The source is never touched.
    assert (box.profile / "OneDrive" / "Dokumenty" / "faktúry" / "2026.pdf").read_bytes() == expected[
        "Documents/faktúry/2026.pdf"]
    assert (box.profile / "Desktop" / "poznámky.txt").read_bytes() == b"desktop note"
    # The SHA-256 of the manifest itself lands in the report output.
    manifest_hash = _sha((backup / "manifest-sha256.csv").read_bytes())
    assert f"manifest SHA-256 {manifest_hash}" in result.stdout
    assert _status(backup) == ["RESULT=COMPLETE"]
    assert f"Estimated {len(expected)} file(s), manifest {len(expected)} file(s)" in result.stdout
    assert "WARN:" not in result.stdout


def test_g14_backup_warns_when_robocopy_silently_copied_fewer_files_than_estimated(tmp_path):
    box = Box(tmp_path)
    expected = _populate(box)
    _write(box.profile / "Desktop" / "robocopy-skips.txt", b"left out")
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    # robocopy reported success, so the run stays COMPLETE, but the gap is
    # visible in the report instead of hiding behind a green status.
    assert result.returncode == 0, result.stdout + result.stderr
    total = len(expected) + 1
    assert f"Estimated {total} file(s), manifest {len(expected)} file(s)" in result.stdout
    assert "WARN: 1 file(s) fewer in the backup than estimated" in result.stdout


def test_g14_backup_robocopy_never_follows_junctions_and_copies_only_the_bookmarks_file(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [c[len("robocopy "):].split("|") for c in box.calls("robocopy ")]
    assert len(calls) == 8
    for args in calls:
        for flag in ("/COPY:DAT", "/R:1", "/W:1", "/XJ", "/XA:O"):
            assert flag in args, args
        # Nothing robocopy offers for moving or pruning may ever appear.
        assert not {"/MOV", "/MOVE", "/MIR", "/PURGE"} & {a.upper() for a in args}, args
    folders = [a for a in calls if "/E" in a]
    singles = [a for a in calls if a[2] == "Bookmarks"]
    assert len(folders) == 6  # 5 known folders + Firefox bookmarkbackups
    assert len(singles) == 2  # Chrome + Edge Bookmarks files, not /E of the whole browser profile
    assert all("/E" not in a for a in singles)


def test_g14_backup_without_the_shell_folders_key_falls_back_to_the_profile(tmp_path):
    box = Box(tmp_path)
    _write(box.profile / "Documents" / "a.txt", b"a")
    result = box.run(_action(BACKUP_ID).command, usf=None)
    assert result.returncode == 0, result.stdout + result.stderr
    [backup] = box.backups()
    assert set(_manifest(backup)) == {"Documents/a.txt"}


@pytest.mark.parametrize("code", [0, 1, 3, 7])
def test_g14_backup_robocopy_exit_codes_below_8_are_success(tmp_path, code):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box), robocopy_exit={"Documents": code, "Desktop": code})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Backup complete" in result.stdout


@pytest.mark.parametrize("code", [8, 16])
def test_g14_backup_robocopy_exit_8_or_more_fails_but_still_writes_the_manifest(tmp_path, code):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box), robocopy_exit={"Documents": code})
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Copy failed: Documents (robocopy exit {code})" in result.stdout
    assert "Backup INCOMPLETE" in result.stdout
    [backup] = box.backups()
    assert "Desktop/poznámky.txt" in _manifest(backup)
    assert _status(backup) == ["RESULT=INCOMPLETE", f"COPY_FAILED=Documents (robocopy exit {code})"]
    # Every file that did get copied still matches, yet verify must not call
    # an incomplete backup OK.
    verify = box.run(_action(VERIFY_ID).command)
    assert verify.returncode == 1, verify.stdout + verify.stderr
    assert "VERDICT: FAIL - all " in verify.stdout
    assert "the backup run itself did not complete" in verify.stdout


def test_g14_backup_hash_failure_fails_and_leaves_an_empty_hash_in_the_manifest(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    _write(box.profile / "Desktop" / "locked.pst", b"outlook")
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Hash failed: Desktop" in result.stdout
    assert "Backup INCOMPLETE" in result.stdout
    [backup] = box.backups()
    assert _manifest(backup)["Desktop/locked.pst"] == ("7", "")
    assert _status(backup)[0] == "RESULT=INCOMPLETE"
    assert _status(backup)[1].startswith("HASH_FAILED=Desktop")


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"system_drive": "E:"}, "is the system drive"),
        ({"system_drive": "e:\\"}, "is the system drive"),
        ({"partitions": {"C": 0, "E": 0}}, "another partition of physical disk 0"),
        ({"free_space": 1024}, "Not enough free space on E:"),
        ({"free_space": None}, "Cannot read the free space of E:"),
        ({"root": "Env:\\"}, "not running from a drive letter"),
    ],
)
def test_g14_backup_refuses_without_copying_anything(tmp_path, kwargs, reason):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box), **kwargs)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "REFUSED: " in result.stdout and reason in result.stdout, result.stdout
    assert box.calls("robocopy ") == []
    assert box.backups() == []
    # DRY-RUN shows the same refusal without failing the batch.
    preview = box.run(_action(BACKUP_ID).preview_command, usf=_usf(box), **kwargs)
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "Would refuse: " in preview.stdout and reason in preview.stdout, preview.stdout


def test_g14_backup_network_drive_without_a_partition_is_allowed(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box), partitions={"C": 0})
    assert result.returncode == 0, result.stdout + result.stderr


def test_g14_backup_never_takes_the_portablefix_drive_as_a_source(tmp_path):
    # A source outside the profile (here the stick itself, which would put
    # the destination inside the source) is skipped before anything else.
    box = Box(tmp_path)
    _populate(box)
    result = box.run(_action(BACKUP_ID).command, usf={"Personal": "E:\\"})
    assert result.returncode == 0, result.stdout + result.stderr
    # E: is only a PowerShell drive here: off a real local drive it is not even looked at.
    assert re.search(r"Skipped Documents = E:\\: (outside the user's profile folder|not on a local drive)", result.stdout)
    assert not any(c.startswith("robocopy E:") for c in box.calls("robocopy "))


def test_g14_backup_with_nothing_to_back_up_refuses(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action(BACKUP_ID).command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "REFUSED: None of Desktop" in result.stdout


def test_g14_preview_estimates_without_copying_and_skips_linked_folders(tmp_path):
    box = Box(tmp_path)
    expected = _populate(box)
    # A link inside Documents (like the legacy "My Music" junction) is not
    # walked - robocopy /XJ does not copy it either.
    elsewhere = box.tmp / "elsewhere"
    for i in range(5):
        _write(elsewhere / f"big{i}.bin", b"z" * 1000)
    (box.profile / "OneDrive" / "Dokumenty" / "link").symlink_to(elsewhere, target_is_directory=True)
    result = box.run(_action(BACKUP_ID).preview_command, usf=_usf(box))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Estimate: {len(expected)} file(s)" in result.stdout
    assert f"Would copy {len(expected)} file(s) to " in result.stdout
    assert "Destination: E:" in result.stdout and "PC1_" in result.stdout
    assert box.calls("robocopy ") == []
    assert box.backups() == []
    assert box.calls("cim Win32_LogicalDisk DeviceID='E:'")


def test_g14_verify_untouched_backup_is_ok(tmp_path):
    box = Box(tmp_path)
    expected = _populate(box)
    backup = _backup(box)
    copies = len(box.calls("robocopy "))
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Backup: " in result.stdout and backup.name in result.stdout
    assert f"Manifest SHA-256: {_sha((backup / 'manifest-sha256.csv').read_bytes())}" in result.stdout
    assert f"VERDICT: OK - all {len(expected)} file(s) match the manifest" in result.stdout
    assert len(box.calls("robocopy ")) == copies  # verify copies nothing


def test_g14_verify_reports_missing_changed_and_unreadable_files(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    backup = _backup(box)
    files = backup / "Files"
    (files / "Pictures" / "dovolenka.jpg").unlink()
    # Same size, different content: only the hash catches it.
    note = files / "Desktop" / "poznámky.txt"
    note.write_bytes(note.read_bytes()[::-1])
    (files / "Downloads" / "setup.exe").write_bytes(b"MZ")
    _write(files / "Favorites" / "locked.url", b"x")
    _write(files / "Favorites" / "hand" / "edited.url", b"y")
    # Rows written by hand or on another OS use either separator; both
    # must match the file on disk, or it counts as "not in manifest".
    with (backup / "manifest-sha256.csv").open("a", encoding="utf-8", newline="") as fh:
        fh.write('"Favorites/locked.url","1","' + _sha(b"x") + '"\r\n')
        fh.write('"Favorites\\hand/edited.url","1","' + _sha(b"y") + '"\r\n')
    _write(files / "Desktop" / "extra.txt", b"new")
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 1, result.stdout + result.stderr
    out = result.stdout
    assert "Missing: Pictures" in out
    assert "Changed: Desktop" in out
    assert "Changed: Downloads" in out
    assert "Unreadable: Favorites" in out
    assert "Not in manifest (ignored): 1 file(s)" in out
    assert "VERDICT: FAIL - 1 missing, 2 changed, 1 unreadable of 10 file(s)" in out


def test_g14_verify_a_row_whose_hash_failed_at_backup_time_is_unreadable(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    _write(box.profile / "Desktop" / "locked.pst", b"outlook")
    box.run(_action(BACKUP_ID).command, usf=_usf(box))
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Unreadable: Desktop" in result.stdout
    assert "VERDICT: FAIL - 0 missing, 0 changed, 1 unreadable" in result.stdout


def test_g14_verify_without_a_backup_says_so_and_fails(tmp_path):
    # Nothing was verified: a zero exit would show green in the report.
    box = Box(tmp_path)
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "VERDICT: NO BACKUP - no PC1_* backup in E:" in result.stdout


def test_g14_verify_off_a_drive_letter_says_no_backup(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action(VERIFY_ID).command, root="Env:\\")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "VERDICT: NO BACKUP - PortableFix is not running from a drive letter" in result.stdout


def test_no_catalog_script_takes_anything_from_the_working_folder():
    # pfx engine starts PowerShell in System32, the command line wherever the caller is.
    for path in CATALOG_PATH.parents[1].rglob("*"):
        if path.suffix in (".yaml", ".ps1"):
            text = path.read_text(encoding="utf-8-sig").lower()
            assert "get-location" not in text and "$pwd" not in text, path


def test_g14_verify_unfinished_backup_without_manifest_fails(tmp_path):
    box = Box(tmp_path)
    (box.drive / "PortableFix_Backups" / "PC1_20260925_101010" / "Files").mkdir(parents=True)
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "VERDICT: FAIL - manifest-sha256.csv is missing" in result.stdout


def test_g14_verify_backup_interrupted_before_its_status_was_written_fails(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    backup = _backup(box)
    (backup / "backup-status.txt").unlink()
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "the backup run itself did not complete" in result.stdout


def test_g14_verify_picks_this_computers_newest_backup(tmp_path):
    box = Box(tmp_path)
    base = box.drive / "PortableFix_Backups"
    header = '"Path","Size","SHA256"\r\n'
    for name, rows in (
        ("PC1_20260101_080000", '"a.txt","1","BAD"\r\n'),
        ("PC1_20260925_090000", ""),
        ("PC2_20991231_000000", '"a.txt","1","BAD"\r\n'),
    ):
        _write(base / name / "manifest-sha256.csv", (header + rows).encode())
        _write(base / name / "backup-status.txt", b"RESULT=COMPLETE\r\n")
        (base / name / "Files").mkdir()
    result = box.run(_action(VERIFY_ID).command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PC1_20260925_090000" in result.stdout
    assert "VERDICT: OK - all 0 file(s)" in result.stdout


def test_g14_list_existing_shows_backups_on_the_portablefix_drive(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    backup = _backup(box)
    (box.drive / "PortableFix_Backups" / "PC1_20200101_000000").mkdir()
    result = box.run(_action("backup_list_existing").command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Backups on the PortableFix drive (E:" in result.stdout
    rows = {line.split()[0]: line.split()[-1] for line in result.stdout.splitlines() if line.startswith("PC1_")}
    assert rows == {backup.name: "True", "PC1_20200101_000000": "False"}


def test_g14_actions_tiers_and_flags():
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    backup, verify = by_id[BACKUP_ID], by_id[VERIFY_ID]
    assert backup.risk == RiskLevel.MODERATE and verify.risk == RiskLevel.SAFE
    assert backup.preview_command is not None
    # Nothing to undo: the backup only adds files on another drive, and an
    # undo that deleted the client's backup is the last thing anyone wants.
    assert backup.undo_command is None and verify.undo_command is None
    assert backup.changes_system is False
    # Whole profiles over USB take longer than the 2 h default cap.
    assert backup.hard_cap_sec > 7200 and verify.hard_cap_sec > 7200
    # Hashing one multi-GB file prints nothing for minutes.
    assert backup.inactivity_timeout_sec >= 1800 and verify.inactivity_timeout_sec >= 1800


# Windows PowerShell 5.1 is the target: every script must parse, and none may
# use PS7-only syntax that pwsh accepts but 5.1 rejects at run time.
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


def test_m18_catalog_scripts_parse_without_powershell_7_only_syntax(tmp_path):
    scripts = {
        f"{a.id}.{field}": getattr(a, field)
        for a in load_module(CATALOG_PATH).actions
        for field in ("command", "undo_command", "preview_command")
        if getattr(a, field)
    }
    scripts_file = tmp_path / "scripts.json"
    scripts_file.write_text(json.dumps(scripts), encoding="utf-8")
    env = dict(os.environ, PFSCRIPTS_FILE=str(scripts_file))
    result = subprocess.run(
        [_powershell_or_skip(), "-NoProfile", "-NonInteractive", "-Command", PARSE_CHECKER],
        env=env, capture_output=True, text=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "PARSE_DONE" in result.stdout, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("ERR")] == []


# --- F5: the quick backup follows redirected known folders ------------------


def _quick_setup(box: Box) -> None:
    """Desktop and Favorites in the profile, Documents redirected into OneDrive
    through a %USERPROFILE% value (as Windows stores it), Pictures missing."""
    _write(box.profile / "Desktop" / "poznámky.txt", b"desktop")
    _write(box.profile / "Favorites" / "Banka.url", b"[InternetShortcut]")
    _write(box.profile / "OneDrive" / "Documents" / "faktúry" / "2026.pdf", b"%PDF")
    _write(box.profile / "OneDrive" / "Documents" / "zmluva.docx", b"docx")
    # The pre-redirect folder, which the registry value must win over.
    _write(box.profile / "Documents" / "stale.txt", b"old")


QUICK_USF = {"Personal": "%USERPROFILE%\\OneDrive\\Documents"}


def _set_offline(path: Path) -> None:
    import ctypes

    # FILE_ATTRIBUTE_OFFLINE | ARCHIVE: how an online-only OneDrive file looks.
    if not getattr(ctypes, "windll", None) or not ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x1000 | 0x20):
        pytest.skip("cannot set the Offline attribute here")


def test_f5_quick_backup_follows_a_redirected_folder_and_reports_every_folder(tmp_path):
    box = Box(tmp_path)
    _quick_setup(box)
    result = box.run(_action("backup_user_folders").command, usf=QUICK_USF)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    onedrive_docs = str(box.profile / "OneDrive" / "Documents")
    # One line per folder: the resolved path and the counts - the missing one too.
    assert f"Documents = {onedrive_docs} : 2 file(s) found, 2 copied" in out
    assert f"Desktop = {box.profile / 'Desktop'} : 1 file(s) found, 1 copied" in out
    assert f"Pictures = {box.profile / 'Pictures'} : MISSING, skipped (0 files)" in out
    assert "Favorites = " in out and "WARN" not in out
    root = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup"
    [backup] = [p for p in root.iterdir() if p.is_dir()]
    assert (root / (backup.name + ".owner")).read_text(encoding="ascii").strip() == CLIENT_SID
    assert (backup / "Documents" / "faktúry" / "2026.pdf").read_bytes() == b"%PDF"
    assert not (backup / "Documents" / "stale.txt").exists()
    assert f"Backup complete: {backup}" in out


def test_f5_quick_backup_counts_online_only_files_and_does_not_copy_them(tmp_path):
    box = Box(tmp_path)
    _quick_setup(box)
    cloud = _write(box.profile / "OneDrive" / "Documents" / "video-robocopy-skips.mp4", b"x" * 10)
    _set_offline(cloud)
    result = box.run(_action("backup_user_folders").command, usf=QUICK_USF)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ": 3 file(s) found, 2 copied, 1 online-only not copied" in result.stdout
    # robocopy is told to leave online-only files (they would be downloaded) and junctions alone.
    [call] = [c for c in box.calls("robocopy") if "OneDrive" in c]
    assert "/XA:O" in call and "/XJ" in call


def test_m18_quick_backup_with_a_folder_redirected_off_the_profile_is_incomplete(tmp_path):
    # Documents on a data partition is skipped by the containment check, which
    # stays; the run must not end in "Backup complete".
    box = Box(tmp_path)
    _quick_setup(box)
    elsewhere = tmp_path / "D" / "Documents"
    _write(elsewhere / "a.txt", b"a")
    result = box.run(_action("backup_user_folders").command, usf={"Personal": str(elsewhere)})
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Documents = {elsewhere} : SKIPPED, outside the user's profile folder" in result.stdout
    assert "Backup INCOMPLETE - not backed up: Documents" in result.stdout
    assert not any(str(elsewhere) in c for c in box.calls("robocopy "))


def test_m18_quick_backup_declares_long_timeouts():
    action = _action("backup_user_folders")
    assert action.inactivity_timeout_sec >= 1800 and action.hard_cap_sec > 7200


def test_f5_quick_backup_with_nothing_to_copy_fails_instead_of_looking_done(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action("backup_user_folders").command, usf=None)
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.count("MISSING, skipped (0 files)") == 4
    assert "Backup is EMPTY" in result.stdout and "Backup complete" not in result.stdout
    assert box.calls("robocopy") == []


def test_f5_quick_backup_robocopy_failure_is_still_an_error(tmp_path):
    box = Box(tmp_path)
    _quick_setup(box)
    result = box.run(_action("backup_user_folders").command, usf=QUICK_USF, robocopy_exit={"Documents": 8})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Backup completed with errors: " in result.stdout


def test_f5_quick_backup_preview_resolves_redirected_folders_too(tmp_path):
    box = Box(tmp_path)
    _quick_setup(box)
    result = box.run(_action("backup_user_folders").preview_command, usf=QUICK_USF)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Documents = {box.profile / 'OneDrive' / 'Documents'} : 2 file(s)" in result.stdout
    assert "Pictures = " in result.stdout and "MISSING, would be skipped" in result.stdout
    assert "Would back up 4 file(s)" in result.stdout
    # A preview copies nothing.
    assert box.calls("robocopy") == []


# --- C1: backups follow the signed-in user, not the elevated account --------


@pytest.mark.parametrize("aid", ["backup_user_folders", BACKUP_ID])
def test_c1_backups_copy_the_clients_profile_never_the_technicians(tmp_path, aid):
    box = Box(tmp_path)
    _populate(box)
    _quick_setup(box)
    result = box.run(_action(aid).command, usf=QUICK_USF)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Profile: {box.profile}" in result.stdout
    sources = [c.split("|")[0] for c in box.calls("robocopy ")]
    assert sources and all(s[len("robocopy "):].startswith(str(box.profile)) for s in sources), sources
    assert not any(str(box.technician) in c for c in box.calls("robocopy ")), box.calls("robocopy ")
    # The User Shell Folders of the client's hive, never HKCU.
    assert box.calls("regkey ") and all(c.startswith("regkey " + CLIENT_HIVE) for c in box.calls("regkey "))


@pytest.mark.parametrize("aid", ["backup_user_folders", BACKUP_ID])
@pytest.mark.parametrize("field", ["command", "preview_command"])
def test_c1_backups_refuse_when_the_clients_profile_is_unknown(tmp_path, aid, field):
    box = Box(tmp_path)
    _populate(box)
    result = box.run(getattr(_action(aid), field), usf=QUICK_USF, prelude=False)
    if field == "command":
        assert result.returncode == 1, result.stdout + result.stderr
        assert "REFUSED: the signed-in user's profile folder could not be determined" in result.stdout
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Would refuse: the signed-in user's profile folder could not be determined" in result.stdout
    assert box.calls("robocopy") == [] and box.backups() == []
    assert not (tmp_path / "ProgramData" / "PortableFix").exists()


@pytest.mark.parametrize("field", ["restore", "undo"])
def test_c1_restore_goes_to_the_clients_desktop(tmp_path, field):
    box = Box(tmp_path)
    backup = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup" / "20260101_120000"
    _write(backup / "Documents" / "a.txt", b"a")
    _owned(backup)
    (box.profile / "Plocha").mkdir()
    script = (_action("backup_restore_latest").command if field == "restore"
              else _action("backup_user_folders").undo_command)
    result = box.run(script, usf={"Desktop": "%USERPROFILE%\\Plocha"})
    assert result.returncode == 0, result.stdout + result.stderr
    [call] = box.calls("robocopy ")
    assert call.split("|")[1] == str(box.profile / "Plocha" / "RESTORED_20260101_120000"), call
    refused = box.run(script, prelude=False)
    assert refused.returncode == 1 and "nothing was restored" in refused.stdout
    assert len(box.calls("robocopy ")) == 1
    # An earlier restore is never written into.
    again = box.run(script, usf={"Desktop": "%USERPROFILE%\\Plocha"})
    assert again.returncode == 1 and "already exists - nothing was restored" in again.stdout
    assert len(box.calls("robocopy ")) == 1
    assert "/XJ" in box.calls("robocopy ")[0].split("|")


def _owned(backup: Path, sid: str = CLIENT_SID) -> None:
    backup.with_name(backup.name + ".owner").write_text(sid + "\n", encoding="ascii")


def _junction(link: Path, target: Path) -> None:
    import _winapi

    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
@pytest.mark.parametrize("where", ["outside", "junction"])
def test_c1_restore_refuses_a_desktop_the_client_pointed_elsewhere(tmp_path, where):
    # The client controls their User Shell Folders; the restore writes with
    # the admin token, so the destination must stay inside their profile.
    box = Box(tmp_path)
    backup = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup" / "20260101_120000"
    _write(backup / "a.txt", b"a")
    _owned(backup)
    victim = tmp_path / "Windows" / "System32"
    if where == "outside":
        desktop = str(victim)
        victim.mkdir(parents=True)
    else:
        _junction(box.profile / "Plocha", victim)
        desktop = "%USERPROFILE%\\Plocha"
    for script in (_action("backup_restore_latest").command, _action("backup_user_folders").undo_command):
        result = box.run(script, usf={"Desktop": desktop})
        assert result.returncode == 1, result.stdout + result.stderr
        assert "REFUSED: the Desktop folder" in result.stdout and "nothing was restored" in result.stdout
    assert box.calls("robocopy") == [] and list(victim.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
@pytest.mark.parametrize("aid", ["backup_user_folders", BACKUP_ID])
def test_c1_backups_skip_folders_outside_the_profile_or_behind_a_junction(tmp_path, aid):
    box = Box(tmp_path)
    _quick_setup(box)
    secret = _write(tmp_path / "other_user" / "secret.txt", b"not the client's")
    _junction(box.profile / "Obrazky", secret.parent)
    usf = {**QUICK_USF, "Desktop": str(secret.parent), "My Pictures": "%USERPROFILE%\\Obrazky"}
    # A OneDrive root in the client's (writable) Environment key widens nothing.
    result = box.run(_action(aid).command, usf=usf, user_env={"OneDrive": str(secret.parent)})
    out = result.stdout
    if aid == "backup_user_folders":
        # M18: a skipped folder is not a complete backup.
        assert result.returncode == 1, out + result.stderr
        assert "Backup INCOMPLETE - not backed up: Desktop, Pictures" in out and "Backup complete" not in out
    else:
        assert result.returncode == 0, out + result.stderr
    assert "outside the user's profile folder" in out
    assert "behind a junction or link" in out
    assert not any(str(secret.parent) in c or "Obrazky" in c for c in box.calls("robocopy ")), box.calls("robocopy ")
    preview = box.run(_action(aid).preview_command, usf=usf)
    assert preview.returncode == 0 and "outside the user's profile folder" in preview.stdout


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
def test_c1_external_backup_skips_browser_bookmarks_behind_a_junction(tmp_path):
    box = Box(tmp_path)
    expected = _populate(box)
    other = tmp_path / "other_user_chrome"
    _write(other / "Bookmarks", b"someone else's")
    _junction(box.local / "Google" / "Chrome" / "User Data" / "Profile 9", other)
    result = box.run(_action(BACKUP_ID).command, usf=_usf(box))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipped Chrome bookmarks = " in result.stdout and "behind a junction or link" in result.stdout
    assert not any("Profile 9" in c for c in box.calls("robocopy "))
    assert set(_manifest(box.backups()[-1])) == set(expected)


# --- N4: reinstall preparation ------------------------------------------------

SECRET_WIFI = "S3cretWifiPassphrase!"
SECRET_KEY = "VK7JG-NPHTM-C97JM-9MPGT-3V66T"
SECRET_RECOVERY = "123456-234567-345678-456789-567890-678901-789012-890123"


def _netsh_stub(exit_code=0, profiles=("Home", "Office")):
    # Writes into the current folder like `netsh wlan export profile` does and
    # prints a line naming each file (with the SSID), like the real tool.
    writes = "; ".join(
        f"$f = Join-Path (Get-Location).ProviderPath 'Wi-Fi-{p}.xml'; "
        f"Set-Content -LiteralPath $f -Value '<keyMaterial>{SECRET_WIFI}</keyMaterial>'; "
        f"Write-Output ('Interface profile \"{p}\" is saved in file \"' + $f + '\" successfully.')"
        for p in profiles
    )
    return (
        "function netsh { $a = @($args) -join ' '; "
        "if ($a -ne 'wlan export profile key=clear') { throw ('unexpected netsh call: ' + $a) }; "
        f"{writes}; $global:LASTEXITCODE = {exit_code} }}"
    )


def _prep_dirs(box: Box) -> list[Path]:
    base = box.drive / "PortableFix_ReinstallPrep" / "PC1"
    return sorted(base.iterdir()) if base.exists() else []


def test_n4_wifi_export_goes_to_the_stick_and_only_paths_reach_the_output(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action("backup_wifi_profiles").command, extra_stubs=[_netsh_stub()], extra_names=["netsh"])
    assert result.returncode == 0, result.stdout + result.stderr
    [folder] = _prep_dirs(box)
    assert folder.name.endswith("_WiFi")
    assert sorted(p.name for p in folder.glob("*.xml")) == ["Wi-Fi-Home.xml", "Wi-Fi-Office.xml"]
    assert SECRET_WIFI in (folder / "Wi-Fi-Home.xml").read_text(encoding="utf-8-sig")
    assert "Wi-Fi profiles exported: 2" in result.stdout
    assert "Folder: " + "\\".join(["E:", "PortableFix_ReinstallPrep", "PC1", folder.name]) in result.stdout
    assert "PLAIN TEXT" in result.stdout
    # Neither the passphrase nor the SSIDs (they are in the netsh lines) reach the output.
    assert SECRET_WIFI not in result.stdout and "Home" not in result.stdout and "Office" not in result.stdout
    # Nothing is written to the client's disk.
    assert not (tmp_path / "ProgramData").exists()


def test_n4_wifi_export_refuses_the_system_drive_and_a_missing_drive_letter(tmp_path):
    box = Box(tmp_path)
    on_system = box.run(_action("backup_wifi_profiles").command, system_drive="E:",
                        extra_stubs=[_netsh_stub()], extra_names=["netsh"])
    assert on_system.returncode == 1 and "REFUSED" in on_system.stdout and "system drive" in on_system.stdout
    assert _prep_dirs(box) == []
    assert SECRET_WIFI not in on_system.stdout


def test_n4_wifi_export_without_profiles_or_service_is_reported(tmp_path):
    box = Box(tmp_path)
    none_saved = box.run(_action("backup_wifi_profiles").command,
                         extra_stubs=[_netsh_stub(profiles=())], extra_names=["netsh"])
    assert none_saved.returncode == 0 and "No saved Wi-Fi profiles" in none_saved.stdout
    no_service = box.run(_action("backup_wifi_profiles").command,
                         extra_stubs=[_netsh_stub(exit_code=1, profiles=())], extra_names=["netsh"])
    assert no_service.returncode == 1 and "Nothing exported" in no_service.stdout


def _oem_stub(key):
    value = "$null" if key is None else f"'{key}'"
    return ("function Get-CimInstance { [CmdletBinding()] param([string] $ClassName, [string] $Namespace, [string] $Filter) "
            "if ($ClassName -ne 'SoftwareLicensingService') { throw 'unexpected class' }; "
            f"[pscustomobject]@{{ OA3xOriginalProductKey = {value} }} }}")


def test_n4_oem_key_is_saved_to_the_stick_and_never_printed(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action("backup_oem_product_key").command, extra_stubs=[_oem_stub(SECRET_KEY)])
    assert result.returncode == 0, result.stdout + result.stderr
    [key_file] = _prep_dirs(box)
    assert key_file.name.endswith("_OEM-ProductKey.txt")
    assert key_file.read_text(encoding="ascii").strip() == SECRET_KEY
    assert "saved to: " + "\\".join(["E:", "PortableFix_ReinstallPrep", "PC1", key_file.name]) in result.stdout
    assert SECRET_KEY not in result.stdout and "3V66T" not in result.stdout


def test_n4_oem_key_absent_or_unsaveable(tmp_path):
    box = Box(tmp_path)
    absent = box.run(_action("backup_oem_product_key").command, extra_stubs=[_oem_stub(None)])
    assert absent.returncode == 0 and "No OEM product key in the firmware" in absent.stdout
    assert _prep_dirs(box) == []
    on_system = box.run(_action("backup_oem_product_key").command, system_drive="E:", extra_stubs=[_oem_stub(SECRET_KEY)])
    assert on_system.returncode == 1 and "REFUSED" in on_system.stdout
    assert SECRET_KEY not in on_system.stdout and _prep_dirs(box) == []


def _bitlocker_stub(volumes):
    """volumes: (mount, protection, [recovery key ids]) - each protector also carries a secret."""
    objs = []
    for mount, prot, ids in volumes:
        protectors = ", ".join(
            f"[pscustomobject]@{{ KeyProtectorType = 'RecoveryPassword'; KeyProtectorId = '{{{i}}}'; "
            f"RecoveryPassword = '{SECRET_RECOVERY}' }}" for i in ids
        )
        objs.append(f"[pscustomobject]@{{ MountPoint = '{mount}'; VolumeStatus = 'FullyEncrypted'; "
                    f"ProtectionStatus = '{prot}'; EncryptionPercentage = 100; KeyProtector = @({protectors}) }}")
    return "function Get-BitLockerVolume { [CmdletBinding()] param() @(" + ", ".join(objs) + ") }"


def test_n4_bitlocker_state_shows_the_key_id_but_never_the_recovery_password(tmp_path):
    box = Box(tmp_path)
    stub = _bitlocker_stub([("C:", "On", ["1A2B3C4D-0000-1111-2222-333344445555"]), ("D:", "Off", [])])
    result = box.run(_action("backup_bitlocker_state").command, extra_stubs=[stub], extra_names=["Get-BitLockerVolume"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "C: : VolumeStatus=FullyEncrypted, Protection=On, Encrypted=100%, recovery password protectors=1" in result.stdout
    assert "Recovery key ID: {1A2B3C4D-0000-1111-2222-333344445555}" in result.stdout
    assert "D: : VolumeStatus=FullyEncrypted, Protection=Off" in result.stdout and "WARN" not in result.stdout
    assert "make sure a copy of the recovery key exists" in result.stdout
    assert SECRET_RECOVERY not in result.stdout
    # The key-ID line is the one the report redaction already knows.
    from portablefix.redaction import KEY_ID, redact_text

    assert f"Recovery key ID: {KEY_ID}" in redact_text(result.stdout)


def test_n4_bitlocker_protected_volume_without_a_recovery_key_is_flagged(tmp_path):
    box = Box(tmp_path)
    result = box.run(_action("backup_bitlocker_state").command,
                     extra_stubs=[_bitlocker_stub([("C:", "On", [])])], extra_names=["Get-BitLockerVolume"])
    assert result.returncode == 0 and "WARN: a protected volume has NO recovery password protector" in result.stdout


def test_n4_bitlocker_without_the_module_or_device_encryption_says_so(tmp_path):
    box = Box(tmp_path)
    broken = "function Get-BitLockerVolume { [CmdletBinding()] param() throw 'not available' }"
    # The harness's default Get-CimInstance answers with a free-space object (not a volume), so
    # replace it with one that returns nothing for the encryption namespace.
    no_cim = "function Get-CimInstance { [CmdletBinding()] param([string] $Namespace, [string] $ClassName) }"
    result = box.run(_action("backup_bitlocker_state").command, extra_stubs=[broken, no_cim],
                     extra_names=["Get-BitLockerVolume"])
    assert result.returncode == 0 and "not available on this Windows edition" in result.stdout


def test_n4_onedrive_state_reports_redirection_and_online_only_files(tmp_path):
    box = Box(tmp_path)
    _quick_setup(box)
    _write(box.profile / "Pictures" / "a.jpg", b"jpg")
    cloud = _write(box.profile / "OneDrive" / "Documents" / "video.mp4", b"x")
    _set_offline(cloud)
    # The client's OneDrive root comes from their own Environment key; the
    # technician's process variable must not count.
    result = box.run(_action("backup_onedrive_state").command, usf=QUICK_USF,
                     user_env={"OneDrive": str(box.profile / "OneDrive")}, env={"OneDrive": str(box.technician)})
    assert f"Profile read: {box.profile}" in result.stdout
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert f"Documents = {box.profile / 'OneDrive' / 'Documents'} : inside OneDrive, 3 file(s), 1 online-only" in out
    assert f"Desktop = {box.profile / 'Desktop'} : local only, 1 file(s), 0 online-only" in out
    assert "Pictures = " in out and "Favorites = " not in out
    assert "redirected into OneDrive: 1 of 3" in out
    assert "OneDrive client running: " in out and "OneDrive accounts signed in: " in out
    assert "WARN: 1 online-only file(s)" in out and "cannot be read here" in out


def test_n4_new_actions_print_no_secret_and_only_the_writing_ones_touch_files():
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for aid in ("backup_bitlocker_state", "backup_onedrive_state"):
        assert by_id[aid].risk == RiskLevel.SAFE and by_id[aid].undo_command is None
        assert "Set-Content" not in by_id[aid].command and "New-Item" not in by_id[aid].command
    # The key material is never read for display.
    assert ".RecoveryPassword" not in by_id["backup_bitlocker_state"].command
    for aid in ("backup_wifi_profiles", "backup_oem_product_key"):
        action = by_id[aid]
        assert action.changes_system is False and action.exclude_from_select_all is True
        # Not under ProgramData: the client's disk is wiped, and the plain-text secrets belong on the stick only.
        assert "programdata" not in action.command.lower()
        assert "PLAIN TEXT" in action.command and "PLAIN TEXT" in action.description_en.upper()
    assert "key=clear" in by_id["backup_wifi_profiles"].command
    assert "OA3xOriginalProductKey" in by_id["backup_oem_product_key"].command


def test_n4_backup_before_reinstall_symptom_is_wired_to_the_new_actions():
    import yaml

    data = yaml.safe_load((CATALOG_PATH.parents[1] / "symptoms.yaml").read_text(encoding="utf-8"))
    entry = next(s for s in data["symptoms"] if s["id"] == "backup_before_reinstall")
    assert {"backup_onedrive_state", "backup_bitlocker_state"} <= set(entry["diagnostics"])
    assert {"backup_wifi_profiles", "backup_oem_product_key", "backup_restore_from_other_pc"} <= set(entry["fixes"])
    # The two that write plain-text secrets are fixes (reviewed), never auto-run diagnostics.
    assert not {"backup_wifi_profiles", "backup_oem_product_key"} & set(entry["diagnostics"])


# --- system_protection_enable (review group E) --------------------------------------

SR_KEY = "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\SystemRestore"
SR_POLICY = "HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows NT\\SystemRestore"


def _sp_run(tmp_path, script, table, warn=False):
    from report_rig import ps_quote, registry_stub, run_ps

    log = tmp_path / "calls.log"
    stubs = [
        f"$env:ProgramData = {ps_quote(tmp_path / 'PD')}; $env:SystemDrive = 'C:'",
        registry_stub(table),
        f"function Enable-ComputerRestore {{ [CmdletBinding()] param([string[]] $Drive) Add-Content {ps_quote(log)} ('enable ' + $Drive) }}",
        f"function Disable-ComputerRestore {{ [CmdletBinding()] param([string[]] $Drive) Add-Content {ps_quote(log)} ('disable ' + $Drive) }}",
        f"function vssadmin.exe {{ Add-Content {ps_quote(log)} ('vssadmin ' + ($args -join ' ')); $global:LASTEXITCODE = 0 }}",
        "function Checkpoint-Computer { [CmdletBinding()] param([string] $Description, [string] $RestorePointType) "
        f"Add-Content {ps_quote(log)} ('checkpoint ' + $RestorePointType); "
        + ("Write-Warning 'Nemozno vytvorit novy bod obnovenia.' " if warn else "") + "}",
    ]
    names = ("Get-ItemProperty", "Enable-ComputerRestore", "Disable-ComputerRestore", "vssadmin.exe", "Checkpoint-Computer")
    result = run_ps(script, stubs, names)
    calls = log.read_text(encoding="utf-8-sig").splitlines() if log.exists() else []
    if log.exists():
        log.unlink()
    return result, calls


def _m18_action(action_id):
    return next(a for a in load_module(CATALOG_PATH).actions if a.id == action_id)


def test_system_protection_enable_from_off_sizes_storage_checkpoints_and_undo_disables(tmp_path):
    action = _m18_action("system_protection_enable")
    result, calls = _sp_run(tmp_path, action.command, {})
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["enable C:\\", "vssadmin resize shadowstorage /for=C: /on=C: /maxsize=5%", "checkpoint MODIFY_SETTINGS"]
    assert "First restore point created." in result.stdout
    undone, calls = _sp_run(tmp_path, action.undo_command, {})
    assert undone.returncode == 0, undone.stdout + undone.stderr
    assert calls == ["disable C:\\"]


def test_system_protection_already_on_keeps_the_size_and_undo_leaves_it_on(tmp_path):
    action = _m18_action("system_protection_enable")
    result, calls = _sp_run(tmp_path, action.command, {SR_KEY: {"RPSessionInterval": 1}}, warn=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ["enable C:\\", "checkpoint MODIFY_SETTINGS"]
    assert "did not create a new restore point" in result.stdout
    undone, calls = _sp_run(tmp_path, action.undo_command, {})
    assert undone.returncode == 0 and calls == []


@pytest.mark.parametrize("age_hours, disabled", [(1, ["disable C:\\"]), (13, [])])
def test_system_protection_rerun_keeps_only_this_visits_backup(tmp_path, age_hours, disabled):
    # A backup of an earlier visit ("it was off") must not let the undo of a
    # run that changed nothing turn protection off and delete the restore points.
    action = _m18_action("system_protection_enable")
    _sp_run(tmp_path, action.command, {})
    backup = tmp_path / "PD" / "PortableFix" / "system_protection_enable_backup.json"
    stamp = backup.stat().st_mtime - age_hours * 3600
    os.utime(backup, (stamp, stamp))
    result, _ = _sp_run(tmp_path, action.command, {SR_KEY: {"RPSessionInterval": 1}})
    assert result.returncode == 0, result.stdout + result.stderr
    undone, calls = _sp_run(tmp_path, action.undo_command, {SR_KEY: {"RPSessionInterval": 1}})
    assert undone.returncode == 0 and calls == disabled, undone.stdout + undone.stderr


def test_system_protection_refuses_when_a_policy_turns_it_off(tmp_path):
    result, calls = _sp_run(tmp_path, _m18_action("system_protection_enable").command, {SR_POLICY: {"DisableSR": 1}})
    assert result.returncode == 1 and "REFUSED" in result.stdout and calls == []


# --- P-14: guided restore of an external backup onto another PC ---------------

RESTORE_ID = "backup_restore_from_other_pc"

# robocopy with the never-overwrite flags: copies a file only when the
# destination has none of that name, as /XC /XN /XO do. Without the flags it
# throws, so a command that dropped them cannot pass.
RESTORE_ROBOCOPY = (
    "function robocopy { $a = @($args); "
    "Add-Content -LiteralPath $global:pfLog -Value ('robocopy ' + ($a -join '|')); "
    "foreach ($f in '/XC', '/XN', '/XO', '/XJ') { if ($a -notcontains $f) { throw ('robocopy without ' + $f) } }; "
    "New-Item -ItemType Directory -Force -Path $a[1] | Out-Null; $base = (Convert-Path -LiteralPath $a[0]).TrimEnd('\\'); "
    "if ($a[2] -notlike '/*') { $fs = @(Get-Item -LiteralPath (Join-Path $a[0] $a[2])) } "
    "else { $fs = @(Get-ChildItem -LiteralPath $a[0] -Recurse -File -Force) }; "
    "foreach ($f in $fs) { $to = Join-Path $a[1] $f.FullName.Substring($base.Length).TrimStart('\\'); "
    "if (Test-Path -LiteralPath $to) { continue }; New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null; "
    "Copy-Item -LiteralPath $f.FullName -Destination $to }; $global:LASTEXITCODE = 1 }"
)


def _pick(*ids) -> str:
    return "$__pfItems = [string[]]@(" + ", ".join(_ps_quote(i) for i in ids) + ")"


def _restore_box(tmp_path, backup_box: Box) -> Box:
    """The new PC: its own profile, the stick moved over from the old one."""
    new = Box(tmp_path / "new")
    shutil.copytree(backup_box.drive, new.drive, dirs_exist_ok=True)
    return new


def _restore(box: Box, field="command", ids=None, usf=None, **kwargs):
    ids = ids if ids is not None else [p.name for p in box.backups()]
    stubs = [f"$global:pfLog = {_ps_quote(box.log)}", RESTORE_ROBOCOPY, _pick(*ids)]
    return box.run(getattr(_action(RESTORE_ID), field), usf=usf, extra_stubs=stubs, **kwargs)


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _undo_record(stdout: str):
    from portablefix import pfjson

    payloads = [pfjson.parse_line(line) for line in stdout.splitlines()]
    [record] = pfjson.records([p for p in payloads if p], "undo")
    return record


def test_p14_backup_records_the_source_pc_user_and_folder_map_beside_the_manifest(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    backup = _backup(box)
    info = json.loads((backup / "manifest-info.json").read_text(encoding="utf-8-sig"))
    assert info["SourcePC"] == "PC1" and info["SourceUser"] == "profile" and info["SourceSid"] == CLIENT_SID
    assert info["ManifestSha256"] == _sha((backup / "manifest-sha256.csv").read_bytes())
    assert info["Folders"]["Documents"] == str(box.profile / "OneDrive" / "Dokumenty")
    assert info["Folders"]["Bookmarks\\Chrome\\Default"].endswith("Default")
    # The manifest itself keeps its old three columns, so older versions still verify it.
    header = (backup / "manifest-sha256.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert header == '"Path","Size","SHA256"'
    verify = box.run(_action(VERIFY_ID).command)
    assert verify.returncode == 0 and "VERDICT: OK" in verify.stdout


def test_p14_items_list_the_backups_on_the_drive(tmp_path):
    box = Box(tmp_path)
    _populate(box)
    backup = _backup(box)
    (box.drive / "PortableFix_Backups" / "PC9_20200101_000000").mkdir()  # no manifest: not offered
    result = box.run(_action(RESTORE_ID).items_command)
    assert result.returncode == 0, result.stdout + result.stderr
    from portablefix import items as items_mod

    [item] = items_mod.parse_items(result.stdout.splitlines())
    assert item.id == backup.name
    assert "from PC PC1, user profile" in item.detail


def test_p14_restore_fills_the_new_profile_and_never_overwrites_a_file(tmp_path):
    old = Box(tmp_path / "old")
    expected = _populate(old)
    _write(old.local / "Microsoft" / "Edge" / "User Data" / "Default" / "Bookmarks", b'{"old": 1}')
    _backup(old)
    box = _restore_box(tmp_path, old)
    # Already on the new PC: a same-named file (different content) and an
    # Edge profile - both must stay exactly as they are.
    _write(box.profile / "Desktop" / "poznámky.txt", b"the new PC's own note")
    _write(box.local / "Microsoft" / "Edge" / "User Data" / "Default" / "Bookmarks", b'{"new": 1}')
    before = _tree(box.profile)
    usf = {"Personal": "%USERPROFILE%\\Dokumenty"}
    result = _restore(box, usf=usf)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    for rel, data in before.items():
        assert (box.profile / rel).read_bytes() == data, rel
    assert (box.profile / "Dokumenty" / "faktúry" / "2026.pdf").read_bytes() == expected["Documents/faktúry/2026.pdf"]
    assert (box.profile / "Pictures" / "dovolenka.jpg").read_bytes() == expected["Pictures/dovolenka.jpg"]
    assert (box.profile / "Downloads" / "setup.exe").exists() and (box.profile / "Favorites" / "Banka.url").exists()
    # Chrome had no profile here, so its bookmarks become the first one's; Edge had one.
    chrome = box.local / "Google" / "Chrome" / "User Data" / "Default" / "Bookmarks"
    assert chrome.read_bytes() == expected["Bookmarks/Chrome/Default/Bookmarks"]
    assert "Edge already has a profile on this PC: bookmarks NOT restored" in out
    assert "Firefox profile ab12.default-release: bookmarks not restored automatically" in out
    assert "Desktop -> " in out and ": 0 new file(s), 1 already there (kept, never overwritten)" in out
    assert "Source: PC PC1, user profile" in out
    assert "Restored 5 file(s) into " in out and "1 kept because a file with that name already exists" in out
    # Every write went to the client's profile, never the technician's.
    calls = box.calls("robocopy ")
    assert calls and all(c.split("|")[1].startswith(str(box.profile)) for c in calls), calls
    assert not any(str(box.technician) in c for c in calls)
    record = _undo_record(out)
    assert record["id"] == box.backups()[0].name
    listed = Path(record["prior"]["List"])
    assert listed.parent == tmp_path / "new" / "ProgramData" / "PortableFix" / "RestoreFromOtherPC"
    with listed.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 5 and str(box.profile / "Desktop" / "poznámky.txt") not in {r["Path"] for r in rows}


def test_p14_undo_removes_only_restored_files_that_are_unchanged(tmp_path):
    from portablefix import items as items_mod

    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    own = _write(box.profile / "Desktop" / "poznámky.txt", b"the new PC's own note")
    result = _restore(box)
    assert result.returncode == 0, result.stdout + result.stderr
    record = _undo_record(result.stdout)
    edited = box.profile / "Pictures" / "dovolenka.jpg"
    edited.write_bytes(b"edited by the client")
    gone = box.profile / "Downloads" / "setup.exe"
    script = items_mod.undo_step(RESTORE_ID, _action(RESTORE_ID).undo_command, record["id"], record["prior"])
    undo = box.run(script)
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert "Removed 4 restored file(s)" in undo.stdout and "kept 1" in undo.stdout
    assert edited.read_bytes() == b"edited by the client"
    assert own.read_bytes() == b"the new PC's own note"
    assert not gone.exists() and not (box.profile / "Documents" / "faktúry" / "2026.pdf").exists()
    # Without the client's profile undo removes nothing.
    edited.unlink()
    again = box.run(script, prelude=False)
    assert "nothing was removed" in again.stdout


def test_p14_a_killed_restore_still_has_its_undo_list(tmp_path):
    from portablefix import items as items_mod

    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    own = _write(box.profile / "Documents" / "own.txt", b"the new PC's own file")
    kill = ("${function:pfCopy} = ${function:robocopy}; $global:pfRuns = 0; "
            "function robocopy { if ($global:pfRuns++) { Stop-Process -Id $PID -Force }; pfCopy @args }")
    stubs = [f"$global:pfLog = {_ps_quote(box.log)}", RESTORE_ROBOCOPY, kill, _pick(box.backups()[0].name)]
    result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
    note = box.profile / "Desktop" / "poznámky.txt"
    assert result.returncode != 0 and "Restored " not in result.stdout and note.exists(), result.stdout + result.stderr
    record = _undo_record(result.stdout)
    undo = box.run(items_mod.undo_step(RESTORE_ID, _action(RESTORE_ID).undo_command, record["id"], record["prior"]))
    assert "Removed 1 restored file(s)" in undo.stdout and "kept 0; 5 listed file(s) were not there" in undo.stdout, undo.stdout + undo.stderr
    assert not note.exists() and own.read_bytes() == b"the new PC's own file"


def test_p14_undo_leaves_a_file_the_restore_failed_to_copy_and_the_client_copied_by_hand(tmp_path):
    from portablefix import items as items_mod

    old = Box(tmp_path / "old")
    expected = _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    broken = ("${function:pfCopy} = ${function:robocopy}; "
              "function robocopy { if ($args[1] -like '*Pictures') { $global:LASTEXITCODE = 16 } else { pfCopy @args } }")
    stubs = [f"$global:pfLog = {_ps_quote(box.log)}", RESTORE_ROBOCOPY, broken, _pick(box.backups()[0].name)]
    result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
    assert result.returncode == 1 and "Pictures (robocopy exit 16)" in result.stdout, result.stdout + result.stderr
    by_hand = _write(box.profile / "Pictures" / "dovolenka.jpg", expected["Pictures/dovolenka.jpg"])
    record = _undo_record(result.stdout)
    assert [p.name for p in Path(record["prior"]["List"]).parent.iterdir()] == [Path(record["prior"]["List"]).name]
    undo = box.run(items_mod.undo_step(RESTORE_ID, _action(RESTORE_ID).undo_command, record["id"], record["prior"]))
    assert "Removed 5 restored file(s)" in undo.stdout and by_hand.exists(), undo.stdout + undo.stderr


def test_p14_restore_copies_nothing_when_the_undo_list_cannot_be_written(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    _write(tmp_path / "new" / "ProgramData", b"a file, so no folder can be made below it")
    result = _restore(box)
    assert result.returncode == 1 and "REFUSED: the undo list could not be written" in result.stdout, result.stdout + result.stderr
    assert box.calls("robocopy") == [] and "PFJSON:" not in result.stdout
    assert not (box.profile / "Desktop").exists()


# Windows PowerShell with LongPathsEnabled off: a path of 260 or more characters
# exists only with the \\?\ prefix. Simulated, as CI and developer PCs turn it on.
_MAX_PATH_STUBS = [
    "function pfTooLong($p) { $p = [string]$p; -not $p.StartsWith('\\\\?\\') -and $p.Length -ge 260 }",
    "function Test-Path { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, $PathType = 'Any') "
    "$p = if ($LiteralPath) { $LiteralPath } else { $Path }; "
    "if (pfTooLong $p) { $false } else { Microsoft.PowerShell.Management\\Test-Path -LiteralPath $p -PathType $PathType } }",
    "${function:pfItem} = ${function:Get-Item}; "
    "function Get-Item { [CmdletBinding()] param([Parameter(Position=0)] $Path, $LiteralPath, [switch] $Force) "
    "$p = if ($LiteralPath) { $LiteralPath } else { $Path }; if (-not (pfTooLong $p)) { pfItem -LiteralPath $p -Force:$Force } }",
    "function Get-ChildItem { Microsoft.PowerShell.Management\\Get-ChildItem @args | Where-Object { -not (pfTooLong $_.FullName) } }",
    "${function:pfHash} = ${function:Get-FileHash}; "
    "function Get-FileHash { [CmdletBinding()] param([string] $LiteralPath, [string] $Algorithm) "
    "if (pfTooLong $LiteralPath) { throw 'path too long' }; pfHash -LiteralPath $LiteralPath -Algorithm $Algorithm }",
    # The real one: it handles long paths, and only copies between the test's own folders (E: is a PSDrive).
    "function robocopy { $a = @($args | ForEach-Object { ([string]$_).Replace('E:\\', (Get-PSDrive E).Root.TrimEnd('\\') + '\\') }); robocopy.exe @a }",
]


@pytest.mark.skipif(os.name != "nt", reason="needs Windows paths")
def test_p14_files_on_long_paths_are_backed_up_verified_restored_and_undone(tmp_path):
    from portablefix import items as items_mod

    old, box = Box(tmp_path / "old"), Box(tmp_path / "new")
    rel = Path("Documents", *["d" * 60 + str(i) for i in range(4)])
    names = ("mine.txt", "same.txt")
    for name in names:
        target = _long(old.profile / rel / name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        Path(target).write_bytes(name.encode())
    stubs = [f"$global:pfLog = {_ps_quote(box.log)}", *_MAX_PATH_STUBS]
    try:
        made = old.run(_action(BACKUP_ID).command, extra_stubs=stubs)
        assert made.returncode == 0, made.stdout + made.stderr
        [backup] = old.backups()
        assert set(_manifest(backup)) == {(rel / n).as_posix() for n in names}
        verify = old.run(_action(VERIFY_ID).command, extra_stubs=stubs)
        assert "VERDICT: OK - all 2 file(s)" in verify.stdout, verify.stdout + verify.stderr
        shutil.copytree(_long(old.drive), _long(box.drive), dirs_exist_ok=True)
        # Already on the new PC, same content: kept, and never in the undo list.
        kept, restored = (Path(_long(box.profile / rel / n)) for n in reversed(names))
        os.makedirs(kept.parent)
        kept.write_bytes(b"same.txt")
        stubs.append(_pick(backup.name))
        preview = box.run(_action(RESTORE_ID).preview_command, extra_stubs=stubs)
        assert "Would copy 1 file(s)" in preview.stdout and not restored.exists(), preview.stdout + preview.stderr
        result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
        assert result.returncode == 0 and "Restored 1 file(s)" in result.stdout, result.stdout + result.stderr
        assert restored.read_bytes() == b"mine.txt"
        record = _undo_record(result.stdout)
        undo = box.run(items_mod.undo_step(RESTORE_ID, _action(RESTORE_ID).undo_command, record["id"], record["prior"]), extra_stubs=stubs)
        assert "Removed 1 restored file(s)" in undo.stdout, undo.stdout + undo.stderr
        assert not restored.exists() and kept.exists()
        # A long-path file the manifest does not list is caught, not copied unchecked.
        extra = Path(_long(box.drive / "PortableFix_Backups" / backup.name / "Files" / rel / "planted.txt"))
        extra.write_bytes(b"x")
        result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
        assert result.returncode == 1 and "Not in the manifest: 1 file(s)" in result.stdout, result.stdout + result.stderr
        assert not restored.exists()
        extra.unlink()
        # A junction that deep is seen too, so nothing is written through it.
        victim = tmp_path / "victim"
        victim.mkdir()
        shutil.rmtree(kept.parent)
        _junction_at(str(kept.parent), victim)
        result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
        assert "SKIPPED, a subfolder behind a junction or link" in result.stdout, result.stdout + result.stderr
        assert list(victim.iterdir()) == []
    finally:
        for side in (old, box):
            shutil.rmtree(_long(side.tmp), ignore_errors=True)


def _junction_at(link: str, target: Path) -> None:
    subprocess.run([_powershell_or_skip(), "-NoProfile", "-Command",
                    f"New-Item -ItemType Junction -Path {_ps_quote(link)} -Target {_ps_quote(target)}"],
                   check=True, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.skipif(os.name != "nt", reason="needs Windows paths")
@pytest.mark.parametrize("end", [".", " "])
def test_p14_restore_refuses_a_name_that_windows_would_change(tmp_path, end):
    # "faktúry." is checked as "faktúry" by Win32 but is another folder behind \\?\.
    old = Box(tmp_path / "old")
    _populate(old)
    backup = _backup(old)
    for rel in (f"faktúry{end}\\a.txt", f"b.txt{end}"):
        target = _long(backup / "Files" / "Documents") + "\\" + rel
        os.makedirs(os.path.dirname(target), exist_ok=True)
        Path(target).write_bytes(b"x")
        with (backup / "manifest-sha256.csv").open("a", encoding="utf-8", newline="") as fh:
            fh.write(f'"Documents\\{rel}","1","{_sha(b"x")}"\r\n')
    (backup / "manifest-info.json").unlink()
    old.log.write_text("", encoding="utf-8")
    try:
        for field, text in (("command", "REFUSED: "), ("preview_command", "Would refuse: ")):
            result = _restore(old, field=field)
            assert text in result.stdout and result.stdout.count("Invalid path: ") == 2, result.stdout + result.stderr
        assert old.calls("robocopy ") == []
    finally:
        shutil.rmtree(_long(old.drive), ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
@pytest.mark.parametrize("end", [".", " "])
def test_p14_undo_never_follows_a_listed_name_that_windows_would_change(tmp_path, end):
    from portablefix import items as items_mod

    box = Box(tmp_path)
    victim = _write(tmp_path / "victim" / "f.txt", b"x")
    _write(box.profile / "link" / "f.txt", b"y")
    link = _long(box.profile / "link") + end
    _junction_at(link, victim.parent)
    listed = [f"{box.profile}\\link{end}\\f.txt", f"{box.profile}\\link\\f.txt{end}"]
    csv_file = _write(tmp_path / "ProgramData" / "PortableFix" / "RestoreFromOtherPC" / "l.csv",
                      ("Path,SHA256\r\n" + "".join(f'"{p}",{_sha(b"x")}\r\n' for p in listed)).encode())
    try:
        assert Path(link + "\\f.txt").read_bytes() == b"x"
        undo = box.run(items_mod.undo_step(RESTORE_ID, _action(RESTORE_ID).undo_command, "A", {"List": str(csv_file)}))
        assert undo.stdout.count("Kept (") == 2 and "Removed 0 restored file(s)" in undo.stdout, undo.stdout + undo.stderr
        assert victim.exists() and (box.profile / "link" / "f.txt").exists()
    finally:
        os.rmdir(link)


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
def test_p14_restore_rechecks_subfolders_right_before_each_copy(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    victim = tmp_path / "victim"
    victim.mkdir()
    (box.profile / "Documents").mkdir()
    # Desktop is copied first; a subfolder of Documents becomes a junction meanwhile.
    swap = ("${function:pfCopy} = ${function:robocopy}; function robocopy { pfCopy @args; "
            f"if ($args[1] -like '*Desktop') {{ New-Item -ItemType Junction -Path {_ps_quote(box.profile / 'Documents' / 'faktúry')} "
            f"-Target {_ps_quote(victim)} | Out-Null }} }}")
    stubs = [f"$global:pfLog = {_ps_quote(box.log)}", RESTORE_ROBOCOPY, swap, _pick(box.backups()[0].name)]
    result = box.run(_action(RESTORE_ID).command, extra_stubs=stubs)
    assert result.returncode == 1 and "Copy failed: Documents: " in result.stdout, result.stdout + result.stderr
    assert "behind a junction or link" in result.stdout and list(victim.iterdir()) == []


@pytest.mark.parametrize("damage", ["changed", "missing", "extra", "extra_Count", "extra_Keys", "manifest_edited",
                                    "info_missing_hash"])
def test_p14_restore_refuses_a_backup_that_does_not_match_its_manifest(tmp_path, damage):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    [backup] = box.backups()
    files = backup / "Files"
    if damage == "changed":
        note = files / "Desktop" / "poznámky.txt"
        note.write_bytes(note.read_bytes()[::-1])  # same size: only the hash catches it
    elif damage == "missing":
        (files / "Pictures" / "dovolenka.jpg").unlink()
    elif damage == "extra":
        _write(files / "Desktop" / "planted.exe", b"MZ")
    elif damage.startswith("extra_"):
        # A hashtable key with the name of a member must not hide the member.
        _write(files / damage[6:], b"MZ")
    elif damage == "manifest_edited":
        manifest = backup / "manifest-sha256.csv"
        manifest.write_bytes(manifest.read_bytes() + b'"Desktop/x.txt","0","' + _sha(b"").encode() + b'"\r\n')
        _write(files / "Desktop" / "x.txt", b"")
    else:
        info = backup / "manifest-info.json"
        data = json.loads(info.read_text(encoding="utf-8-sig"))
        data["ManifestSha256"] = "0" * 64
        info.write_text(json.dumps(data), encoding="utf-8")
    result = _restore(box)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "REFUSED: " in result.stdout and "nothing was restored" in result.stdout
    assert box.calls("robocopy") == []
    assert not (box.profile / "Desktop").exists()
    assert not (tmp_path / "new" / "ProgramData").exists()


def test_p14_listed_files_named_like_hashtable_members_do_not_break_the_check(tmp_path):
    # $ok.Keys with a key "Keys" was that file's hash, not the list of files.
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    [backup] = box.backups()
    (backup / "manifest-info.json").unlink()
    manifest = backup / "manifest-sha256.csv"
    rows = b""
    for name in ("Count", "Keys", "ContainsKey", "Remove"):
        _write(backup / "Files" / name, b"x")
        rows += f'"{name}","1","{_sha(b"x")}"\r\n'.encode()
    manifest.write_bytes(manifest.read_bytes() + rows)
    assert "Would copy" in box.run(_action(RESTORE_ID).preview_command, extra_stubs=[_pick(backup.name)]).stdout
    result = _restore(box)
    assert result.returncode == 0 and "file(s) verified (SHA-256)" in result.stdout, result.stdout + result.stderr
    assert (box.profile / "Desktop").exists()
    (backup / "Files" / "Keys").write_bytes(b"y")
    result = _restore(box)
    assert result.returncode == 1 and "Changed: Keys" in result.stdout, result.stdout + result.stderr


def test_p14_restore_without_the_clients_profile_refuses(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    for field, code, text in (("command", 1, "REFUSED: "), ("preview_command", 0, "Would refuse: ")):
        result = _restore(box, field=field, prelude=False)
        assert result.returncode == code, result.stdout + result.stderr
        assert text + "the signed-in user's profile folder could not be determined" in result.stdout
    assert box.calls("robocopy") == [] and not (box.technician / "Desktop" / "poznámky.txt").exists()


@pytest.mark.parametrize("ids", [[], ["a", "b"], ["..\\..\\Windows"]])
def test_p14_restore_needs_exactly_one_backup_folder(tmp_path, ids):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    result = _restore(box, ids=ids)
    assert result.returncode == 1 and "REFUSED: " in result.stdout, result.stdout + result.stderr
    assert box.calls("robocopy") == []


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
@pytest.mark.parametrize("where", ["outside", "junction", "subfolder_junction"])
def test_p14_restore_skips_a_folder_the_client_pointed_elsewhere(tmp_path, where):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    victim = tmp_path / "Windows" / "System32"
    victim.mkdir(parents=True)
    usf = {}
    if where == "outside":
        usf["Personal"] = str(victim)
    elif where == "junction":
        _junction(box.profile / "Dokumenty", victim)
        usf["Personal"] = "%USERPROFILE%\\Dokumenty"
    else:
        # Documents itself is fine, but the subfolder the backup writes into is a junction.
        (box.profile / "Documents").mkdir()
        _junction(box.profile / "Documents" / "faktúry", victim)
    result = _restore(box, usf=usf)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Documents -> " in result.stdout and "SKIPPED" in result.stdout
    assert "Restore INCOMPLETE - not restored: Documents" in result.stdout
    assert list(victim.iterdir()) == []
    assert (box.profile / "Desktop" / "poznámky.txt").exists()  # the rest is restored
    preview = _restore(box, field="preview_command", usf=usf)
    assert preview.returncode == 0 and "SKIPPED" in preview.stdout


def test_p14_preview_shows_counts_and_conflicts_and_copies_nothing(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    _write(box.profile / "Desktop" / "poznámky.txt", b"mine")
    result = _restore(box, field="preview_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Would copy 5 file(s) into " in result.stdout and "1 kept because a file with that name" in result.stdout
    assert "Pictures -> " in result.stdout and ": 1 new file(s), 0 already there" in result.stdout
    assert box.calls("robocopy") == [] and not (box.profile / "Pictures").exists()
    assert not (tmp_path / "new" / "ProgramData").exists()


def test_p14_restore_lists_wifi_and_winget_but_imports_neither_and_prints_no_secret(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    backup = _backup(old)
    wifi = old.drive / "PortableFix_ReinstallPrep" / "PC1" / "20260101_120000_WiFi"
    _write(wifi / "Wi-Fi-Home.xml", f"<keyMaterial>{SECRET_WIFI}</keyMaterial>".encode())
    winget = {"Sources": [{"Packages": [{"PackageIdentifier": "Mozilla.Firefox"}, {"PackageIdentifier": "7zip.7zip"}]}]}
    _write(backup / "winget-packages.json", json.dumps(winget).encode())
    box = _restore_box(tmp_path, old)
    stubs = ["function netsh { throw 'netsh must not run' }", "function winget { throw 'winget must not run' }"]
    result = box.run(_action(RESTORE_ID).command, extra_stubs=[f"$global:pfLog = {_ps_quote(box.log)}",
                     RESTORE_ROBOCOPY, _pick(backup.name), *stubs], extra_names=["netsh", "winget"])
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Wi-Fi profiles of PC1: 1 file(s) in " in out and "NOT imported" in out
    assert SECRET_WIFI not in out and "Wi-Fi-Home" not in out
    assert "2 app(s), NOT installed: Mozilla.Firefox, 7zip.7zip" in out
    assert "Data\\standard_apps.json" in out


def test_p14_restore_takes_an_older_backup_without_manifest_info(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    backup = _backup(old)
    (backup / "manifest-info.json").unlink()
    box = _restore_box(tmp_path, old)
    result = _restore(box)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Source: PC PC1 (an older backup without manifest-info.json)" in result.stdout
    assert (box.profile / "Desktop" / "poznámky.txt").read_bytes() == b"desktop note"


def test_p14_restore_action_flags():
    action = _action(RESTORE_ID)
    assert action.risk == RiskLevel.MODERATE and action.items_command and action.preview_command
    assert action.undo_command and action.changes_system is False and action.exclude_from_select_all
    assert action.inactivity_timeout_sec >= 1800 and action.hard_cap_sec > 7200
    for script in (action.command, action.undo_command):
        # Files are removed one by one, never a folder tree.
        assert "-Recurse -Force" not in script.replace("Get-ChildItem -LiteralPath $files -Recurse -File -Force", "")
        assert "Remove-Item -Recurse" not in script and "rmdir" not in script.lower()
    assert "key=clear" not in action.command and "netsh wlan add" in action.command  # only told, never run
    for flag in ("/XC", "/XN", "/XO", "/XJ"):
        assert f"'{flag}'" in action.command
    assert not {"/MIR", "/PURGE", "/MOV", "/MOVE", "/IS", "/IT"} & set(re.findall(r"'(/[A-Z]+)'", action.command))


def test_p14_restore_output_cannot_be_forged_by_the_backup(tmp_path):
    # manifest-info.json is on the stick: a line break in it must not start
    # a PFJSON line (a fake undo record or finding) in the action's output.
    old = Box(tmp_path / "old")
    _populate(old)
    backup = _backup(old)
    info = backup / "manifest-info.json"
    data = json.loads(info.read_text(encoding="utf-8-sig"))
    data["SourceUser"] = 'jan\nPFJSON:{"findings": [{"id": "x"}]}'
    info.write_text(json.dumps(data), encoding="utf-8")
    box = _restore_box(tmp_path, old)
    result = _restore(box, field="preview_command")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [line for line in result.stdout.splitlines() if line.startswith("PFJSON:")]
    assert "user jan PFJSON:" in result.stdout


# --- onedrive_sync_blockers_report (wave 3 WP4, action 10) -------------------------------

def _blockers(tmp_path, root, *, max_items=None):
    """Runs the report with the signed-in user's OneDrive account pointing at
    root (registry stubbed, the folder walk is real)."""
    command = _action("onedrive_sync_blockers_report").command
    if max_items is not None:
        assert "$maxItems = 300000;" in command
        command = command.replace("$maxItems = 300000;", f"$maxItems = {max_items};")
    hive = target_user.hive_path("S-1-5-21-1-2-3-1001")
    accounts = hive + "\\Software\\Microsoft\\OneDrive\\Accounts"
    stubs = [
        f"$__pfUserHive = {_ps_quote(hive)}",
        "function Get-ChildItem { [CmdletBinding()] param($LiteralPath) "
        f"if ([string]$LiteralPath -eq {_ps_quote(accounts)}) {{ [pscustomobject]@{{ PSPath = {_ps_quote(accounts + chr(92) + 'Business1')} }} }} }}",
        "function Get-Item { [CmdletBinding()] param($LiteralPath) "
        f"if ([string]$LiteralPath -ne {_ps_quote(accounts + chr(92) + 'Business1')}) {{ return }}; "
        f"$o = [pscustomobject]@{{ F = {_ps_quote(str(root))} }}; "
        "$o | Add-Member ScriptMethod GetValue { param($n, $d) if ($n -eq 'UserFolder') { $this.F } else { $d } }; $o }",
    ]
    guard = ("foreach ($n in 'Get-ChildItem', 'Get-Item') { if ((Get-Command $n | Select-Object -First 1).CommandType "
             "-ne 'Function') { exit 97 } }")
    exe = shutil.which("powershell") or pytest.skip("no PowerShell available")
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         "; ".join(["[Console]::OutputEncoding=[Text.Encoding]::UTF8", *stubs, guard, command])],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _long(path: Path) -> str:
    return "\\\\?\\" + str(path)


def test_onedrive_blockers_finds_what_onedrive_refuses(tmp_path):
    root = tmp_path / "OneDrive - Contoso"
    (root / "Docs").mkdir(parents=True)
    (root / "Docs" / "ok.txt").write_text("x")
    (root / "Docs" / "_vti_cnf.txt").write_text("x")
    # Names Windows' normal APIs refuse to create.
    open(_long(root / "Docs" / "CON.txt"), "w").close()
    open(_long(root / "Docs") + "\\trail ", "w").close()
    deep = Path(_long(root)) / ("d" * 120) / ("e" * 120) / ("f" * 120)
    os.makedirs(deep)
    open(str(deep / ("g" * 50 + ".txt")), "w").close()
    out = _blockers(tmp_path, root)
    assert f"OneDrive folder: {root}" in out
    assert "found 4 that OneDrive cannot sync" in out, out
    assert "reserved name: 1" in out and "leading or trailing space: 1" in out
    assert "name contains _vti_: 1" in out and "path in OneDrive over 400 characters: 1" in out
    assert str(root / "Docs" / "CON.txt") + "  <- reserved name" in out
    assert "ok.txt" not in out and "Stopped early" not in out


def test_onedrive_blockers_respects_its_hard_cap_on_a_large_tree(tmp_path):
    root = tmp_path / "OneDrive"
    for i in range(30):
        (root / f"dir{i}").mkdir(parents=True)
        (root / f"dir{i}" / "_vti_.txt").write_text("x")
    out = _blockers(tmp_path, root, max_items=10)
    assert "Stopped early (limit 10 entries" in out
    assert "Checked 11 file(s)" in out


def test_onedrive_blockers_without_onedrive_says_so(tmp_path):
    out = _blockers(tmp_path, tmp_path / "missing")
    assert "OneDrive folder not found" in out and "found 0" in out


def test_onedrive_blockers_catalog_contract():
    action = _action("onedrive_sync_blockers_report")
    assert action.risk == RiskLevel.SAFE and action.undo_command is None
    assert action.hard_cap_sec and action.inactivity_timeout_sec
    assert "Set-Content" not in action.command and "Remove-Item" not in action.command


@pytest.mark.parametrize("root", ["\\\\attacker\\share\\OneDrive", "\\\\?\\UNC\\attacker\\share", "//attacker/share", "OneDrive"])
def test_onedrive_blockers_skips_a_root_that_is_not_on_a_local_drive(tmp_path, root):
    # The root is a raw registry value: a UNC path must be refused before
    # GetFullPath / Directory.Exists could authenticate to the server.
    out = _blockers(tmp_path, root)
    assert "Skipped a OneDrive folder that is not on a local drive." in out
    assert "OneDrive folder not found" not in out and "OneDrive folder: " not in out
    command = _action("onedrive_sync_blockers_report").command
    assert command.index("-notmatch '^[A-Za-z]:\\\\'") < command.index("GetFullPath")
    assert "StartsWith('\\\\')" not in command


def test_onedrive_blockers_skips_a_root_behind_a_junction(tmp_path):
    real = tmp_path / "real"
    (real / "OneDrive").mkdir(parents=True)
    (real / "OneDrive" / "_vti_.txt").write_text("x")
    link = tmp_path / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = _blockers(tmp_path, link / "OneDrive")
    assert f"Skipped a OneDrive folder behind a junction or link: {link}" in out
    assert "_vti_" not in out.split("Skipped", 1)[0]


# --- Folder paths from the user's own hive never reach the network -------------------------
# A shell-folder value is writable by the user: a UNC path (or a link to one) there would
# make Windows authenticate to that server with the account PortableFix runs under.

_FREE_LETTER = next((c for c in "ZYXWVUTSRQPONMLKJIHGF" if not os.path.exists(c + ":\\")), "Z")
_NET_USF = {
    "Desktop": "\\\\attacker.invalid\\share\\Desktop",
    "Personal": "\\\\?\\UNC\\attacker.invalid\\share\\Docs",
    "My Pictures": "//attacker.invalid/share/Pics",
    # A mapped-drive-style letter: not a fixed or removable drive.
    "Favorites": _FREE_LETTER + ":\\pfmapped\\Fav",
    "{374DE290-123F-4565-9164-39C4925E467B}": "pfrelative\\Downloads",
    # Join-Path below it must not fail on a missing drive, so a UNC path here.
    "Local AppData": "\\\\attacker.invalid\\share\\Local",
    "AppData": "\\\\attacker.invalid\\share\\Roaming",
}
_NET_MARKERS = ("attacker.invalid", "pfmapped", "pfrelative")


def _fs_log_stubs(box: Box) -> list[str]:
    lg = _ps_quote(box.log)
    return [f"function {n} {{ Add-Content -LiteralPath {lg} -Encoding UTF8 -Value ('fs {n} ' + ($args -join '|')); "
            f"Microsoft.PowerShell.Management\\{n} @args }}" for n in ("Test-Path", "Get-ChildItem")]


def _fs_calls(box: Box) -> list[str]:
    return box.calls("fs ") + box.calls("item ")


@pytest.mark.parametrize("aid, field, skipped", [
    ("backup_user_folders", "preview_command", 4),
    ("backup_user_folders", "command", 4),
    ("backup_user_folders", "undo_command", 1),
    ("backup_restore_latest", "command", 1),
    ("backup_user_data_external", "preview_command", 5 + 3 + 1),
    ("backup_user_data_external", "command", 5 + 3 + 1),
    ("backup_onedrive_state", "command", 3),
])
def test_hive_paths_off_a_local_drive_are_skipped_before_any_filesystem_call(tmp_path, aid, field, skipped):
    box = Box(tmp_path)
    _quick_setup(box)
    backup = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup" / "20260101_000000"
    _write(backup / "Desktop" / "a.txt", b"x")
    _owned(backup)
    result = box.run(getattr(_action(aid), field), usf=_NET_USF, extra_stubs=_fs_log_stubs(box),
                     extra_names=["Test-Path", "Get-ChildItem"])
    out = result.stdout
    assert out.count("not on a local drive") == skipped, out + result.stderr
    assert not [c for c in _fs_calls(box) if any(m in c for m in _NET_MARKERS)], _fs_calls(box)
    assert box.calls("robocopy ") == [] or not any(m in c for c in box.calls("robocopy ") for m in _NET_MARKERS)


def test_restore_from_other_pc_skips_hive_paths_off_a_local_drive(tmp_path):
    old = Box(tmp_path / "old")
    _populate(old)
    _backup(old)
    box = _restore_box(tmp_path, old)
    for field in ("preview_command", "command"):
        box.log.write_text("", encoding="utf-8")
        result = _restore(box, field=field, usf=_NET_USF)
        assert "Documents -> " + _NET_USF["Personal"] + " : SKIPPED, not on a local drive" in result.stdout, result.stdout
        assert "Chrome bookmarks -> " + _NET_USF["Local AppData"] + "\\Google\\Chrome\\User Data : SKIPPED, not on a local drive" in result.stdout
        assert not [c for c in _fs_calls(box) if any(m in c for m in _NET_MARKERS)], _fs_calls(box)


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
@pytest.mark.parametrize("aid, field", [
    ("backup_user_folders", "command"), ("backup_user_data_external", "preview_command"),
    ("backup_onedrive_state", "command"), ("backup_restore_latest", "command"),
])
def test_hive_path_below_a_junction_is_skipped_without_looking_through_it(tmp_path, aid, field):
    box = Box(tmp_path)
    _quick_setup(box)
    backup = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup" / "20260101_000000"
    _write(backup / "Desktop" / "a.txt", b"x")
    _owned(backup)
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "Docs" / "secret.txt", b"not the client's")
    _junction(box.profile / "J", elsewhere)
    usf = {"Personal": "%USERPROFILE%\\J\\Docs", "Desktop": "%USERPROFILE%\\J\\Docs"}
    result = box.run(getattr(_action(aid), field), usf=usf, extra_stubs=_fs_log_stubs(box),
                     extra_names=["Test-Path", "Get-ChildItem"])
    assert f"behind a junction or link ({box.profile / 'J'})" in result.stdout, result.stdout + result.stderr
    # The link itself is looked at, never anything through it.
    assert not [c for c in _fs_calls(box) if "J\\Docs" in c], _fs_calls(box)
    assert "secret.txt" not in result.stdout


def test_hive_path_checks_come_before_any_filesystem_call_in_the_command_text():
    for a in load_module(CATALOG_PATH).actions:
        for field in ("command", "undo_command", "preview_command"):
            s = getattr(a, field) or ""
            if "$chk ={" in s:
                assert "$chk ={ param($p, $roots) $w = Test-PfLocalPath $p; if ($w) { return $w }; $full =" in s, (a.id, field)
            if "$chkNew = {" in s:
                assert "$chkNew = { param($p) $w = Test-PfLocalPath $p; if ($w) { return $w }; $full =" in s, (a.id, field)
    command = _action("onedrive_sync_blockers_report").command
    assert command.index("-notmatch '^[A-Za-z]:\\\\'") < command.index("GetFullPath")
    assert command.index("$it.LinkType -eq 'Junction'") < command.index("[IO.Directory]::Exists")
    assert "Split-Path -Parent $q" not in command


@pytest.mark.skipif(os.name != "nt", reason="needs an NTFS junction")
def test_onedrive_blockers_skips_a_root_whose_parent_is_a_junction(tmp_path):
    real = tmp_path / "real"
    (real / "Users" / "jan" / "OneDrive").mkdir(parents=True)
    (real / "Users" / "jan" / "OneDrive" / "_vti_.txt").write_text("x")
    link = tmp_path / "link"
    _junction(link, real)
    out = _blockers(tmp_path, link / "Users" / "jan" / "OneDrive")
    assert f"Skipped a OneDrive folder behind a junction or link: {link}" in out
    assert "OneDrive folder not found" not in out and "_vti_" not in out


@pytest.mark.skipif(sys.platform != "win32", reason="runs PowerShell")
@pytest.mark.parametrize("sid, expected", [("S-1-5-21-1", "20260101_000000"), ("S-1-5-21-2", "20260202_000000"),
                                           ("S-1-5-21-3", ""), ("", "")])
def test_m18_restore_picks_only_the_signed_in_users_backup(tmp_path, sid, expected):
    root = tmp_path / "PortableFix" / "UserFileBackup"
    for name, owner in (("20260101_000000", "S-1-5-21-1"), ("20260202_000000", "S-1-5-21-2"), ("20260303_000000", None)):
        (root / name).mkdir(parents=True)
        if owner:
            (root / (name + ".owner")).write_bytes(owner.encode("ascii") + b"\r\n")
    by_id = {a.id: a for a in load_module(CATALOG_PATH).actions}
    for script in (by_id["backup_restore_latest"].command, by_id["backup_user_folders"].undo_command):
        pick = script[script.index("$all = @("):script.index("if ($latest)")]
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"$env:ProgramData = '{tmp_path}'; $__pfUserSid = '{sid}'; {pick} Write-Output \"picked=$($latest.Name)\""],
            capture_output=True, text=True, timeout=120)
        assert result.stdout.strip() == f"picked={expected}", result.stderr


@pytest.mark.parametrize("field", ["restore", "undo"])
def test_m18_restore_refuses_another_accounts_backup(tmp_path, field):
    box = Box(tmp_path)
    backup = tmp_path / "ProgramData" / "PortableFix" / "UserFileBackup" / "20260101_120000"
    _write(backup / "Documents" / "a.txt", b"a")
    _owned(backup, "S-1-5-21-4444-5555-6666-1009")
    (box.profile / "Desktop").mkdir(exist_ok=True)
    script = (_action("backup_restore_latest").command if field == "restore"
              else _action("backup_user_folders").undo_command)
    result = box.run(script)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "belong to another account" in result.stdout and "nothing was restored" in result.stdout
    assert box.calls("robocopy") == []

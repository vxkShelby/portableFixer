"""Apps & Features shows the DisplayVersion the installer wrote; an in-app
update replaces the files but not that entry, so it showed the old version
forever (P-7). Fixed at startup when the entry is this install's.

No admin needed for the installer's default per-user install (HKCU, or the
client's hive when elevated over the shoulder - an elevated process can
write HKEY_USERS). A per-machine (HKLM) entry is fixed only when the app
runs elevated; otherwise the write is refused and ignored. A portable copy
has no entry and is never touched."""

import os
import winreg
from pathlib import Path

# The installer's AppId (installer/PortableFix.iss) + Inno Setup's "_is1".
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{B4E6C6A0-3F5D-4B7C-9E1A-2C8D6F0A1B3E}_is1"


def _read(root, key: str) -> tuple[str, str]:
    with winreg.OpenKey(root, key) as handle:
        return winreg.QueryValueEx(handle, "InstallLocation")[0], winreg.QueryValueEx(handle, "DisplayVersion")[0]


def _write(root, key: str, version: str) -> None:
    with winreg.OpenKey(root, key, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, "DisplayVersion", 0, winreg.REG_SZ, version)


def _same_dir(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def sync_display_version(install_dir: Path, version: str, target_sid: str | None = None,
                         read=_read, write=_write) -> int:
    """Sets DisplayVersion to `version` on every uninstall entry whose
    InstallLocation is `install_dir`; returns how many changed. Never raises."""
    locations = [(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY), (winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY)]
    if target_sid:
        locations.append((winreg.HKEY_USERS, f"{target_sid}\\{UNINSTALL_KEY}"))
    changed = 0
    for root, key in locations:
        try:
            location, current = read(root, key)
            if isinstance(location, str) and location and _same_dir(location, install_dir) and current != version:
                write(root, key, version)
                changed += 1
        except (OSError, TypeError, ValueError):
            continue
    return changed

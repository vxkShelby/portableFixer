import ctypes
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from . import paths


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def harden_environment() -> None:
    """Called once at start-up: every process an elevated PortableFix starts
    inherits this environment, so none of them finds a program or PowerShell
    module in a folder a standard user can write (a planted winget.exe), or
    loads code a user's variable names (a .NET profiler)."""
    if is_admin():
        paths.drop_code_loading_variables()
        os.environ.update(paths.elevated_environment())


def elevation_blockers(base_dir: Path, should_stop: Callable[[], bool] | None = None) -> list[str]:
    """S6: what keeps "Restart as administrator" from elevating - every file
    under App/, Modules/, Vendor/ that does not match the signed
    Data/SHA256SUMS (or the manifest itself). Re-hashed now: the start-up
    check is stale by the time UAC is asked. A missing App/pfx.exe is no blocker
    (update_swap.engine_is_gone). From source: [] (no manifest)."""
    if not getattr(sys, "frozen", False):
        return []
    from .integrity import check_integrity
    from .update_swap import engine_is_gone

    found = check_integrity(Path(base_dir), should_stop, required=True)
    return [rel for rel in found if not engine_is_gone(Path(base_dir), rel)]


def must_verify_elevated(base_dir: Path) -> bool:
    """S6 (G2-G4): the shipped app runs as administrator from a folder a
    standard user can write (a stick, a per-user install). It then trusts
    only files the signed manifest covers - not UserModules/, not
    allow_modified_modules from Data/settings.json."""
    return bool(getattr(sys, "frozen", False)) and is_admin() and not paths.is_protected_install(base_dir)


def relaunch_as_admin(executable: str, args: list[str] | None = None, wait_pids: list[int] | None = None) -> int:
    """ShellExecuteW 'runas'. wait_pids become --wait-pid arguments: the
    elevated copy waits for those processes to exit before it takes the
    single-instance mutex (see main.py)."""
    argv = list(args or [])
    for pid in wait_pids or ():
        argv += ["--wait-pid", str(int(pid))]
    # list2cmdline quotes each arg Windows-correctly - a plain " ".join broke
    # on any path containing a space (e.g. the script path in dev mode).
    params = subprocess.list2cmdline(argv) if argv else ""
    # A onefile child passes its _PYI_* variables on; without the reset the
    # new bootloader takes them as its own and reuses this process's _MEI
    # folder, which is deleted as soon as this process exits.
    previous = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
    if result <= 32:
        # The app keeps running - leave its environment as it was.
        if previous is None:
            os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        else:
            os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = previous
    return result

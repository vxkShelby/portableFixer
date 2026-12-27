import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent
    return Path(__file__).resolve().parent.parent


def app_icon_path(base_dir: Path) -> Path:
    """Research G32: the shipped app parses its icon from the copy bundled
    inside the exe (build.ps1 --add-data), which the signed manifest covers
    as App/PortableFix.exe - never the drive's root portablefix.ico, which
    no manifest lists and anyone with the stick could swap."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass) / "portablefix.ico"
    return Path(base_dir) / "portablefix.ico"


def _raw_temp_dir() -> str:
    # os.environ["TEMP"] directly, not tempfile.gettempdir() - the latter
    # checks TMPDIR before TEMP, but the PowerShell side reads $env:TEMP
    # literally. If TMPDIR were ever set to a different directory than TEMP,
    # this function and the PowerShell command would silently reason about
    # two different roots - exactly the class of bug this module exists to
    # close, just via a different env var.
    return os.environ.get("TEMP") or tempfile.gettempdir()


def resolve_temp_root() -> Path | None:
    """Canonical %TEMP% root, or None if it can't be resolved."""
    try:
        return Path(_raw_temp_dir()).resolve()
    except OSError:
        return None


def resolve_windir_temp_root() -> Path | None:
    """Canonical %WINDIR%\\Temp root, or None if it can't be resolved."""
    windir = _windows_dir()
    if not windir:
        return None
    try:
        return (Path(windir) / "Temp").resolve()
    except OSError:
        return None


def _compute_protected_child(app_dir: Path, raw_root: Path, resolved_root: Path | None) -> Path | None:
    """Shared logic behind compute_temp_protected_child and its %WINDIR%\\Temp
    sibling.

    Both `app_dir` and `resolved_root` are already canonicalized with
    Path.resolve(), which asks the OS to resolve symlinks/junctions and
    rewrite any short (8.3) path alias to the real long-form path. That's
    what makes the result safe to compare against plain PowerShell path
    strings later - PowerShell doesn't have to reason about ancestry,
    trailing slashes, or short/long-path aliasing, because Python already
    normalized both sides before this was computed.

    Returns None when the app isn't under the root at all - the
    overwhelmingly common case (USB drive, Program Files, etc.): nothing to
    protect, the caller's wipe-everything-under-root action runs unmodified.

    Two situations have no single safe child to protect, and both are
    signalled the same way: returning `resolved_root` itself (never a valid
    "child to protect" otherwise, since a directory is never its own
    top-level child). Callers detect this by comparing the result against
    the matching resolve_*_root() and must refuse to run the wipe entirely
    rather than pick an unsafe child:

    1. `app_dir` resolves to the root itself - the whole root would have to
       be excluded.
    2. `raw_root` sits behind a reparse point (junction/symlink) - e.g. a
       user redirected %TEMP% to another drive with `mklink /J`, a common
       "move Temp off the SSD" tip. PowerShell's Get-ChildItem enumerates
       through the *raw* root path, so it reports children in unresolved
       (junction-prefixed) form; this function's answer is always resolved.
       Comparing a resolved protected-child against PowerShell's unresolved
       child path would silently never match, so if the app is actually
       found under the resolved root in this situation, refuse rather than
       hand back a comparison that's guaranteed to fail.
    """
    if resolved_root is None:
        return None
    try:
        app_resolved = app_dir.resolve()
    except OSError:
        return None
    if app_resolved == resolved_root:
        return resolved_root
    try:
        relative = app_resolved.relative_to(resolved_root)
    except ValueError:
        return None
    if str(raw_root).lower() != str(resolved_root).lower():
        return resolved_root
    return resolved_root / relative.parts[0]


def compute_temp_protected_child(app_dir: Path) -> Path | None:
    """The single top-level %TEMP% child that a %TEMP%-wiping action must
    never delete, because the running app lives inside it (or %TEMP% itself
    is redirected in a way that makes it unsafe to tell). See
    `_compute_protected_child` for the full explanation, including the two
    "refuse" sentinels.
    """
    return _compute_protected_child(app_dir, Path(_raw_temp_dir()), resolve_temp_root())


def compute_windir_temp_protected_child(app_dir: Path) -> Path | None:
    """Same as compute_temp_protected_child but rooted at %WINDIR%\\Temp -
    used by the system_temp cleanup action. %WINDIR%\\Temp needs admin
    rights to write to, so an app living there in practice is rare, but the
    protection shouldn't have a gap just because the case is unlikely.
    """
    windir = _windows_dir()
    if not windir:
        return None
    return _compute_protected_child(app_dir, Path(windir) / "Temp", resolve_windir_temp_root())


def _fallback_state_dirs() -> list[Path]:
    roots: list[Path] = []
    # %LOCALAPPDATA% first: Storage Sense and temp cleanups delete what is in
    # %TEMP%, and this folder holds the undo scripts and backups.
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        roots.append(Path(local_appdata))
    try:
        roots.append(Path(tempfile.gettempdir()))
    except OSError:
        # gettempdir() raises FileNotFoundError when none of its candidate
        # directories is usable - it must not end the search for a fallback.
        pass
    try:
        roots.append(Path.home())
    except (OSError, RuntimeError):
        pass
    return [root / "PortableFix" for root in roots]


def _is_usable_dir(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        # mkdir(exist_ok=True) succeeds on an existing read-only folder, so
        # actually write something before trusting it with logs/reports.
        with tempfile.TemporaryFile(dir=directory):
            pass
        return True
    except OSError:
        return False


_STATE_NAMES = ("Data", "Logs", "Reports", "Backups")


def _is_real_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink() and not path.is_junction()


def _has_state(folder: Path) -> bool:
    return any(os.path.lexists(folder / name) for name in _STATE_NAMES)


def _with_old_state(new: Path, move: bool) -> Path:
    """Where the state is once what 1.25 and older kept in %TEMP%\\PortableFix
    is taken over: `new`, or the old folder when it cannot be moved. One rename,
    so it is never half moved, and none to another volume. Mirrored, without the
    move, by old_state_dir in rust/pfx-app/src/state.rs.

    `move` only while holding the single-instance lock: another PortableFix, maybe
    an elevated one, can be using the old folder in place. One that runs without
    the lock (--visits) uses it in place too, and a move meanwhile can only make
    it fail to read or write its files there.

    An undo script verified before the move stays so: it is not edited, and the
    path in its registry hive comment is then the old one."""
    from .elevation import is_admin

    try:
        temp = Path(tempfile.gettempdir())
        old = temp / "PortableFix"
        # In a shared temp folder another user could have planted settings and undo scripts.
        private = temp.resolve().is_relative_to(Path.home().resolve())
        if old == new or not private or _has_state(new):
            return new
        found = [old / name for name in _STATE_NAMES if os.path.lexists(old / name)]
        if not found or not all(map(_is_real_dir, [old, *found])):
            return new
    except (OSError, RuntimeError):  # RuntimeError: no home folder
        return new
    # Never moved as administrator: a user picks both folders (the environment,
    # a junction), so could have a folder of their own put into Program Files.
    # A folder name ps_str has to encode cannot be replaced in the undo steps.
    plain = all(_undo_import(folder).startswith("reg import '") for folder in (old, new))
    if move and plain and not is_admin() and _is_real_dir(new):
        try:
            new.rmdir()  # only an empty one goes
            old.rename(new)
        except OSError:
            if _has_state(new):  # another start was faster
                return new
        else:
            _repoint_undo_steps(old, new)
            return new
    return old if _is_usable_dir(old) else new


def _undo_import(folder: Path) -> str:
    """How an undo step of 1.25 begins that imports a deleted registry entry's
    backup from below `folder`: the full path is in the step."""
    from .ops import ps_str

    return "reg import " + ps_str(f"{folder}\\")[:-1]


def _repoint_undo_steps(old: Path, new: Path) -> None:
    from .undo import _recorded_sha256

    before, after = _undo_import(old), _undo_import(new)
    # The second pair is the comment that names a registry hive backup.
    script = [(before, after), (f"\n#   {old}\\", f"\n#   {new}\\")]
    # A script with a recorded hash is left as it is, or it would no longer be
    # verified. 1.25 recorded none, and later ones import from %ProgramData%.
    files = [(path, script) for path in new.glob("Backups/*/undo.ps1")
             if _is_real_dir(path.parent) and _recorded_sha256(path.parent.name) is None]
    files.append((new / "Data" / "pending_batch.json", [tuple(json.dumps(s, ensure_ascii=False)[1:-1] for s in (before, after))]))
    for path, pairs in files:
        tmp = path.with_name(path.name + ".tmp")
        try:
            raw = b"" if path.is_symlink() else path.read_bytes()
            changed = raw
            for a, b in pairs:
                changed = changed.replace(a.encode("utf-8"), b.encode("utf-8"))
            if changed != raw:
                tmp.write_bytes(changed)
                os.replace(tmp, path)
        except OSError:
            pass  # that step then reports that it cannot find its backup, which is still there


def resolve_writable_base_dir(base_dir: Path, take_over: bool = False) -> tuple[Path, bool]:
    """take_over: move an old state folder here; only with the single-instance lock held."""
    probe = base_dir / ".write_test"
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
        probe.write_text("x", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return base_dir, False
    except OSError:
        pass
    # Several candidates: one dead or redirected folder on a broken machine
    # must not be a hard "Startup failed".
    candidates = _fallback_state_dirs()
    for fallback in candidates:
        if _is_usable_dir(fallback):
            return _with_old_state(fallback, take_over), True
    tried = ", ".join(str(c) for c in candidates) or "%LOCALAPPDATA%, %TEMP%"
    raise RuntimeError(
        f"Neither {base_dir} nor any fallback folder ({tried}) is writable. "
        "Check the LOCALAPPDATA and TEMP environment variables."
    )


def os_version_text() -> str:
    """The same text as platform.platform(), e.g. "Windows-11-10.0.26200-SP0",
    without its WMI query, which can crash the whole Python 3.12 process."""
    v = sys.getwindowsversion()
    if v.product_type == 1:
        release = "11" if v.build >= 22000 else "10"
    else:
        servers = ((26100, "2025Server"), (20348, "2022Server"), (17763, "2019Server"))
        release = next((name for build, name in servers if v.build >= build), "2016Server")
    return f"Windows-{release}-{v.major}.{v.minor}.{v.build}-SP{v.service_pack_major}"


def powershell_executable() -> str:
    """Windows PowerShell 5.1 by absolute path when it's where Windows always
    puts it, bare "powershell" (PATH lookup) otherwise. A broken/overwritten
    PATH is exactly the kind of machine this tool gets pointed at, and with
    a bare name every action - and the updater - failed with "not found"
    while powershell.exe sat in its usual place the whole time."""
    system32 = _system32_dir()
    if system32:
        candidate = os.path.join(system32, "WindowsPowerShell", "v1.0", "powershell.exe")
        if os.path.isfile(candidate):
            return candidate
    return "powershell"


def _system32_dir() -> str | None:
    """System32 from GetSystemDirectoryW. Not %SystemRoot%/%WINDIR% first:
    a per-user HKCU\\Environment value overrides those for the user's own
    processes, so a non-elevated process could point the tools this app
    runs elevated at its own folder (research K10). The environment is only
    the fallback off Windows."""
    if os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
        if 0 < length < len(buf):
            return buf.value
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    return os.path.join(system_root, "System32") if system_root else None


def _windows_dir() -> str | None:
    """The Windows folder from GetSystemWindowsDirectoryW, for the same
    reason as _system32_dir (research K10, S6 G5): %WINDIR% can be a
    per-user value. The environment is only the fallback off Windows."""
    if os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        length = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buf, len(buf))
        if 0 < length < len(buf):
            return buf.value
    return os.environ.get("WINDIR") or os.environ.get("SystemRoot")


def _program_files_dirs() -> list[str]:
    """Program Files (both views) from HKLM, which a standard user cannot
    change - not %ProgramFiles%, which comes from the user's environment."""
    if os.name != "nt":
        return []
    import winreg

    found = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            for name in ("ProgramFilesDir", "ProgramFilesDir (x86)"):
                try:
                    found.append(str(winreg.QueryValueEx(key, name)[0]))
                except OSError:
                    pass
    except OSError:
        pass
    return found


def is_protected_install(directory: Path) -> bool:
    """S6: True when directory is under Program Files, which a standard user
    cannot write. Unlike the updater's root list (updater._PROTECTED_ROOT_ENV_VARS)
    never ProgramData or the Windows folder - a standard user may write
    subfolders of both (Temp, Tasks, debug...) - and never the environment.
    Fails closed: anything unknown counts as user-writable."""
    try:
        resolved = str(Path(directory).resolve()).casefold()
    except OSError:
        return False
    for root in _program_files_dirs():
        root = root.rstrip("\\").casefold()
        if root and (resolved == root or resolved.startswith(root + "\\")):
            return True
    return False


# SYSTEM, Administrators, TrustedInstaller, and the owner aliases (the owner is checked).
_ADMIN_SIDS = {
    "S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464", "S-1-3-0", "S-1-3-4",
}
# Write/append data, write attributes, delete (child), change DACL/owner, GENERIC_WRITE/ALL.
# The same mask and SIDs as Get-PfWinget in ps_helpers.py.
_WRITE_MASK = 0x500D0156
_INHERIT_ONLY_ACE = 0x08
_ACCESS_DENIED_ACE_TYPES = (1, 10)
_ACCESS_ALLOWED_ACE_TYPES = (0, 9)


def admin_only(path: str) -> bool:
    """True when the ACL of path lets only administrators and Windows itself
    change it. Fails closed: False when the ACL cannot be read."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32")
    kernel32 = ctypes.WinDLL("kernel32")
    void_p = ctypes.c_void_p
    advapi32.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.POINTER(void_p)] * 5
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.GetAce.argtypes = [void_p, wintypes.DWORD, ctypes.POINTER(void_p)]
    advapi32.ConvertSidToStringSidW.argtypes = [void_p, ctypes.POINTER(void_p)]
    kernel32.LocalFree.argtypes = [void_p]

    def sid_text(sid) -> str:
        text = void_p()
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return ""
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel32.LocalFree(text)

    owner, dacl, descriptor = void_p(), void_p(), void_p()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    if advapi32.GetNamedSecurityInfoW(
        str(path), 1, 0x5, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(descriptor),
    ):
        return False
    try:
        # No DACL at all means everyone has full access.
        if not dacl.value or sid_text(owner) not in _ADMIN_SIDS:
            return False
        for index in range(ctypes.c_uint16.from_address(dacl.value + 4).value):  # ACL.AceCount
            ace = void_p()
            if not advapi32.GetAce(dacl, index, ctypes.byref(ace)):
                return False
            ace_type, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
            if flags & _INHERIT_ONLY_ACE or ace_type in _ACCESS_DENIED_ACE_TYPES:
                continue
            if ace_type not in _ACCESS_ALLOWED_ACE_TYPES:
                return False
            mask = wintypes.DWORD.from_address(ace.value + 4).value
            if mask & _WRITE_MASK and sid_text(void_p(ace.value + 8)) not in _ADMIN_SIDS:
                return False
        return True
    finally:
        kernel32.LocalFree(descriptor)


# Variables that make powershell.exe (.NET Framework), Windows, or this app's own
# libraries (Qt, pythonnet, OpenSSL) load other code. The same list as dropped_variable() in rust/pfx-core/src/exec.rs;
# PSModulePath is replaced below instead.
_CODE_LOADING_PREFIXES = (
    "COR_", "COMPLUS_", "DOTNET_", "CORECLR_", "APPDOMAIN_MANAGER_", "PYTHONNET_", "OPENSSL_",
    # Qt has many ways to name a plugin or DLL: everything but _KEPT_NAMES.
    "QT_", "QML", "QSG_",
)
_CODE_LOADING_NAMES = ("__COMPAT_LAYER", "PSEXECUTIONPOLICYPREFERENCE", "PSMODULEANALYSISCACHEPATH")
# Qt's scaling and platform choice load nothing.
_KEPT_NAMES = (
    "QT_QPA_PLATFORM", "QT_SCALE_FACTOR", "QT_SCALE_FACTOR_ROUNDING_POLICY", "QT_SCREEN_SCALE_FACTORS",
    "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_ENABLE_HIGHDPI_SCALING", "QT_FONT_DPI",
)


def loads_code(name: str) -> bool:
    # Any non-ASCII name too: Windows matches some to ASCII ones (U+0131 is an
    # I to it), and Python's upper() does not fold exactly as Windows does.
    upper = name.upper()
    if not name.isascii():
        return True
    if upper in _KEPT_NAMES:
        return False
    return upper.startswith(_CODE_LOADING_PREFIXES) or upper in _CODE_LOADING_NAMES


def drop_code_loading_variables() -> None:
    """Removes them from this process. From Windows' own block, which children
    inherit, not just from os.environ: that holds upper-cased copies of the names."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
    kernel32.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]
    kernel32.SetEnvironmentVariableW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    block = kernel32.GetEnvironmentStringsW()
    names, at = [], block
    try:
        while at and (entry := ctypes.wstring_at(at)):
            # "=C:=C:\folder" entries start with "=".
            names.append(entry[: entry.find("=", 1)])
            at += (len(entry) + 1) * ctypes.sizeof(ctypes.c_wchar)
    finally:
        if block:
            kernel32.FreeEnvironmentStringsW(block)
    for name in names:
        if loads_code(name):
            kernel32.SetEnvironmentVariableW(name, None)
    for name in [name for name in os.environ if loads_code(name)]:
        del os.environ[name]


CURRENT_VERSION_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
PROFILE_LIST_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
# Variable, HKLM key and value, and Windows' default below the system drive.
# The same list as MACHINE_FOLDERS in rust/pfx-core/src/exec.rs.
MACHINE_FOLDERS = (
    ("ProgramFiles", CURRENT_VERSION_KEY, "ProgramFilesDir", r"\Program Files"),
    ("ProgramFiles(x86)", CURRENT_VERSION_KEY, "ProgramFilesDir (x86)", r"\Program Files (x86)"),
    ("ProgramW6432", CURRENT_VERSION_KEY, "ProgramW6432Dir", r"\Program Files"),
    ("CommonProgramFiles", CURRENT_VERSION_KEY, "CommonFilesDir", r"\Program Files\Common Files"),
    ("CommonProgramFiles(x86)", CURRENT_VERSION_KEY, "CommonFilesDir (x86)", r"\Program Files (x86)\Common Files"),
    ("CommonProgramW6432", CURRENT_VERSION_KEY, "CommonW6432Dir", r"\Program Files\Common Files"),
    ("ProgramData", PROFILE_LIST_KEY, "ProgramData", r"\ProgramData"),
    ("ALLUSERSPROFILE", PROFILE_LIST_KEY, "ProgramData", r"\ProgramData"),
    ("PUBLIC", PROFILE_LIST_KEY, "Public", r"\Users\Public"),
)


def machine_folder(text: str, drive: str, default: str) -> str:
    """A MACHINE_FOLDERS value as a path. %SystemDrive% is expanded here, not
    from the environment, which is what must not be trusted."""
    variable = "%systemdrive%"
    if text.lower().startswith(variable):
        text = drive + text[len(variable):]
    return text if text and "%" not in text else drive + default


def _machine_folders(drive: str) -> dict[str, str]:
    import winreg

    folders = {}
    for name, key_name, value_name, default in MACHINE_FOLDERS:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, key_name, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                text = str(winreg.QueryValueEx(key, value_name)[0])
        except OSError:
            text = ""
        folders[name] = machine_folder(text, drive, default)
    return folders


def elevated_environment() -> dict[str, str]:
    """The variables an elevated process must not take from the user's own
    environment, because they decide which program or module a bare name
    starts, or name the folder actions start programs from (Office's own
    scripts in %ProgramFiles%) and keep backups in (%ProgramData%). PATH is
    the Windows folders only: winget, the one other program the catalog
    needs, is started by full path. {} off Windows.
    TEMP and TMP stay the user's: user_temp cleans %TEMP%."""
    system32, windows = _system32_dir(), _windows_dir()
    if os.name != "nt" or not system32 or not windows:
        return {}
    powershell_dir = os.path.join(system32, "WindowsPowerShell", "v1.0")
    # Not Documents\WindowsPowerShell\Modules, which PowerShell searches first:
    # a module there can replace any cmdlet. Windows' own folder leads, since
    # 5.1 puts Documents back when the value equals the machine-wide default.
    folders = _machine_folders(windows[:2])
    modules = [os.path.join(root, "Modules") for root in (
        powershell_dir, os.path.join(folders["ProgramFiles"], "WindowsPowerShell"),
    )]
    return {
        **folders, "SystemDrive": windows[:2],
        "PATH": os.pathsep.join(
            [system32, windows, os.path.join(system32, "Wbem"), powershell_dir, os.path.join(system32, "OpenSSH")]
        ),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC",
        "PSModulePath": os.pathsep.join(modules),
        "SystemRoot": windows, "windir": windows, "ComSpec": os.path.join(system32, "cmd.exe"),
    }


def system_tool(name: str) -> str:
    """Absolute path of a Windows tool in System32 ("ping" -> the full path
    of System32's ping.exe). Never a bare name: CreateProcess
    searches the exe's folder and the working directory (the stick's root)
    before System32, so a planted ping.exe there would run elevated. A tool
    missing from System32 fails to start (OSError) instead of being looked
    up anywhere else."""
    if not os.path.splitext(name)[1]:
        name += ".exe"
    return os.path.join(_system32_dir() or r"C:\Windows\System32", name)


def powershell_argv(*args: str) -> list[str]:
    """The one set of flags every PowerShell this app starts gets; pass
    "-Command", script or "-File", path."""
    return [powershell_executable(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *args]


def run_powershell(script: str, timeout: float) -> subprocess.CompletedProcess:
    """Runs a short inline script hidden, with no stdin, and returns its
    output decoded as UTF-8 (the script sets [Console]::OutputEncoding).
    Raises OSError / subprocess.TimeoutExpired like subprocess.run."""
    return run_bounded(
        powershell_argv("-Command", script),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


# After the process has ended, how long its output may still take to reach
# EOF. Longer means a child that inherited the pipe still holds it.
PIPE_DRAIN_SEC = 5


def _join_all(threads: list[threading.Thread]) -> None:
    # One PIPE_DRAIN_SEC for all of them, not one each.
    deadline = time.monotonic() + PIPE_DRAIN_SEC
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))


def run_bounded(args, *, timeout: float | None, capture_output: bool = False, canceller=None,
                **popen_kwargs) -> subprocess.CompletedProcess:
    """subprocess.run's drop-in for commands that may leave a child behind
    (research K3/K5). run() waits for the output pipes to close, so an
    uninstaller that re-launches itself from %TEMP% and exits kept it
    waiting forever - also after its timeout, when it kills only the
    direct child and drains again with no limit. Here the wait is for the
    PROCESS, the timeout ends the whole tree, and the pipes get at most
    PIPE_DRAIN_SEC after that. Raises OSError / TimeoutExpired like run().
    canceller: an executor.ProcessCanceller another thread may cancel() to
    end the tree early; the result is then whatever the killed tree left.
    Output is read as it arrives, so what came before a held pipe is kept;
    a captured stream is "" / b"", never None. result.pipe_held is True
    when a pipe had not reached EOF, so the output may be incomplete."""
    if capture_output:
        popen_kwargs["stdout"] = popen_kwargs["stderr"] = subprocess.PIPE
    process = subprocess.Popen(args, **popen_kwargs)
    if canceller is not None:
        canceller.attach(process)
    outputs: dict[str, list] = {}

    def drain(name, pipe):
        chunks = outputs[name] = []
        # Text pipes by line, binary ones by whatever one read returns: a
        # single read() would only return at EOF, i.e. never while held (C2-2).
        if isinstance(pipe, io.TextIOBase):
            read_one, end = pipe.readline, ""
        else:
            read_one, end = (lambda: getattr(pipe, "read1", pipe.read)(65536)), b""
        for chunk in iter(read_one, end):
            chunks.append(chunk)

    def joined(name, pipe):
        if pipe is None:
            return None
        return ("" if isinstance(pipe, io.TextIOBase) else b"").join(list(outputs.get(name, ())))

    # shortcut: a reader blocked on a pipe an orphan holds is left behind as
    # a daemon thread (with its handle) - fine for the few calls a run makes.
    readers = [
        threading.Thread(target=drain, args=(name, pipe), daemon=True)
        for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr)) if pipe is not None
    ]
    for reader in readers:
        reader.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(process)
        try:
            process.wait(timeout=PIPE_DRAIN_SEC)
        except subprocess.TimeoutExpired:
            pass
        _join_all(readers)
        raise subprocess.TimeoutExpired(
            args, timeout, joined("stdout", process.stdout), joined("stderr", process.stderr),
        ) from None
    finally:
        if canceller is not None:
            canceller.detach()
    _join_all(readers)
    result = subprocess.CompletedProcess(
        args, process.returncode, joined("stdout", process.stdout), joined("stderr", process.stderr),
    )
    result.pipe_held = any(reader.is_alive() for reader in readers)
    return result


def kill_process_tree(process: subprocess.Popen, timeout: float = 15) -> None:
    """Ends the process AND everything it started (DISM, sfc, chkdsk, a
    Defender scan, an installer winget launched...). Popen.kill() only ends
    the parent: the children keep running, keep the stdout pipe open and
    can collide with the next action. taskkill /T walks the tree while the
    parent is still alive, so it runs first; kill() is the fallback."""
    try:
        subprocess.run(
            [system_tool("taskkill"), "/F", "/T", "/PID", str(process.pid)],
            capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass

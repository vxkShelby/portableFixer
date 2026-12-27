import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from portablefix import paths
from portablefix.paths import (
    compute_temp_protected_child,
    compute_windir_temp_protected_child,
    get_base_dir,
    resolve_temp_root,
    resolve_windir_temp_root,
    resolve_writable_base_dir,
)


def test_get_base_dir_dev_mode():
    result = get_base_dir()
    assert result == Path(__file__).resolve().parent.parent


def test_get_base_dir_frozen_mode(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(Path("C:/USB/PortableFix/App/PortableFix.exe")))
    result = get_base_dir()
    assert result == Path("C:/USB/PortableFix")


def test_resolve_writable_base_dir_success(tmp_path):
    result, used_fallback = resolve_writable_base_dir(tmp_path)
    assert result == tmp_path
    assert used_fallback is False


def test_resolve_writable_base_dir_fallback(monkeypatch, tmp_path):
    def raise_oserror(self, *args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "write_text", raise_oserror)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    result, used_fallback = resolve_writable_base_dir(tmp_path)
    assert used_fallback is True
    # Not %TEMP%, although it is usable: temp cleanups would delete undo.ps1.
    assert result == tmp_path / "local" / "PortableFix"


def test_resolve_writable_base_dir_raises_actionable_error_when_temp_also_unwritable(monkeypatch, tmp_path):
    import pytest

    def raise_oserror(self, *args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "write_text", raise_oserror)
    monkeypatch.setattr(Path, "mkdir", raise_oserror)

    with pytest.raises(RuntimeError, match="TEMP"):
        resolve_writable_base_dir(tmp_path)


def test_compute_temp_protected_child_nested_ancestor(monkeypatch, tmp_path):
    # The app runs several levels deep under a wrapper folder (e.g. a
    # PyInstaller _MEI* extraction dir) that itself sits directly under
    # %TEMP% - the wrapper is the top-level child that must be protected,
    # not the app's own (deeper) folder.
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    wrapper_child = temp_root / "_MEI123456"
    app_dir = wrapper_child / "deep" / "nested" / "PortableFix"
    app_dir.mkdir(parents=True)

    assert compute_temp_protected_child(app_dir) == wrapper_child.resolve()


def test_compute_temp_protected_child_exact_top_level_match(monkeypatch, tmp_path):
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    app_dir = temp_root / "PortableFix"
    app_dir.mkdir()

    assert compute_temp_protected_child(app_dir) == app_dir.resolve()


def test_compute_temp_protected_child_unrelated_app_dir_returns_none(monkeypatch, tmp_path):
    # The overwhelmingly common case - app installed on a USB drive, Program
    # Files, etc. - nothing under %TEMP% to protect at all.
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    app_dir = tmp_path / "elsewhere" / "PortableFix"
    app_dir.mkdir(parents=True)

    assert compute_temp_protected_child(app_dir) is None


def test_compute_temp_protected_child_app_dir_is_temp_root_itself_returns_sentinel(monkeypatch, tmp_path):
    # Bizarre edge case: the app's own root IS %TEMP%. There's no single
    # safe child to protect, so the function signals "refuse" by returning
    # the temp root itself - callers detect this by comparing the result
    # against resolve_temp_root() and must skip running a %TEMP%-wiping
    # action entirely rather than pick an unsafe child.
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))

    result = compute_temp_protected_child(temp_root)

    assert result == resolve_temp_root()
    assert result == temp_root.resolve()


def test_compute_temp_protected_child_returns_none_when_app_dir_resolve_fails(monkeypatch, tmp_path):
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    app_dir = temp_root / "gone"
    original_resolve = Path.resolve

    def selective_raise(self, *args, **kwargs):
        if self == app_dir:
            raise OSError("cannot resolve")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", selective_raise)

    assert compute_temp_protected_child(app_dir) is None


def test_compute_temp_protected_child_handles_short_path_alias_via_resolve(monkeypatch, tmp_path):
    # Path.resolve() on Windows calls the OS to canonicalize an existing
    # path, which rewrites a short (8.3) path alias back to the real
    # long-form path - this is what rules out a %TEMP% short-path vs.
    # long-path mismatch as a false "unrelated" result. 8.3 name generation
    # is disabled by default on many modern NTFS volumes, so this test
    # skips itself when it can't fabricate a real alias to exercise.
    import pytest

    if not sys.platform.startswith("win"):
        pytest.skip("8.3 short-path aliasing is a Windows-only concern")
    import ctypes

    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    app_dir = temp_root / "SomeLongApplicationFolderName"
    app_dir.mkdir()

    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(app_dir), buf, 260)
    if n == 0 or buf.value == str(app_dir):
        pytest.skip("8.3 short names are disabled on this volume - no alias available to test")

    result = compute_temp_protected_child(Path(buf.value))

    assert result == app_dir.resolve()


def test_compute_temp_protected_child_refuses_when_temp_itself_is_a_junction(monkeypatch, tmp_path):
    # A real-world recurrence: %TEMP% redirected to another drive with
    # `mklink /J` (a common "move Temp off the SSD" tip). PowerShell's
    # Get-ChildItem "$env:TEMP" enumerates through the raw junction path, so
    # `.FullName` on children is always reported in unresolved
    # (junction-prefixed) form - it never matches a resolved comparison
    # target, regardless of how correct the comparison logic is. Refuse via
    # the same sentinel as the "app dir IS temp root" case rather than hand
    # back a protected child that's guaranteed to never match.
    import subprocess

    import pytest

    if not sys.platform.startswith("win"):
        pytest.skip("junctions are a Windows-only concern")

    real_temp = tmp_path / "RealTemp"
    real_temp.mkdir()
    junction_temp = tmp_path / "FakeTemp"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_temp), str(real_temp)],
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    monkeypatch.setenv("TEMP", str(junction_temp))
    app_dir = junction_temp / "AppFolder" / "bin"
    app_dir.mkdir(parents=True)

    result = compute_temp_protected_child(app_dir)

    assert result == resolve_temp_root()
    assert result == real_temp.resolve()


def test_compute_temp_protected_child_unaffected_when_temp_is_not_redirected(monkeypatch, tmp_path):
    # The common case: %TEMP% is a plain directory, not a reparse point -
    # raw and resolved forms match, so the junction-refusal check must never
    # trigger and normal protected-child computation proceeds as usual.
    temp_root = tmp_path / "faketemp"
    temp_root.mkdir()
    monkeypatch.setenv("TEMP", str(temp_root))
    app_dir = temp_root / "PortableFix"
    app_dir.mkdir()

    result = compute_temp_protected_child(app_dir)

    assert result == app_dir.resolve()
    assert result != resolve_temp_root()


def test_compute_temp_protected_child_ignores_tmpdir_uses_temp(monkeypatch, tmp_path):
    # tempfile.gettempdir() checks TMPDIR before TEMP, but the PowerShell
    # side reads $env:TEMP literally - if TMPDIR were ever set to a
    # different directory, reasoning about TMPDIR here while PowerShell
    # wipes the real TEMP would silently reopen this exact bug class.
    real_temp = tmp_path / "realtemp"
    real_temp.mkdir()
    decoy_tmpdir = tmp_path / "decoy_tmpdir"
    decoy_tmpdir.mkdir()
    monkeypatch.setenv("TEMP", str(real_temp))
    monkeypatch.setenv("TMPDIR", str(decoy_tmpdir))
    app_dir = real_temp / "PortableFix"
    app_dir.mkdir()

    assert compute_temp_protected_child(app_dir) == app_dir.resolve()
    assert resolve_temp_root() == real_temp.resolve()


def test_compute_windir_temp_protected_child_nested_ancestor(monkeypatch, tmp_path):
    windir_root = tmp_path / "fakewindir"
    (windir_root / "Temp").mkdir(parents=True)
    monkeypatch.setattr(paths, "_windows_dir", lambda: str(windir_root))
    app_dir = windir_root / "Temp" / "PortableFix"
    app_dir.mkdir()

    assert compute_windir_temp_protected_child(app_dir) == app_dir.resolve()


def test_compute_windir_temp_protected_child_unrelated_app_dir_returns_none(monkeypatch, tmp_path):
    windir_root = tmp_path / "fakewindir"
    (windir_root / "Temp").mkdir(parents=True)
    monkeypatch.setattr(paths, "_windows_dir", lambda: str(windir_root))
    app_dir = tmp_path / "elsewhere" / "PortableFix"
    app_dir.mkdir(parents=True)

    assert compute_windir_temp_protected_child(app_dir) is None


def test_compute_windir_temp_protected_child_app_dir_is_root_itself_returns_sentinel(monkeypatch, tmp_path):
    windir_root = tmp_path / "fakewindir"
    windir_temp = windir_root / "Temp"
    windir_temp.mkdir(parents=True)
    monkeypatch.setattr(paths, "_windows_dir", lambda: str(windir_root))

    result = compute_windir_temp_protected_child(windir_temp)

    assert result == resolve_windir_temp_root()
    assert result == windir_temp.resolve()


def test_compute_windir_temp_protected_child_missing_windir_env_returns_none(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "_windows_dir", lambda: None)

    assert compute_windir_temp_protected_child(tmp_path) is None


def _usb_unwritable(monkeypatch, usb_dir):
    real_write_text = Path.write_text

    def write_text(self, *args, **kwargs):
        if self.parent == usb_dir:
            raise OSError("read-only USB")
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)


def test_resolve_writable_base_dir_survives_gettempdir_itself_failing(monkeypatch, tmp_path):
    # tempfile.gettempdir() raises FileNotFoundError when no temp dir is
    # usable at all; it used to escape as a bare "Startup failed".
    import portablefix.paths as paths_module

    usb = tmp_path / "usb"
    usb.mkdir()
    _usb_unwritable(monkeypatch, usb)

    def no_temp():
        raise FileNotFoundError("No usable temporary directory found")

    monkeypatch.setattr(paths_module.tempfile, "gettempdir", no_temp)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    result, used_fallback = resolve_writable_base_dir(usb)

    assert used_fallback is True
    assert result == tmp_path / "local" / "PortableFix"


def test_resolve_writable_base_dir_moves_on_when_the_first_fallback_is_unusable(monkeypatch, tmp_path):
    # A LOCALAPPDATA pointing somewhere dead (here: at a file, so nothing can
    # be created under it) must fall through to the next candidate instead of
    # ending startup.
    import portablefix.paths as paths_module

    usb = tmp_path / "usb"
    usb.mkdir()
    _usb_unwritable(monkeypatch, usb)
    dead_local = tmp_path / "dead_local"
    dead_local.write_text("not a directory")
    monkeypatch.setenv("LOCALAPPDATA", str(dead_local))
    monkeypatch.setattr(paths_module.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))

    result, used_fallback = resolve_writable_base_dir(usb)

    assert used_fallback is True
    assert result == tmp_path / "temp" / "PortableFix"


def test_onefile_build_does_not_bundle_modules_or_data():
    # research-app-performance.md 2.1: Modules/ and Data/ are read from the
    # drive next to App/ (get_base_dir), never from the onefile bundle, so
    # embedding them only cost an extraction to %TEMP% on every launch.
    import re

    root = Path(__file__).resolve().parent.parent
    spec = (root / "scripts" / "PortableFix.spec").read_text(encoding="utf-8")
    datas = re.search(r"^\s*datas=\[(.*)\],\s*$", spec, re.M)
    assert datas  # the pattern still matches the spec's syntax
    assert "Modules" not in datas.group(1) and "Data" not in datas.group(1)
    assert "portablefix.ico" in datas.group(1)
    # If anything ever starts reading from the bundle, this must change too.
    # The updater only scrubs the bundle's traces out of the environment it
    # hands to the swap and the relaunched exe - it never reads from it.
    sources = list((root / "portablefix").rglob("*.py")) + [root / "main.py"]
    # paths.app_icon_path (research G32) is the one reader: the icon, the only
    # file bundled, is parsed from inside the exe rather than the drive.
    scrubbers = {"update_swap.py", "update_swap_script.py", "paths.py"}
    assert [p for p in sources if p.name not in scrubbers and "_MEIPASS" in p.read_text(encoding="utf-8")] == []
    assert (root / "portablefix" / "paths.py").read_text(encoding="utf-8").count("_MEIPASS") == 1


@pytest.mark.parametrize("product_type, build, text", [
    (1, 26200, "Windows-11-10.0.26200-SP0"),
    (1, 22000, "Windows-11-10.0.22000-SP0"),
    (1, 19045, "Windows-10-10.0.19045-SP0"),
    (3, 26100, "Windows-2025Server-10.0.26100-SP0"),
    (3, 20348, "Windows-2022Server-10.0.20348-SP0"),
    (3, 17763, "Windows-2019Server-10.0.17763-SP0"),
    (2, 14393, "Windows-2016Server-10.0.14393-SP0"),
])
def test_os_version_text_reads_like_platform_platform(monkeypatch, product_type, build, text):
    from types import SimpleNamespace

    from portablefix import paths

    monkeypatch.setattr(paths.sys, "getwindowsversion", lambda: SimpleNamespace(
        major=10, minor=0, build=build, product_type=product_type, service_pack_major=0), raising=False)
    assert paths.os_version_text() == text


def test_nothing_in_the_app_asks_the_platform_module():
    # Its first call queries WMI, which once crashed the whole process.
    root = Path(__file__).resolve().parent.parent
    sources = [root / "main.py", *(root / "portablefix").rglob("*.py")]
    assert [p.name for p in sources if "import platform" in p.read_text(encoding="utf-8")] == []


def test_system_tool_is_always_an_absolute_system32_path(tmp_path, monkeypatch):
    # Research S1: a bare name is looked up in the working directory (the
    # stick's root) before System32 - even when the tool is missing there.
    from portablefix import paths
    from portablefix.paths import system_tool

    monkeypatch.setattr(paths, "_system32_dir", lambda: str(tmp_path / "System32"))
    assert system_tool("ping") == str(tmp_path / "System32" / "ping.exe")
    assert system_tool("taskkill.exe") == str(tmp_path / "System32" / "taskkill.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="GetSystemDirectoryW")
def test_system32_ignores_a_spoofed_systemroot(tmp_path, monkeypatch):
    # Research K10: a per-user HKCU\Environment windir/SystemRoot must not
    # move the tools this app runs elevated.
    from portablefix import paths

    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setenv("WINDIR", str(tmp_path))
    assert paths.system_tool("reg").lower().endswith(r"\system32\reg.exe")
    assert not paths.system_tool("reg").startswith(str(tmp_path))


@pytest.mark.skipif(sys.platform != "win32", reason="GetSystemWindowsDirectoryW / HKLM")
def test_is_protected_install_ignores_a_spoofed_environment(tmp_path, monkeypatch):
    # S6 (G5): Program Files and Windows come from HKLM and the API; a
    # per-user value of the environment must not make the stick "protected".
    import os

    program_files = paths._program_files_dirs()[0]
    local_appdata = os.environ["LOCALAPPDATA"]
    program_data = os.environ["ProgramData"]  # a standard user may create folders there
    for name in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramData"):
        monkeypatch.setenv(name, str(tmp_path))
    assert paths.is_protected_install(Path(program_files) / "PortableFix")
    assert not paths.is_protected_install(Path(paths._windows_dir()) / "Temp")  # users can write there
    assert not paths.is_protected_install(Path(local_appdata) / "Programs" / "PortableFix")
    assert not paths.is_protected_install(tmp_path)
    assert not paths.is_protected_install(Path(program_data) / "PortableFix")
    assert not paths.is_protected_install(Path(tmp_path.anchor))
    assert paths.resolve_windir_temp_root() != (tmp_path / "Temp").resolve()


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _kill_pid(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pipe inheritance")
def test_run_bounded_returns_when_the_process_ends_although_a_child_keeps_the_pipe(tmp_path):
    # Research K3/K5: an uninstaller that relaunches itself from %TEMP% and
    # exits; the copy inherited stdout. subprocess.run waited for the pipe.
    from portablefix.paths import run_bounded

    pid_file = tmp_path / "orphan.pid"
    code = (
        "import subprocess, sys; "
        "print('table before exit', flush=True); "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], stdout=sys.stdout); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid))"
    )
    started = time.monotonic()
    try:
        result = run_bounded(_py(code), timeout=60, capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert result.returncode == 0
        # C2-2: what came before the held pipe is kept, and flagged as maybe cut short.
        assert "table before exit" in result.stdout and result.pipe_held
        # Well short of the orphan's 120 s (slack for a loaded machine).
        assert time.monotonic() - started < 60
    finally:
        if pid_file.exists():
            _kill_pid(int(pid_file.read_text()))


def test_run_bounded_timeout_kills_and_raises():
    from portablefix.paths import run_bounded

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded(_py("import time; time.sleep(60)"), timeout=1, capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert time.monotonic() - started < 30


def test_run_bounded_returns_output_like_run():
    from portablefix.paths import run_bounded

    result = run_bounded(_py("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"),
                         timeout=60, capture_output=True, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (3, "out", "err")
    assert result.pipe_held is False
    # Binary mode, nothing printed: b"", never None (C2-2).
    silent = run_bounded(_py("pass"), timeout=60, capture_output=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert (silent.stdout, silent.stderr) == (b"", b"")


def test_every_powershell_gets_the_same_flags(monkeypatch):
    from portablefix import paths

    monkeypatch.setattr(paths, "powershell_executable", lambda: "ps.exe")
    assert paths.powershell_argv("-Command", "x") == [
        "ps.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "x",
    ]


def test_no_bare_name_system_tool_launches_in_the_package():
    # Research S1: every argv[0] literal in a subprocess call must be a
    # resolved path, never a bare "ping"/"reg"/"taskkill"/... string.
    import re

    root = Path(__file__).resolve().parent.parent / "portablefix"
    pattern = re.compile(r"subprocess\.(?:Popen|run|check_output|call)\(\s*\[\s*[\"']")
    hits = [p.name for p in root.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert hits == []


def test_run_bounded_canceller_ends_the_process_early():
    import threading

    from portablefix.executor import ProcessCanceller
    from portablefix.paths import run_bounded

    canceller = ProcessCanceller()
    threading.Timer(0.5, canceller.cancel).start()
    started = time.monotonic()
    result = run_bounded(_py("import time; time.sleep(60)"), timeout=60,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), canceller=canceller)
    assert time.monotonic() - started < 30 and result.returncode != 0


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_admin_only_reads_the_acl(tmp_path):
    system32 = paths._system32_dir()
    assert paths.admin_only(system32) and paths.admin_only(os.path.join(system32, "cmd.exe"))
    assert not paths.admin_only(tmp_path / "missing")
    # An administrators-only folder, then one more right for ordinary users.
    folder = tmp_path / "locked"
    folder.mkdir()
    icacls = paths.system_tool("icacls")
    subprocess.run([icacls, str(folder), "/inheritance:r", "/grant", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX"],
                   check=True, capture_output=True)
    if subprocess.run([icacls, str(folder), "/setowner", "*S-1-5-32-544"], capture_output=True).returncode:
        pytest.skip("setting the owner needs administrator rights")
    assert paths.admin_only(folder)
    subprocess.run([icacls, str(folder), "/grant", "*S-1-5-32-545:(W)"], check=True, capture_output=True)
    assert not paths.admin_only(folder)


@pytest.mark.skipif(os.name != "nt", reason="Windows PATH")
def test_elevated_environment_names_only_folders_administrators_control():
    env = paths.elevated_environment()
    assert env["PATH"].split(os.pathsep)[0] == paths._system32_dir()
    for folder in (env["PATH"] + os.pathsep + env["PSModulePath"]).split(os.pathsep):
        assert paths.admin_only(folder) or not os.path.exists(folder), folder
    # What Windows PowerShell 5.1 makes of it: no Documents folder put back.
    out = subprocess.run(
        paths.powershell_argv("-Command", "$env:PSModulePath"), env={**os.environ, **env},
        capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
    ).stdout.strip()
    assert out == env["PSModulePath"]
    assert os.path.expanduser("~").casefold() not in out.casefold()


@pytest.mark.skipif(os.name != "nt", reason="Windows environment")
def test_no_code_loading_variable_reaches_a_child_also_under_a_look_alike_name():
    # In a process of its own: it changes that process's environment.
    script = (
        "import ctypes, subprocess\n"
        "from portablefix import elevation, paths\n"
        "for n in ('Cor_Profiler', 'COR_PROF\\u0131LER_PATH', 'P\\u017fModulePath', '\\u010cAS', 'complus_x', 'PF_KEPT'):\n"
        "    ctypes.windll.kernel32.SetEnvironmentVariableW(n, 'x')\n"
        "elevation.is_admin = lambda: True\n"
        "elevation.harden_environment()\n"
        "subprocess.run(paths.powershell_argv('-Command', "
        "'(Get-ChildItem env: | ForEach-Object { [int[]][char[]]$_.Name -join [char]46 }) -join [char]32'))\n"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parent.parent,
                            capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    names = {"".join(chr(int(c)) for c in name.split(".")) for name in result.stdout.split()}
    assert "PF_KEPT" in names, result.stderr
    # powershell.exe sets this one itself, from -ExecutionPolicy Bypass.
    assert not [name for name in names - {"PSExecutionPolicyPreference"} if paths.loads_code(name)]


def test_rust_and_python_drop_the_same_variables():
    source = (Path(__file__).resolve().parent.parent / "rust/pfx-core/src/exec.rs").read_text(encoding="utf-8")
    body = source.split("fn dropped_variable(", 1)[1].split("\n}", 1)[0]
    # Python replaces PSModulePath instead of dropping it.
    assert set(re.findall(r'"([A-Z0-9_]+)"', body)) - {"PSMODULEPATH"} == {
        *paths._CODE_LOADING_PREFIXES, *paths._CODE_LOADING_NAMES, *paths._KEPT_NAMES,
    }
    assert "!name.is_ascii()" in body and paths.loads_code("COR_PROF\u0131LER")
    if os.name == "nt":
        assert f'"{paths.elevated_environment()["PATHEXT"]}"' in source


def test_rust_and_python_set_the_same_machine_folders():
    source = (Path(__file__).resolve().parent.parent / "rust/pfx-core/src/exec.rs").read_text(encoding="utf-8")
    body = source.split("const MACHINE_FOLDERS", 1)[1].split("\n];", 1)[0]
    rows = re.findall(r'\("(.+?)", (\w+), "(.+?)", r"(.+?)"\),\n', body + "\n")
    keys = dict(re.findall(r'const (\w+_KEY): &str = r"(.+?)";', source))
    assert tuple((name, keys[key], value, default) for name, key, value, default in rows) == paths.MACHINE_FOLDERS


@pytest.mark.parametrize(("text", "folder"), [
    (r"%systemdrive%\ProgramData", r"D:\ProgramData"), (r"E:\Data", r"E:\Data"), ("", r"D:\Default"), (r"%TEMP%\x", r"D:\Default"),
])
def test_a_machine_folder_never_comes_from_the_environment(text, folder):
    assert paths.machine_folder(text, "D:", r"\Default") == folder


@pytest.mark.skipif(os.name != "nt", reason="Windows environment")
def test_a_hardened_child_ignores_the_users_own_machine_folders(tmp_path):
    names = [*(row[0] for row in paths.MACHINE_FOLDERS), "SystemDrive"]
    # In a process of its own: it changes that process's environment.
    script = (
        "import subprocess, sys\n"
        "from portablefix import elevation, paths\n"
        "elevation.is_admin = lambda: sys.argv[1] == 'admin'\n"
        "elevation.harden_environment()\n"
        "subprocess.run(paths.powershell_argv('-Command', "
        "'foreach ($n in ' + sys.argv[2] + ') { [Environment]::GetEnvironmentVariable($n) }'))\n"
    )
    planted = {**os.environ, **{name.upper(): str(tmp_path) for name in names}}

    def folders(who):
        return subprocess.run(
            [sys.executable, "-c", script, who, ", ".join(f"'{name}'" for name in names)], env=planted,
            cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout.splitlines()

    assert folders("user") == [str(tmp_path)] * len(names)
    safe = paths.elevated_environment()
    assert folders("admin") == [safe[name] for name in names]
    for name in names[:7]:  # not PUBLIC, not the drive
        assert os.path.isdir(safe[name]), name


@pytest.mark.skipif(os.name != "nt", reason="Windows PATH")
def test_a_planted_tool_and_module_do_not_run_in_a_hardened_child(tmp_path):
    (tmp_path / "winget.cmd").write_text("@echo PLANTED\n", encoding="ascii")
    dirty = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "PSModulePath": str(tmp_path / "Modules")}
    module = tmp_path / "Modules" / "Planted"
    module.mkdir(parents=True)
    (module / "Planted.psm1").write_text("function Get-PfPlanted { 'PLANTED' }", encoding="ascii")
    script = "$n = @(Get-Command winget.cmd, Get-PfPlanted -EA SilentlyContinue).Count; 'found ' + $n"

    def run(env):
        return subprocess.run(paths.powershell_argv("-Command", script), env=env, capture_output=True, text=True, timeout=60,
                              creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()

    assert run(dirty) == "found 2"
    assert run({**dirty, **paths.elevated_environment()}) == "found 0"


_real_with_old_state = paths._with_old_state  # conftest.py replaces it in every test


@pytest.fixture
def old_and_new(tmp_path, monkeypatch):
    """What 1.25 left in %TEMP%\\PortableFix, and the empty new folder. The app's own is not writable."""
    from portablefix import elevation

    monkeypatch.setattr(paths, "_with_old_state", _real_with_old_state)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)  # CI runs elevated
    # An apostrophe, as in a user called O'Neil: doubled in the undo steps.
    monkeypatch.setattr(paths.tempfile, "gettempdir", lambda: str(tmp_path / "O'N" / "Temp"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "O'N"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "O'N")
    (tmp_path / "file").write_text("x")
    old, new = tmp_path / "O'N" / "Temp" / "PortableFix", tmp_path / "O'N" / "PortableFix"
    for name in ("Data/settings.json", "Reports/r.html", "Backups/run1/undo.ps1"):
        (old / name).parent.mkdir(parents=True, exist_ok=True)
        (old / name).write_text(name)

    def resolve():
        folder, fallback = resolve_writable_base_dir(tmp_path / "file" / "app", take_over=True)
        assert fallback
        return folder

    return old, new, resolve


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


def test_the_state_of_1_25_is_moved_once(old_and_new):
    old, new, resolve = old_and_new
    before = _files(old)
    assert resolve() == new and _files(new) == before and not old.exists()
    (old / "Data").mkdir(parents=True)
    (old / "Data" / "settings.json").write_text("later")
    assert resolve() == new and _files(new) == before and _files(old) == {"Data/settings.json": "later"}


def test_moved_undo_steps_find_their_registry_backup(old_and_new):
    import json

    from portablefix import undo
    from portablefix.ops import ps_str

    old, new, resolve = old_and_new

    def step(root):
        return "reg import " + ps_str(str(root / "Backups" / "run1" / "uninstall_x.reg"))

    (old / "Backups" / "run1" / "undo.ps1").write_text("\ufeff" + step(old), encoding="utf-8")
    hives = "\n#   {}\\Backups\\run1\\hives-1  (SOFTWARE.hiv, SYSTEM.hiv)\n"
    (old / "Backups" / "run2").mkdir()
    (old / "Backups" / "run2" / "undo.ps1").write_text(hives.format(old), encoding="utf-8")
    (old / "Backups" / "run3").mkdir()
    (old / "Backups" / "run3" / "undo.ps1").write_text(hives.format(old), encoding="utf-8")
    undo._record_sha256("run3", "ab" * 32)  # verified: must stay byte for byte
    (old / "Data" / "pending_batch.json").write_text(json.dumps({"undo_steps": [step(old)]}), encoding="utf-8")
    assert resolve() == new
    assert (new / "Backups" / "run1" / "undo.ps1").read_text(encoding="utf-8") == "\ufeff" + step(new)
    assert (new / "Backups" / "run2" / "undo.ps1").read_text(encoding="utf-8") == hives.format(new)
    assert (new / "Backups" / "run3" / "undo.ps1").read_text(encoding="utf-8") == hives.format(old)
    assert json.loads((new / "Data" / "pending_batch.json").read_text(encoding="utf-8")) == {"undo_steps": [step(new)]}


@pytest.mark.parametrize("why", ["administrator", "file in the new folder", "file held open", "quote in the name"])
def test_an_old_state_that_cannot_be_moved_stays_in_use(old_and_new, monkeypatch, why):
    from portablefix import elevation, ops

    old, new, resolve = old_and_new
    before = _files(old)
    new.mkdir()
    held = None
    if why == "administrator":
        monkeypatch.setattr(elevation, "is_admin", lambda: True)
    elif why == "file in the new folder":
        (new / "other.txt").write_text("x")
    elif why == "file held open":
        if os.name != "nt":
            pytest.skip("Windows file locking")
        held = open(old / "Data" / "settings.json")
    else:
        monkeypatch.setattr(ops, "_PS_QUOTE_LIKE", ops._PS_QUOTE_LIKE + "N")
    try:
        assert resolve() == old
    finally:
        if held:
            held.close()
    assert _files(old) == before


@pytest.mark.parametrize("linked", ["folder", "Logs", "new"])
def test_the_old_state_is_never_taken_through_a_link(old_and_new, tmp_path, linked):
    if os.name != "nt":
        pytest.skip("junctions")
    old, new, resolve = old_and_new
    outside = tmp_path / "outside"
    (outside / "Data").mkdir(parents=True)
    if linked == "folder":
        old.rename(tmp_path / "away")
    link = {"folder": old, "Logs": old / "Logs", "new": new}[linked]
    if linked == "new":
        (outside / "Data").rmdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    assert resolve() == (old if linked == "new" else new)
    assert link.is_junction() and outside.is_dir()


@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize("home", ["other", "O'N/Tem", None])
def test_a_state_in_a_temp_folder_outside_the_profile_is_not_used(old_and_new, monkeypatch, tmp_path, home, admin):
    # Shared by every user (C:\\Temp, the Windows Temp): anyone could have planted it.
    from portablefix import elevation

    old, new, resolve = old_and_new
    before = _files(old)
    monkeypatch.setattr(elevation, "is_admin", lambda: admin)

    def get_home():
        if home is None:
            raise RuntimeError("Could not determine home directory.")
        return tmp_path / home

    monkeypatch.setattr(Path, "home", get_home)
    assert resolve() == new and _files(new) == {} and _files(old) == before


def test_a_temp_folder_that_leads_out_of_the_profile_is_not_private(old_and_new, monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("junctions")
    old, new, resolve = old_and_new
    old.parent.rename(tmp_path / "shared")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(old.parent), str(tmp_path / "shared")], check=True,
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    assert resolve() == new and _files(new) == {}


def test_the_temp_cleanup_spares_an_old_state_still_in_temp(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from portablefix import action_service

    temp = Path(os.path.realpath(tmp_path)) / "Temp"
    temp.mkdir()
    monkeypatch.setenv("TEMP", str(temp))
    action = SimpleNamespace(id="user_temp")
    assert action_service.temp_protection(action, tmp_path / "app") == (None, None)
    (temp / "PortableFix" / "Backups").mkdir(parents=True)
    assert action_service.temp_protection(action, tmp_path / "app") == (temp / "PortableFix", None)


def test_without_the_lock_the_old_state_is_used_where_it_is(old_and_new, tmp_path):
    old, new, _ = old_and_new
    before = _files(old)
    assert resolve_writable_base_dir(tmp_path / "file" / "app") == (old, True)
    assert _files(old) == before


@pytest.mark.parametrize("arg, locked, moved", [("--visits", True, False), ("--list-actions", False, False), ("--list-actions", True, True)])
def test_the_command_line_moves_the_old_state_only_with_the_lock(old_and_new, monkeypatch, tmp_path, arg, locked, moved):
    import main
    from portablefix import cli

    old, new, _ = old_and_new
    monkeypatch.setattr(sys, "argv", ["PortableFix.exe", arg])
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(main, "get_base_dir", lambda: tmp_path / "file" / "app")
    monkeypatch.setattr(main, "_attach_parent_console", lambda: None)
    monkeypatch.setattr(main.update_swap, "update_mutex_present", lambda: False)
    monkeypatch.setattr(main, "_acquire_single_instance_lock", lambda: locked)
    monkeypatch.setattr(main, "_single_instance_handle", 1)
    monkeypatch.setattr(main.updater, "recover_interrupted_swap", lambda folder: [])
    monkeypatch.setattr(cli, "forward", lambda argv, before_start=None: None)
    monkeypatch.setattr(cli, "run", lambda argv, deps=None: 0)
    assert main._main_cli() == 0
    assert (new / "Data").is_dir() == moved and old.exists() != moved


def test_a_redirected_temp_cleanup_names_the_old_state(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("junctions")
    from types import SimpleNamespace

    from portablefix import action_service

    (tmp_path / "real" / "PortableFix" / "Backups").mkdir(parents=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "Temp"), str(tmp_path / "real")], check=True,
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    monkeypatch.setenv("TEMP", str(tmp_path / "Temp"))
    action = SimpleNamespace(id="user_temp")
    assert action_service.temp_protection(action, tmp_path / "app") == (None, "user_temp_blocked_old_state")
    app = tmp_path / "real" / "Stick"
    assert action_service.temp_protection(action, app) == (None, "user_temp_blocked_app_is_temp_root")


@pytest.mark.parametrize("name", [
    "PYTHONNET_PYDLL", "pythonnet_runtime", "OPENSSL_CONF", "OPENSSL_MODULES",
    "QT_QPA_PLATFORM_PLUGIN_PATH", "Qt_Plugin_Path", "QML2_IMPORT_PATH", "QT_OPENGL_DLL",
    "QT_WIDGETS_RHI_BACKEND", "QSG_RHI_BACKEND",
])
def test_variables_that_load_code_into_the_app_itself_are_dropped(name):
    assert paths.loads_code(name)


@pytest.mark.parametrize("name", ["QT_QPA_PLATFORM", "QT_SCALE_FACTOR", "QT_FONT_DPI", "PYTHONUTF8", "SSLKEY"])
def test_harmless_neighbours_of_those_names_are_kept(name):
    assert not paths.loads_code(name)

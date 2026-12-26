import ctypes
import os

import pytest

from portablefix import elevation
from portablefix.elevation import is_admin, relaunch_as_admin
from signing_keys import VERSION_LINE


@pytest.fixture(autouse=True)
def _no_leaked_onefile_reset(monkeypatch):
    # A successful relaunch_as_admin keeps PYINSTALLER_RESET_ENVIRONMENT set
    # (the app quits right after). Set, then deleted, so monkeypatch records
    # it and removes it again at teardown - delenv alone records nothing
    # for a variable that is not there.
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "x")
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT")


def test_is_admin_returns_bool():
    assert isinstance(is_admin(), bool)


def test_relaunch_as_admin_calls_shell_execute(monkeypatch):
    calls = []

    def fake_shell_execute(hwnd, verb, executable, params, directory, show_cmd):
        calls.append((verb, executable, params))
        return 42

    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", fake_shell_execute)
    result = relaunch_as_admin("C:/USB/PortableFix/App/PortableFix.exe", ["--flag", "value"])
    assert len(calls) == 1
    verb, executable, params = calls[0]
    assert verb == "runas"
    assert executable == "C:/USB/PortableFix/App/PortableFix.exe"
    assert params == "--flag value"
    assert result == 42


def test_relaunch_as_admin_quotes_args_containing_spaces(monkeypatch):
    calls = []

    def fake_shell_execute(hwnd, verb, executable, params, directory, show_cmd):
        calls.append(params)
        return 42

    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", fake_shell_execute)
    relaunch_as_admin("C:/Python/python.exe", ["C:\\USB Fixer\\main.py"])
    assert calls[0] == '"C:\\USB Fixer\\main.py"'


def test_relaunch_as_admin_passes_wait_pids_and_resets_the_onefile_environment(monkeypatch):
    calls = []

    def fake_shell_execute(hwnd, verb, executable, params, directory, show_cmd):
        calls.append((params, os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")))
        return 42

    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", fake_shell_execute)
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)

    relaunch_as_admin("C:/USB/PortableFix/App/PortableFix.exe", [], wait_pids=[1234, 99])

    assert calls == [("--wait-pid 1234 --wait-pid 99", "1")]


def test_relaunch_as_admin_restores_the_environment_when_cancelled(monkeypatch):
    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW", lambda *a: 5)
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)

    assert relaunch_as_admin("C:/x.exe", ["a"], wait_pids=[1]) == 5
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


def _signed_release(base):
    """App/ and Modules/ with a Data/SHA256SUMS signed as a release build signs it."""
    import hashlib

    from signing_keys import sign_for_tests

    (base / "App").mkdir(exist_ok=True)
    (base / "App" / "PortableFix.exe").write_bytes(b"exe")
    (base / "Modules" / "m01").mkdir(parents=True)
    (base / "Modules" / "m01" / "actions.yaml").write_bytes(b"module_id: m01\n")
    lines = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(base).as_posix()}\n"
        for p in sorted(base.rglob("*")) if p.is_file()
    )
    (base / "Data").mkdir()
    (base / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(VERSION_LINE + lines.encode()))


def test_elevation_blockers_from_source_is_empty(tmp_path, monkeypatch):
    import sys

    from portablefix.elevation import elevation_blockers

    monkeypatch.delattr(sys, "frozen", raising=False)
    (tmp_path / "App").mkdir()
    (tmp_path / "App" / "PortableFix.exe").write_bytes(b"no manifest at all")
    assert elevation_blockers(tmp_path) == []


def test_elevation_blockers_frozen_finds_a_changed_exe_and_a_missing_signature(tmp_path, monkeypatch):
    # S6: a clean stick elevates; a changed App/ file or an unsigned
    # manifest keeps "Restart as administrator" from running it.
    import sys

    from portablefix.elevation import elevation_blockers

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _signed_release(tmp_path)
    assert elevation_blockers(tmp_path) == []

    (tmp_path / "App" / "PortableFix.exe").write_bytes(b"planted")
    assert elevation_blockers(tmp_path) == ["App/PortableFix.exe"]

    sums = tmp_path / "Data" / "SHA256SUMS"
    from portablefix import signing

    sums.write_bytes(signing._split(sums.read_bytes())[0])  # the same list, signature line dropped
    assert elevation_blockers(tmp_path) == ["Data/SHA256SUMS"]


def test_elevation_blockers_frozen_finds_a_planted_junction(tmp_path, monkeypatch):
    import subprocess
    import sys

    from portablefix.elevation import elevation_blockers

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    _signed_release(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    link = tmp_path / "Modules" / "m99"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "elsewhere")],
        capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        pytest.skip("mklink /J not available in this environment")
    assert elevation_blockers(tmp_path) == ["Modules/m99"]


def test_must_verify_elevated_only_for_a_frozen_elevated_unprotected_install(tmp_path, monkeypatch):
    import sys

    from portablefix import elevation, paths

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    monkeypatch.setattr(paths, "is_protected_install", lambda d: False)
    assert elevation.must_verify_elevated(tmp_path) is True
    monkeypatch.setattr(paths, "is_protected_install", lambda d: True)
    assert elevation.must_verify_elevated(tmp_path) is False
    monkeypatch.setattr(paths, "is_protected_install", lambda d: False)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)
    assert elevation.must_verify_elevated(tmp_path) is False
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    monkeypatch.delattr(sys, "frozen")
    assert elevation.must_verify_elevated(tmp_path) is False


def test_harden_environment_changes_only_an_elevated_process(monkeypatch):
    user = {"PATH": "user", "TEMP": "kept"}
    monkeypatch.setattr(elevation.os, "environ", dict(user))
    dropped = []
    monkeypatch.setattr(elevation.paths, "drop_code_loading_variables", lambda: dropped.append(True))
    monkeypatch.setattr(elevation.paths, "elevated_environment", lambda: {"PATH": "safe"})
    monkeypatch.setattr(elevation, "is_admin", lambda: False)
    elevation.harden_environment()
    assert elevation.os.environ == user and not dropped
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    elevation.harden_environment()
    assert elevation.os.environ == {"PATH": "safe", "TEMP": "kept"} and dropped


def test_only_a_missing_pfx_exe_does_not_block_elevation(tmp_path, monkeypatch):
    import sys

    from portablefix.elevation import elevation_blockers

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    (tmp_path / "App").mkdir()
    engine = tmp_path / "App" / "pfx.exe"
    engine.write_bytes(b"engine")
    _signed_release(tmp_path)
    assert elevation_blockers(tmp_path) == []
    engine.write_bytes(b"changed")
    assert elevation_blockers(tmp_path) == ["App/pfx.exe"]
    engine.unlink()
    assert elevation_blockers(tmp_path) == []
    (tmp_path / "App" / "PortableFix.exe").unlink()
    assert elevation_blockers(tmp_path) == ["App/PortableFix.exe"]

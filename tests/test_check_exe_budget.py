"""scripts/check_exe_budget.py: the onefile exe's size budget and the files
scripts/PortableFix.spec leaves out of it (proposal P-5)."""

import json
import struct
import sys
import zlib
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_exe_budget  # noqa: E402
from check_exe_budget import MAX_EXE_BYTES, MAX_UNPACKED_BYTES, check, is_banned  # noqa: E402


@pytest.mark.parametrize("name", [
    "PySide6\\opengl32sw.dll",
    "PySide6\\Qt6Network.dll",
    "PySide6\\plugins\\tls\\qopensslbackend.dll",
    "PySide6\\plugins\\imageformats\\qwebp.dll",
    "PySide6\\translations\\qtbase_de.qm",
    "libcrypto-3-x64.dll",
    "pythonwin\\win32ui.pyd",
])
def test_unused_qt_and_pywin32_files_are_banned(name):
    assert is_banned(name)


@pytest.mark.parametrize("name", [
    "PySide6\\Qt6Core.dll",
    "PySide6\\Qt6Gui.dll",
    "PySide6\\Qt6Widgets.dll",
    "PySide6\\plugins\\platforms\\qwindows.dll",
    "PySide6\\plugins\\styles\\qmodernwindowsstyle.dll",
    "PySide6\\plugins\\imageformats\\qico.dll",  # the window icon
    "PySide6\\plugins\\imageformats\\qjpeg.dll",  # a JPEG branding logo
    "PySide6\\translations\\qtbase_sk.qm",  # main._QtTextTranslator
    "libcrypto-3.dll",  # Python's own, for urllib's HTTPS (the updater)
    "libssl-3.dll",
    "_ssl.pyd",
    "nacl\\_sodium.pyd",
    "_cffi_backend.cp312-win_amd64.pyd",
    "pywin32_system32\\pythoncom312.dll",
    "portablefix.ico",
])
def test_files_the_app_uses_are_kept(name):
    assert not is_banned(name)


def test_within_budget_and_clean_passes():
    assert check(MAX_EXE_BYTES, {"PySide6\\Qt6Core.dll": MAX_UNPACKED_BYTES}) == []


def test_over_budget_or_a_banned_file_fails():
    problems = check(MAX_EXE_BYTES + 1, {"a.dll": MAX_UNPACKED_BYTES, "PySide6\\opengl32sw.dll": 1})
    assert len(problems) == 3
    assert any("exe is" in p for p in problems)
    assert any("unpacked" in p for p in problems)
    assert any("opengl32sw.dll" in p for p in problems)


def test_a_banned_pure_python_module_inside_the_pyz_is_found(monkeypatch):
    # Review L8: the outer archive shows only PYZ.pyz.
    class FakeReader:
        toc = {"PYZ.pyz": (0, 5, 9, 0, "z"), "python312.dll": (5, 5, 7, 1, "b")}

        def __init__(self, path):
            pass

        def open_embedded_archive(self, name):
            assert name == "PYZ.pyz"
            return SimpleNamespace(toc={"setuptools._vendor": (1, 0, 3), "main_window": (0, 3, 3)})

    monkeypatch.setitem(sys.modules, "PyInstaller", ModuleType("PyInstaller"))
    monkeypatch.setitem(sys.modules, "PyInstaller.archive", ModuleType("PyInstaller.archive"))
    monkeypatch.setitem(sys.modules, "PyInstaller.archive.readers", SimpleNamespace(CArchiveReader=FakeReader))

    entries = check_exe_budget.read_entries("x.exe")

    assert sum(entries.values()) == 16
    assert check(1, entries) == ["banned file in the archive: setuptools/_vendor"]


def test_main_reports_problems_with_exit_1(monkeypatch, tmp_path):
    exe = tmp_path / "PortableFix.exe"
    exe.write_bytes(b"x")
    monkeypatch.setattr(check_exe_budget, "read_entries", lambda path: {"PySide6\\opengl32sw.dll": 1})
    assert check_exe_budget.main(["check_exe_budget.py", str(exe)]) == 1
    images = {name.replace("/", "\\"): 1 for name in check_exe_budget.required()}
    monkeypatch.setattr(check_exe_budget, "read_entries", lambda path: {"PySide6\\Qt6Core.dll": 1, **images})
    assert check_exe_budget.main(["check_exe_budget.py", str(exe)]) == 0
    # The style sheet's tick and arrows are files: an exe without them fails.
    assert "portablefix/gui/images/dark-check@2x.png" in check_exe_budget.required()
    monkeypatch.setattr(check_exe_budget, "read_entries", lambda path: {"PySide6\\Qt6Core.dll": 1})
    assert check_exe_budget.main(["check_exe_budget.py", str(exe)]) == 1


def _engine(crates=("pfx", "serde"), extra: bytes = b"") -> bytes:
    packed = zlib.compress(json.dumps({"packages": [{"name": name, "version": "1.0"} for name in crates]}).encode())
    header = b".dep-v0\0" + struct.pack("<4I", len(packed), 0x1000, len(packed) + 9, 64)
    return header.ljust(64, b"\0") + packed + bytes(9) + extra


def test_the_engine_needs_its_crate_list_and_no_vc_runtime(tmp_path):
    assert check_exe_budget.check_engine(_engine()) == []
    assert "no crate list" in check_exe_budget.check_engine(b"MZ")[0]
    assert "no crate list" in check_exe_budget.check_engine(_engine(crates=("serde",)))[0]
    assert "no crate list" in check_exe_budget.check_engine(_engine()[:70])[0]
    assert check_exe_budget.check_engine(_engine(extra=b"VCRUNTIME140.dll\0")) == ["needs VCRUNTIME140.dll"]
    assert "budget" in check_exe_budget.check_engine(_engine(extra=bytes(check_exe_budget.MAX_ENGINE_BYTES)))[0]
    exe = tmp_path / "pfx.exe"
    exe.write_bytes(_engine())
    assert check_exe_budget.main(["check_exe_budget.py", str(exe)]) == 0
    exe.write_bytes(b"MZ")
    assert check_exe_budget.main(["check_exe_budget.py", str(exe)]) == 1


def test_the_build_filters_and_checks_with_this_list():
    spec = (ROOT / "scripts" / "PortableFix.spec").read_text(encoding="utf-8")
    assert "from check_exe_budget import is_banned" in spec
    assert "a.binaries = [entry for entry in a.binaries if not is_banned(entry[0])]" in spec
    assert "a.datas = [entry for entry in a.datas if not is_banned(entry[0])]" in spec
    # One file, no UPX (antivirus) - the updater swaps the single exe.
    assert "upx=False" in spec and "COLLECT(" not in spec
    build = (ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")
    assert build.index("PortableFix.spec") < build.index('check_exe_budget.py" "$distStage\\PortableFix.exe"') < build.index("generate_sha256sums.py")

# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for App\PortableFix.exe, run by scripts/build.ps1 (step 3):
#   python -m PyInstaller --noconfirm --distpath App --workpath build scripts\PortableFix.spec
# build.ps1 writes build\version_info.txt first.
#
# One file, no UPX: the updater swaps the single exe (update_swap.py), and
# UPX raises antivirus detections.
#
# A spec rather than command-line flags because --exclude-module cannot drop
# DLLs, plugins or data: the filter below removes what is_banned() in
# scripts/check_exe_budget.py lists (the same list the build then checks).
# tests.yml (build-smoke) starts the frozen exe, so a file the app does need
# shows up on the PR.
import os
import sys

root = os.path.dirname(SPECPATH)
sys.path.insert(0, SPECPATH)
from check_exe_budget import is_banned  # noqa: E402

a = Analysis(
    [os.path.join(root, "main.py")],
    # Modules/ and Data/ are deliberately NOT bundled: the app reads them
    # from the drive next to App/ (paths.get_base_dir, never sys._MEIPASS).
    # gui/images: the tick and arrows the style sheet draws (gui/style.py).
    datas=[(os.path.join(root, "portablefix.ico"), "."), (os.path.join(root, "portablefix", "gui", "images"), os.path.join("portablefix", "gui", "images"))],
    # _cffi_backend: PyNaCl (portablefix/signing.py) loads it only through
    # its cffi bindings; named so the release does not depend on the
    # hooks-contrib nacl/cffi hooks pulling it in.
    hiddenimports=["_cffi_backend"],
    # Cleans an elevated process's environment before any other hook or import.
    runtime_hooks=[os.path.join(root, "scripts", "rth_harden.py")],
    # The app imports only QtCore, QtGui and QtWidgets. win32ui/pywin are
    # pywin32's MFC GUI (makepy's progress dialog); setuptools comes in only
    # through cffi's build-time helpers.
    excludes=[
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtPdf",
        "PySide6.QtVirtualKeyboard",
        "PySide6.QtNetwork",
        "win32ui",
        "pywin",
        "setuptools",
    ],
    noarchive=False,
    optimize=0,
)
a.binaries = [entry for entry in a.binaries if not is_banned(entry[0])]
a.datas = [entry for entry in a.datas if not is_banned(entry[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PortableFix",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    version=os.path.join(root, "build", "version_info.txt"),
    icon=[os.path.join(root, "portablefix.ico")],
)

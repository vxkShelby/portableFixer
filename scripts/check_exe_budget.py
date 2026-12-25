"""Size budget and content check for App\\PortableFix.exe and App\\pfx.exe.

scripts/build.ps1 runs it right after each is built; scripts/PortableFix.spec
imports is_banned() from here, so the filter and the check share one list.

    python scripts/check_exe_budget.py App\\PortableFix.exe
    python scripts/check_exe_budget.py App\\pfx.exe

pfx.exe (the Rust engine) must also carry cargo-auditable's crate list and
need no Visual C++ runtime DLL.

Exit 0 when the exe is within budget and holds no banned file, else 1.
Every start of the onefile exe unpacks the archive to %TEMP%, so the
unpacked size is what a slow USB stick pays on each launch (proposal P-5).
"""

import fnmatch
import json
import os
import re
import struct
import sys
import zlib

# Measured on the build of 2026-12-22 (PySide6-Essentials 6.12.1, PyInstaller
# 6.22.3, Python 3.12.10): 45,442,771 bytes exe / 111,988,312 bytes unpacked
# before the diet, 28,785,193 / 69,029,298 after. A few MB of headroom, so a
# dependency bump that adds a few hundred kB passes and a new Qt module or a
# returning opengl32sw.dll does not.
MAX_EXE_BYTES = 31_000_000
MAX_UNPACKED_BYTES = 74_000_000
# pfx.exe: 2,739,712 bytes in CI on 2026-12-25 (static C runtime, crate list included).
MAX_ENGINE_BYTES = 3_000_000

# Archive names, lower case with "/" separators, fnmatch patterns. Nothing in
# main.py or portablefix\ loads these (only QtCore/QtGui/QtWidgets are
# imported, no network through Qt, no OpenGL, no SVG/TIFF/WebP/GIF images).
BANNED = (
    "pyside6/opengl32sw.dll",  # software OpenGL fallback, 20 MB unpacked
    "pyside6/qt6qml*",
    "pyside6/qt6quick*",
    "pyside6/qt6pdf*",
    "pyside6/qt6virtualkeyboard*",
    "pyside6/qt6network.dll",  # the app downloads through urllib, not Qt
    "pyside6/qtnetwork.pyd",
    "pyside6/qt6svg.dll",
    "pyside6/plugins/tls/*",
    "pyside6/plugins/networkinformation/*",
    "pyside6/plugins/generic/qtuiotouchplugin.dll",  # TUIO touch over UDP
    "pyside6/plugins/platforms/qdirect2d.dll",  # qwindows is the one used
    "pyside6/plugins/iconengines/qsvgicon.dll",
    "pyside6/plugins/imageformats/*",
    "pyside6/translations/*",
    "libcrypto-3-x64.dll",  # Qt's OpenSSL for plugins/tls; Python's is libcrypto-3.dll
    "libssl-3-x64.dll",
    "pywin/*",  # the Python half of pythonwin
    "pythonwin/*",  # win32ui (MFC); only pywin32's makepy GUI imports it
    "setuptools/*",  # only cffi's build-time helpers import it
)
# Exceptions to the patterns above that the app does use.
KEEP = (
    "pyside6/plugins/imageformats/qico.dll",  # the window icon, portablefix.ico
    "pyside6/plugins/imageformats/qjpeg.dll",  # the branding logo may be a JPEG
    "pyside6/translations/qtbase_sk.qm",  # main._QtTextTranslator
)


def is_banned(name: str) -> bool:
    name = name.replace("\\", "/").lower()
    if any(fnmatch.fnmatchcase(name, keep) for keep in KEEP):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in BANNED)


def required() -> list[str]:
    """Archive names of the files the style sheet loads (gui/style.py)."""
    images = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "portablefix", "gui", "images")
    return [f"portablefix/gui/images/{name}" for name in sorted(os.listdir(images)) if name.endswith(".png")]


def missing(entries: dict[str, int]) -> list[str]:
    present = {name.replace("\\", "/").lower() for name in entries}
    return [f"missing file in the archive: {name}" for name in required() if name.lower() not in present]


def check(exe_size: int, entries: dict[str, int]) -> list[str]:
    """entries: archive name -> unpacked size. Returns the problems found."""
    problems = []
    unpacked = sum(entries.values())
    if exe_size > MAX_EXE_BYTES:
        problems.append(f"exe is {exe_size:,} bytes, budget {MAX_EXE_BYTES:,}")
    if unpacked > MAX_UNPACKED_BYTES:
        problems.append(f"unpacked archive is {unpacked:,} bytes, budget {MAX_UNPACKED_BYTES:,}")
    problems += [f"banned file in the archive: {name}" for name in sorted(entries) if is_banned(name)]
    return problems


def read_entries(exe_path: str) -> dict[str, int]:
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(exe_path)
    # toc values: (offset, compressed length, uncompressed length, flag, type)
    entries = {name: entry[2] for name, entry in archive.toc.items()}
    # Pure-Python modules sit inside the PYZ under dotted names. Size 0: the
    # PYZ's own entry already counts them.
    for name in [name for name, entry in archive.toc.items() if entry[4] == "z"]:
        entries.update({module.replace(".", "/"): 0 for module in archive.open_embedded_archive(name).toc})
    return entries


def engine_crates(data: bytes) -> list[str]:
    """The crates cargo-auditable listed in the exe's .dep-v0 section
    (zlib-packed JSON); [] when there is no readable list."""
    header = data.find(b".dep-v0\0")
    try:
        _size, _address, raw_size, offset = struct.unpack_from("<4I", data, header + 8)
        # decompressobj: the section is padded to the file alignment.
        audit = json.loads(zlib.decompressobj().decompress(data[offset:offset + raw_size])) if header >= 0 else {}
        return [f"{package['name']} {package['version']}" for package in audit["packages"]]
    except (struct.error, zlib.error, ValueError, KeyError):
        return []


def check_engine(data: bytes) -> list[str]:
    problems = []
    if len(data) > MAX_ENGINE_BYTES:
        problems.append(f"exe is {len(data):,} bytes, budget {MAX_ENGINE_BYTES:,}")
    if not any(crate.startswith("pfx ") for crate in engine_crates(data)):
        problems.append("no crate list in the exe - build it with cargo auditable")
    # A client's PC may not have it (rust/.cargo/config.toml links it in).
    problems += [f"needs {name.decode()}" for name in sorted(set(re.findall(rb"(?i)(?:vcruntime|msvcp)\w+\.dll", data)))]
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_exe_budget.py <PortableFix.exe|pfx.exe>", file=sys.stderr)
        return 2
    exe_path = argv[1]
    if os.path.basename(exe_path).lower() == "pfx.exe":
        with open(exe_path, "rb") as f:
            data = f.read()
        print(f"{exe_path}: {len(data):,} bytes (budget {MAX_ENGINE_BYTES:,}), {len(engine_crates(data))} crates listed")
        problems = check_engine(data)
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1 if problems else 0
    entries = read_entries(exe_path)
    exe_size = os.path.getsize(exe_path)
    print(f"{exe_path}: {exe_size:,} bytes (budget {MAX_EXE_BYTES:,}), "
          f"{sum(entries.values()):,} bytes unpacked (budget {MAX_UNPACKED_BYTES:,})")
    problems = check(exe_size, entries) + missing(entries)
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

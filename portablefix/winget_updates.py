import glob
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import elevation, paths, user_process
from .executor import ProcessCanceller

_SCAN_TIMEOUT_SEC = 60
# The PowerShell module is only a first try - it gets a slice of the scan
# budget so a hung module still leaves the CLI fallback time to run, and the
# whole scan stays inside the 65 s closeEvent waits for it.
_MODULE_SCAN_TIMEOUT_SEC = 25
# Wall-clock limit per package (K4): a big installer (Office, Visual Studio)
# can need well over 5 minutes, and the tree kill at the limit leaves it
# half-installed. The Cancel button ends a stuck one sooner.
_UPDATE_TIMEOUT_SEC = 3600

# winget reports failures as HRESULTs in its exit code (docs: winget-cli
# doc/windows/package-manager/winget/returnCodes.md). Only the ones that
# change what the technician should do next are named here - every other
# non-zero code is still a failed scan, shown with its hex value.
_NO_APPLICATIONS_FOUND = 0x8A150014
_UPDATE_NOT_APPLICABLE = 0x8A15002B
_INVALID_CL_ARGUMENTS = 0x8A150002
# APPINSTALLER_CLI_ERROR_INSTALL_LOCATION_REQUIRED (returnCodes.md): the
# package needs --location; matched by code, never by the localized text.
_INSTALL_LOCATION_REQUIRED = 0x8A15005F
# No installer fits the request - with --scope machine: the package only
# has a per-user installer, so the install is retried without the scope.
_NO_APPLICABLE_INSTALLER = 0x8A150010
_PACKAGE_ALREADY_INSTALLED = 0x8A150061
# winget will not upgrade a per-user package as administrator: update_package
# runs it once more with the user's ordinary rights, through the user's own
# alias (below the profile folder) - never a path we would start elevated.
_ADMIN_CONTEXT_PROHIBITED = 0x8A15007D
_USER_WINGET = r"AppData\Local\Microsoft\WindowsApps\winget.exe"
_SOURCE_ERROR_CODES = {
    0x8A15000B,  # SOURCES_INVALID
    0x8A15000F,  # SOURCE_DATA_MISSING
    0x8A15003F,  # SOURCE_DATA_INTEGRITY_FAILURE
    0x8A150045,  # SOURCE_OPEN_FAILED
    0x8A150046,  # SOURCE_AGREEMENTS_NOT_ACCEPTED
    0x8A15004B,  # FAILED_TO_OPEN_ALL_SOURCES
}
# NTSTATUS codes of a winget.exe that cannot even start: App Installer's
# VCLibs/UI.Xaml dependencies missing or broken (typical of LTSC, Server and
# images with the Store stripped out).
# Why one package's upgrade failed, by exit code - the panel turns the
# reason into a sentence, so the technician is not left with winget's bare
# "exit code: 1". Anything else is shown with its hex value only.
_UPDATE_FAILURE_REASONS = {
    _UPDATE_NOT_APPLICABLE: "not_applicable",  # also "install technology is different"
    0x8A150011: "hash_mismatch",  # INSTALLER_HASH_MISMATCH
    0x8A150006: "installer_failed",  # SHELLEXEC_INSTALL_FAILED
    0x8A150049: "installer_failed",  # MSI_INSTALL_FAILED
    0x8A150115: "installer_failed",  # INSTALL_CUSTOM_ERROR
    0x8A150056: "no_elevation",  # INSTALLER_PROHIBITS_ELEVATION
    _ADMIN_CONTEXT_PROHIBITED: "user_scope",
    0x8A150068: "pinned",  # PACKAGE_IS_PINNED
    0x8A150101: "in_use",  # INSTALL_PACKAGE_IN_USE
    0x8A150103: "in_use",  # INSTALL_FILE_IN_USE
    0x8A150111: "in_use",  # INSTALL_PACKAGE_IN_USE_BY_APPLICATION
    0x8A150109: "reboot",  # INSTALL_REBOOT_REQUIRED_TO_FINISH
    0x8A15010A: "reboot",  # INSTALL_REBOOT_REQUIRED_FOR_INSTALL
}
_BROKEN_INSTALL_CODES = {
    0xC0000135,  # STATUS_DLL_NOT_FOUND
    0xC0000142,  # STATUS_DLL_INIT_FAILED
    0xC0000139,  # STATUS_ENTRYPOINT_NOT_FOUND
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SEPARATOR_RE = re.compile(r"^-{10,}$")
# Filler that marks a wide (two-column) character's second column, so string
# indexes line up with the console columns winget padded the table to.
_WIDE_FILLER = "\x00"
# Five columns whose labels are at most a few words each; the column split
# tries every combination of header words, so the count is capped.
_MAX_HEADER_WORDS = 16


@dataclass
class OutdatedPackage:
    name: str
    id: str
    installed_version: str
    available_version: str
    source: str


def has_unknown_installed_version(package: OutdatedPackage) -> bool:
    # winget prints "Unknown" (localized, or nothing) for a version it cannot
    # read; every real version has a digit.
    return not any(ch.isdigit() for ch in package.installed_version)


def visible_packages(
    packages: list[OutdatedPackage], ignored_ids, updated_unknown: dict[str, str],
) -> list[OutdatedPackage]:
    """The rows to show: not ignored, and not an "Unknown"-version package
    that was already updated to the very version winget offers again."""
    return [
        p for p in packages
        if p.id not in ignored_ids and updated_unknown.get(p.id) != p.available_version
    ]


def format_exit_code(code: int) -> str:
    # Python hands a Windows exit code over unsigned, but a caller (or a
    # test) may pass the signed form winget's docs also list - both mean
    # the same HRESULT.
    return f"0x{code & 0xFFFFFFFF:08X}"


def update_failure_reason(code: int | None) -> str:
    """"not_applicable", "installer_failed", ... or "" for a code with no
    known meaning (and for None: a timeout or a winget that did not start)."""
    return _UPDATE_FAILURE_REASONS.get(code & 0xFFFFFFFF, "") if isinstance(code, int) else ""


class WingetScanError(Exception):
    """The scan could not tell whether updates exist.

    kind is "unavailable" (winget missing or unable to start - nothing to
    retry until App Installer is fixed) or "error" (winget ran and failed).
    reason narrows it for the panel's hint; packages holds any rows winget
    still listed before failing, so they are not hidden by the error.
    """

    def __init__(self, kind: str, reason: str, exit_code: int | None = None, detail: str = "",
                 packages: list[OutdatedPackage] | None = None):
        super().__init__(f"{kind}/{reason}" + (f" {format_exit_code(exit_code)}" if exit_code is not None else ""))
        self.kind = kind
        self.reason = reason
        self.exit_code = exit_code
        self.detail = detail
        self.packages = list(packages or [])

    @property
    def exit_code_hex(self) -> str:
        return format_exit_code(self.exit_code) if self.exit_code is not None else ""


def _to_columns(line: str) -> str:
    # winget pads its table in console columns, and an East Asian wide
    # character takes two of them - a filler after each one keeps every
    # string index equal to its console column.
    if line.isascii():
        return line
    out = []
    for ch in line:
        out.append(ch)
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            out.append(_WIDE_FILLER)
    return "".join(out)


def _cell(line: str, start: int, end: int | None) -> str:
    return line[start:end].replace(_WIDE_FILLER, "").strip()


def _has_space(text: str) -> bool:
    return any(ch.isspace() for ch in text)


def _is_version_cell(cell: str) -> bool:
    # A range such as "< 3.0.1" is the only version with a space in it.
    if cell[:1] in ("<", ">"):
        cell = cell[1:].lstrip()
    return bool(cell) and not _has_space(cell)


def _is_id_cell(cell: str) -> bool:
    # Publisher.Package for the winget source, a 12-14 character code for
    # msstore - never a space, always at least one letter. This is what
    # tells a real Id column apart from a word of a localized header.
    return bool(cell) and not _has_space(cell) and any(ch.isalpha() for ch in cell)


def _split_row(line: str, starts: tuple[int, ...]) -> list[str] | None:
    # Every column is preceded by at least one padding space on a real row;
    # a summary line under the table ("3 upgrades available.", in whatever
    # language) runs text straight across those positions.
    for start in starts:
        if len(line) > start and line[start - 1] != " ":
            return None
    bounds = (0,) + starts
    return [_cell(line, bounds[i], bounds[i + 1] if i + 1 < len(bounds) else None) for i in range(len(bounds))]


def _row_cells(line: str, starts: tuple[int, ...]) -> list[str] | None:
    cells = _split_row(line, starts)
    if cells is None:
        return None
    name, pkg_id, version, available = cells[:4]
    source = cells[4] if len(cells) > 4 else ""
    if not name or not _is_id_cell(pkg_id) or not _is_version_cell(version) or not _is_version_cell(available):
        return None
    # winget always offers a real version, never "Unknown" - without this a
    # table whose every installed version is "Unknown" (--include-unknown)
    # also fits one column to the right: Id "Unknown", Available "winget".
    if not any(ch.isdigit() for ch in available):
        return None
    if _has_space(source):
        return None
    return cells


def _is_unreadable_row(line: str, starts: tuple[int, ...]) -> bool:
    # A package row the winning split could not read (a version such as
    # "1.0 beta"): padded like a row, reaching the Available column, with a
    # real Id - unlike the summary or prose lines around the table. It must
    # not just vanish, or that package reads as up to date.
    cells = _split_row(line, starts)
    return (
        cells is not None and len(line) > starts[2] and bool(cells[0]) and _is_id_cell(cells[1])
        and _row_cells(line, starts) is None
    )


def _header_word_starts(header: str) -> list[int]:
    return [
        i for i in range(1, len(header))
        if header[i] not in (" ", _WIDE_FILLER) and header[i - 1] == " "
    ]


def _parse_upgrade_output(text: str) -> tuple[bool, list[OutdatedPackage]]:
    return _parse_upgrade_table(text)[:2]


def _parse_upgrade_table(text: str) -> tuple[bool, list[OutdatedPackage], int]:
    """Parse `winget upgrade` output without reading any of its labels.

    Returns (table_found, packages). The header labels, the summary line and
    the "no updates" message are all localized (German "ID ... Verfügbar",
    Slovak "Názov ... K dispozícii"), so the table is located by its dashed
    separator line instead, and the column order - Name, Id, Version,
    Available[, Source] - which winget keeps in every language. Which header
    words start real columns (a label like "K dispozícii" has a space in it)
    is decided by the data rows: the split under which the most rows have a
    valid Id and version cells wins.

    The third value counts the rows that look like packages but could not
    be read under that split - the list is then incomplete.
    """
    lines = [_to_columns(_ANSI_RE.sub("", line).rstrip()) for line in text.lstrip("\ufeff").splitlines()]
    sep_idx = None
    for i, line in enumerate(lines):
        # The spinner winget draws while it searches ends in "\r", which
        # splitlines() already turned into its own junk lines - a lone "-"
        # frame is far too short to pass for the separator.
        if _SEPARATOR_RE.match(line.strip()) and any(lines[j].strip() for j in range(i)):
            sep_idx = i
            break
    if sep_idx is None:
        return False, [], 0
    header = next(lines[j] for j in range(sep_idx - 1, -1, -1) if lines[j].strip())

    # When winget prints only the explicit-targeting (or pinned) table, that
    # table is the first one and its rows are listed as ordinary updates.
    # Telling it apart would mean reading its localized intro line; the old
    # English-only parser behaved the same.
    rows: list[str] = []
    for line in lines[sep_idx + 1:]:
        if not line.strip():
            break
        if _SEPARATOR_RE.match(line.strip()):
            # A second table follows (packages that need explicit
            # targeting); the line before its dashes is its header.
            if rows:
                rows.pop()
            break
        rows.append(line)

    word_starts = _header_word_starts(header)
    if len(word_starts) > _MAX_HEADER_WORDS:
        # Not a winget table header (some prose above a dashed line) - an
        # unreadable table, never "no updates".
        return True, [], 0
    best: tuple[tuple[int, float, int], list[list[str]], tuple[int, ...]] | None = None
    for column_count in (3, 4):
        for starts in itertools.combinations(word_starts, column_count):
            parsed = [cells for cells in (_row_cells(row, starts) for row in rows) if cells is not None]
            if not parsed:
                continue
            # Ties (only possible with one- or two-character values) go to
            # the split whose header gaps are widest - winget pads real
            # columns, a space inside a label is a single one - then to the
            # one that keeps the Source column.
            gap = sum(start - len(header[:start].rstrip()) for start in starts) / column_count
            key = (len(parsed), gap, column_count)
            if best is None or key > best[0]:
                best = (key, parsed, starts)
    if best is None:
        return True, [], 0
    packages = [
        OutdatedPackage(
            name=cells[0], id=cells[1], installed_version=cells[2], available_version=cells[3],
            source=cells[4] if len(cells) > 4 else "",
        )
        for cells in best[1]
    ]
    unreadable = sum(1 for row in rows if _is_unreadable_row(row, best[2]))
    return True, packages, unreadable


def parse_winget_upgrade_table(text: str) -> list[OutdatedPackage]:
    return _parse_upgrade_output(text)[1]


def export_package_list(packages: list[OutdatedPackage], path: Path) -> None:
    data = [{"id": p.id, "name": p.name} for p in packages]
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def import_package_ids(path: Path) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("expected a JSON list of packages")
    return {item["id"] for item in data if isinstance(item, dict) and "id" in item}


def _app_installer_version_key(path: str) -> tuple[int, ...]:
    # ...\WindowsApps\Microsoft.DesktopAppInstaller_1.25.340.0_x64__8wekyb3d8bbwe\winget.exe
    folder = os.path.basename(os.path.dirname(path))
    parts = folder.split("_")
    if len(parts) < 2:
        return ()
    return tuple(int(p) for p in parts[1].split(".") if p.isdigit())


def find_winget_executable() -> str | None:
    """None when there is no winget; WingetScanError "unsafe" when there is
    one, but starting it as administrator would not be safe."""
    # Elevated, only the App Installer package itself (research S1): PATH
    # entries, the per-user alias and anything below them can be written by
    # the user's non-elevated processes. ps_helpers' Get-PfWinget is the
    # same lookup for the catalog.
    if sys.platform == "win32" and elevation.is_admin():
        # Program Files from HKLM (admin-only), not the inheritable env var.
        program_files = _registry_program_files()
        winget = _packaged_winget(program_files) if program_files else None
        if winget:
            package = os.path.dirname(winget)
            for path in (os.path.dirname(package), package, winget):
                if not paths.admin_only(path):
                    raise WingetScanError("unavailable", "unsafe", detail=path)
        return winget
    found = shutil.which("winget")
    # which() looks in the working directory (the stick's root) first and
    # then returns a relative path - a planted winget.exe there would run
    # elevated. Only an absolute PATH hit counts.
    if found and os.path.isabs(found):
        return found
    # A fresh profile or a service account often has no WindowsApps folder
    # on PATH although App Installer is installed (UniGetUI fixed the same
    # miss in 2026.3.0). The per-user alias is a reparse point that
    # os.path.exists() may not follow - lexists does.
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        alias = os.path.join(local_app_data, "Microsoft", "WindowsApps", "winget.exe")
        if os.path.lexists(alias):
            return alias
    return _packaged_winget()


def _registry_program_files() -> str | None:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, "ProgramFilesDir")
    except (ImportError, OSError):
        return None
    # Stored as REG_SZ, but never expand anything the user's environment holds.
    return value if isinstance(value, str) and "%" not in value else None


def _packaged_winget(program_files: str | None = None) -> str | None:
    # The package folder itself is readable only as an administrator; glob
    # simply finds nothing otherwise.
    if program_files is None:
        program_files = os.environ.get("ProgramFiles")
    if program_files:
        pattern = os.path.join(
            program_files, "WindowsApps", "Microsoft.DesktopAppInstaller_*__8wekyb3d8bbwe", "winget.exe",
        )
        matches = glob.glob(pattern)
        if matches:
            return max(matches, key=_app_installer_version_key)
    return None


# Microsoft.WinGet.Client returns typed objects - nothing in them is
# localized, so where the module is installed the text table is not needed
# at all. Exit 3 = module not installed, 4 = it failed: both fall back to
# the CLI. Output is forced to UTF-8 so program names keep their diacritics;
# the encoding has no BOM, and one is still stripped in case a host adds it.
_MODULE_SCAN_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
    "if (-not (Get-Module -ListAvailable -Name Microsoft.WinGet.Client)) { exit 3 }; "
    "try { Import-Module Microsoft.WinGet.Client; "
    "$rows = @(Get-WinGetPackage | Where-Object { $_.IsUpdateAvailable } | ForEach-Object { "
    "[pscustomobject]@{ Name = [string]$_.Name; Id = [string]$_.Id; "
    "InstalledVersion = [string]$_.InstalledVersion; Available = [string]@($_.AvailableVersions)[0]; "
    "Source = [string]$_.Source } }); "
    "ConvertTo-Json -InputObject $rows -Compress } catch { exit 4 }"
)


def _scan_with_powershell_module(timeout_sec: float, canceller: ProcessCanceller | None = None) -> list[OutdatedPackage] | None:
    try:
        # paths.run_powershell plus the canceller (G6).
        result = paths.run_bounded(
            paths.powershell_argv("-Command", _MODULE_SCAN_SCRIPT),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec,
            stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), canceller=canceller,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads((result.stdout or "").lstrip("\ufeff").strip() or "[]")
    except ValueError:
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return None
    packages = []
    for item in data:
        if not isinstance(item, dict) or not item.get("Id"):
            continue
        packages.append(
            OutdatedPackage(
                name=str(item.get("Name") or item["Id"]), id=str(item["Id"]),
                installed_version=str(item.get("InstalledVersion") or ""),
                available_version=str(item.get("Available") or ""), source=str(item.get("Source") or ""),
            )
        )
    return packages


def _output_tail(text: str, max_lines: int = 4) -> str:
    # Shown to the technician as-is (never parsed): the last lines are where
    # winget puts its own explanation of the failure.
    lines = [_ANSI_RE.sub("", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if len(line) > 1]
    return "\n".join(lines[-max_lines:])[:400]


def _scan_with_cli(winget_exe: str, timeout_sec: float, canceller: ProcessCanceller | None = None) -> list[OutdatedPackage]:
    try:
        # winget writes UTF-8 even when the console code page is 1250/852;
        # decoding it as the ANSI code page mangled every accented header or
        # program name and shifted all the columns after it.
        # No stdin: a prompt winget still shows (a new source's terms) must
        # fail at once instead of waiting out the timeout for an answer.
        # run_bounded: an installer-like child winget leaves behind can no
        # longer hold the pipe (and the scan) past the timeout.
        result = paths.run_bounded(
            [winget_exe, "upgrade", "--include-unknown", "--accept-source-agreements"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=timeout_sec,
            stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, canceller=canceller,
        )
    except subprocess.TimeoutExpired:
        raise WingetScanError("error", "timeout") from None
    except OSError as exc:
        # The alias exists but App Installer is not registered for this
        # account (ERROR_CANT_ACCESS_FILE and friends).
        raise WingetScanError("unavailable", "cannot_start", detail=str(exc)) from None
    if getattr(result, "pipe_held", False):
        # Something winget started still held the pipe: the table may be cut
        # short, so "no updates" from it would be a false all-clear (C2-2).
        raise WingetScanError("error", "failed", detail=_output_tail(result.stdout or ""))
    stdout = result.stdout or ""
    code = result.returncode & 0xFFFFFFFF
    table_found, packages, unreadable = _parse_upgrade_table(stdout)
    detail = _output_tail(stdout + "\n" + (result.stderr or ""))
    if code in (0, _NO_APPLICATIONS_FOUND, _UPDATE_NOT_APPLICABLE):
        if table_found and not packages:
            # A table was printed but no row made sense - saying "no
            # updates" here would be exactly the false all-clear this
            # module exists to avoid.
            raise WingetScanError("error", "unparsed", detail=detail)
        if unreadable:
            # The rows that were read are real updates and stay listed; the
            # panel says the list is incomplete instead of implying the
            # skipped packages are current.
            raise WingetScanError("error", "unparsed", detail=detail, packages=packages)
        return packages
    if code in _BROKEN_INSTALL_CODES:
        raise WingetScanError("unavailable", "cannot_start", exit_code=code, detail=detail)
    if code in _SOURCE_ERROR_CODES:
        reason = "sources"
    elif code == _INVALID_CL_ARGUMENTS:
        # --include-unknown / --accept-source-agreements unknown: an App
        # Installer from before 2021.
        reason = "outdated"
    else:
        reason = "failed"
    raise WingetScanError("error", reason, exit_code=code, detail=detail, packages=packages)


def list_outdated_packages(canceller: ProcessCanceller | None = None) -> list[OutdatedPackage]:
    """Outdated packages, or WingetScanError when the answer is unknown.

    Never returns an empty list for a scan that did not really run - an
    empty list means winget itself said there is nothing to update.
    """
    deadline = time.monotonic() + _SCAN_TIMEOUT_SEC
    winget_exe = find_winget_executable()
    if winget_exe is None:
        raise WingetScanError("unavailable", "not_found")
    packages = _scan_with_powershell_module(_MODULE_SCAN_TIMEOUT_SEC, canceller)
    if packages is not None:
        return packages
    return _scan_with_cli(winget_exe, max(10.0, deadline - time.monotonic()), canceller)


def _find_install_location(package_name: str) -> str | None:
    # A handful of packages (Blizzard's Battle.net is the common one) don't
    # publish an install location winget can infer on its own and refuse to
    # upgrade without --location. The registry Uninstall entry for the same
    # program (matched by display name) already has it.
    from . import uninstaller

    target = package_name.strip().lower()
    for program in uninstaller.list_installed_programs():
        if program.name.strip().lower() == target and program.install_location:
            return program.install_location
    return None


class UpdateCancelled(Exception):
    """The technician cancelled the update while winget was running; output
    is whatever winget had printed by then."""

    def __init__(self, output: str = ""):
        super().__init__("winget update cancelled")
        self.output = output


def _upgrade_args(package_id: str) -> list[str]:
    return [
        "upgrade", "--id", package_id, "--silent", "--include-unknown",
        "--accept-package-agreements", "--accept-source-agreements",
        "--disable-interactivity",
    ]


def _run_winget_upgrade(package_id: str, timeout_sec: int,
                        extra_args: list[str] | None = None,
                        canceller: ProcessCanceller | None = None) -> tuple[bool, str, int | None]:
    return _run_winget(_upgrade_args(package_id) + (extra_args or []), timeout_sec, canceller)


def _run_winget_as_user(winget_args: list[str], timeout_sec: int,
                        canceller: ProcessCanceller | None = None) -> int | None:
    """winget's exit code from a run with the signed-in user's rights, or None
    when it could not be started that way. Its output is not captured."""
    process = user_process.start([_USER_WINGET, *winget_args])
    if process is None:
        return None
    if canceller is not None:
        canceller.attach(process)
    try:
        process.wait(timeout_sec)
    except subprocess.TimeoutExpired:
        paths.kill_process_tree(process)
        raise
    finally:
        if canceller is not None:
            canceller.detach()
    return process.returncode


def _run_winget(winget_args: list[str], timeout_sec: int,
                canceller: ProcessCanceller | None = None) -> tuple[bool, str, int | None]:
    # Same lookup as the scan: a winget the scan found outside PATH must
    # not then fail to update with "file not found". No bare "winget"
    # fallback: past PATH, CreateProcess would only find one planted in the
    # working directory.
    try:
        winget = find_winget_executable()
    except WingetScanError as exc:
        raise PermissionError(f"winget was not started: {exc.detail} can be changed without administrator rights") from None
    if not winget:
        raise FileNotFoundError("winget was not found")
    args = [winget, *winget_args]
    # winget writes UTF-8 (like the scan path); decoded as the ANSI code page
    # with strict errors, its progress bar killed the reader thread and the
    # output came back empty.
    # run_bounded, not communicate(): an updater the installer started can
    # inherit the pipe and outlive winget - communicate() then waited out
    # the whole hour and Cancel (which kills winget's gone tree) did nothing
    # (C2-1). The timeout kills the whole tree (taskkill /T).
    result = paths.run_bounded(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        timeout=timeout_sec, canceller=canceller,
    )
    output = (result.stdout or "").strip()
    if canceller is not None and canceller.cancelled and result.returncode != 0:
        # A cancel that lands just after winget exited 0 is not a cancel:
        # the update happened and is reported as such.
        raise UpdateCancelled(output)
    return result.returncode == 0, output, result.returncode


def _needs_install_location(process_returncode) -> bool:
    return isinstance(process_returncode, int) and (process_returncode & 0xFFFFFFFF) == _INSTALL_LOCATION_REQUIRED


def update_package(package: OutdatedPackage, timeout_sec: int = _UPDATE_TIMEOUT_SEC,
                   canceller: ProcessCanceller | None = None,
                   user_note: str = "") -> tuple[bool, str, int | None]:
    """(ok, output, winget's exit code - None when it timed out or never ran).
    Raises UpdateCancelled when `canceller` ended the winget process.
    user_note is added to the output when the run was repeated with the
    signed-in user's rights (ok and the code are then that run's)."""
    try:
        ok, output, code = _run_winget_upgrade(package.id, timeout_sec, canceller=canceller)
        extra: list[str] = []
        if not ok and _needs_install_location(code):
            location = _find_install_location(package.name)
            if location:
                extra = ["--location", location]
                ok, output, code = _run_winget_upgrade(package.id, timeout_sec, extra, canceller=canceller)
        if not ok and isinstance(code, int) and code & 0xFFFFFFFF == _ADMIN_CONTEXT_PROHIBITED:
            user_code = _run_winget_as_user(_upgrade_args(package.id) + extra, timeout_sec, canceller)
            if user_code is not None:
                ok, code = user_code == 0, user_code
                output = f"{output}\n{user_note}".strip()
                if not ok and canceller is not None and canceller.cancelled:
                    raise UpdateCancelled(output)
        return ok, output, code
    except subprocess.TimeoutExpired:
        return False, "Update timed out.", None
    except OSError as exc:
        return False, str(exc), None


# --- P-11: the shop's standard app set ---------------------------------------

STANDARD_APPS_FILE = "standard_apps.json"
# winget ids are Publisher.Package (msstore: a 12-character code). Each one
# ends up as an argv value, so a leading "-" (read as a flag) never passes.
_PACKAGE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
_KNOWN_SOURCES = ("winget", "msstore")
_INSTALLED_LIST_TIMEOUT_SEC = 60


@dataclass
class StandardApp:
    id: str
    # The export's source name. Only "winget" and "msstore" are installed
    # from, always with --source: without it winget searches every
    # configured source, and a look-alike package elsewhere could win.
    source: str = "winget"

    @property
    def supported(self) -> bool:
        return self.source in _KNOWN_SOURCES

    @property
    def name(self) -> str:
        # A winget export has no display names; the panel and the runner
        # read .name like an OutdatedPackage's.
        return self.id


def standard_apps_path(state_dir) -> Path:
    return Path(state_dir) / "Data" / STANDARD_APPS_FILE


def parse_winget_export(text: str) -> list[StandardApp]:
    """The packages of a `winget export` file, in file order, duplicates and
    ids that are not plain package ids dropped. ValueError when the text is
    not such a file."""
    data = json.loads(text.lstrip("\ufeff"))
    if not isinstance(data, dict) or not isinstance(data.get("Sources"), list):
        raise ValueError("not a winget export file (no Sources list)")
    apps: list[StandardApp] = []
    seen: set[str] = set()
    for source in data["Sources"]:
        if not isinstance(source, dict):
            continue
        details = source.get("SourceDetails")
        source_name = details.get("Name") if isinstance(details, dict) else None
        # No source named: winget's default community source, explicitly.
        source_name = str(source_name)[:64] if source_name else "winget"
        packages = source.get("Packages")
        for item in packages if isinstance(packages, list) else []:
            package_id = item.get("PackageIdentifier") if isinstance(item, dict) else None
            if isinstance(package_id, str) and _PACKAGE_ID_RE.fullmatch(package_id) and package_id.lower() not in seen:
                seen.add(package_id.lower())
                apps.append(StandardApp(package_id, source_name))
    return apps


def load_standard_apps(path: Path) -> list[StandardApp]:
    return parse_winget_export(Path(path).read_text(encoding="utf-8"))


def apps_to_install(apps: list[StandardApp], installed_ids: set[str]) -> list[StandardApp]:
    """The apps not yet installed; installed_ids as list_installed_ids()
    returns them (lower case - winget ids are case-insensitive)."""
    return [app for app in apps if app.id.lower() not in installed_ids]


def list_installed_ids(canceller: ProcessCanceller | None = None) -> set[str]:
    """Lower-cased ids of the installed packages winget knows, from
    `winget export` - JSON, so nothing localized is parsed. Raises
    WingetScanError like the update scan."""
    winget = find_winget_executable()
    if winget is None:
        raise WingetScanError("unavailable", "not_found")
    with tempfile.TemporaryDirectory(prefix="pf-winget-", ignore_cleanup_errors=True) as folder:
        out = Path(folder) / "installed.json"
        try:
            result = paths.run_bounded(
                [winget, "export", "-o", str(out), "--accept-source-agreements"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=_INSTALLED_LIST_TIMEOUT_SEC,
                stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                canceller=canceller,
            )
        except subprocess.TimeoutExpired:
            raise WingetScanError("error", "timeout") from None
        except OSError as exc:
            raise WingetScanError("unavailable", "cannot_start", detail=str(exc)) from None
        # Exits non-zero also when some installed package has no source, but
        # still writes the list of the rest - the file decides.
        try:
            return {app.id.lower() for app in load_standard_apps(out)}
        except (OSError, ValueError):
            raise WingetScanError(
                "error", "failed", exit_code=result.returncode & 0xFFFFFFFF,
                detail=_output_tail((result.stdout or "") + "\n" + (result.stderr or "")),
            ) from None


def install_argv(app: StandardApp, machine_scope: bool = True) -> list[str]:
    """winget's arguments (without the exe) for installing one app."""
    args = ["install", "--id", app.id, "--exact"]
    if not app.supported:
        raise ValueError(f"refusing to install {app.id} from source {app.source!r}")
    args += ["--source", app.source]
    # PortableFix usually runs as another admin than the client: a per-user
    # install would land in that admin's profile. Store apps have no
    # machine scope.
    if machine_scope and app.source != "msstore":
        args += ["--scope", "machine"]
    return args + [
        "--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity",
    ]


def install_package(app: StandardApp, timeout_sec: int = _UPDATE_TIMEOUT_SEC,
                    canceller: ProcessCanceller | None = None) -> tuple[bool, str, int | None]:
    """Like update_package, for one app of the standard set. A package with
    no machine-wide installer is installed per user (the only way it can)."""
    try:
        if not app.supported:
            return False, f"Not installed: source {app.source!r} is not winget or msstore.", None
        argv = install_argv(app)
        ok, output, code = _run_winget(argv, timeout_sec, canceller)
        if not ok and "--scope" in argv and isinstance(code, int) and code & 0xFFFFFFFF == _NO_APPLICABLE_INSTALLER:
            ok, output, code = _run_winget(install_argv(app, machine_scope=False), timeout_sec, canceller)
        if isinstance(code, int) and code & 0xFFFFFFFF == _PACKAGE_ALREADY_INSTALLED:
            ok = True
        return ok, output, code
    except subprocess.TimeoutExpired:
        return False, "Install timed out.", None
    except OSError as exc:
        return False, str(exc), None


class WingetScanRunner(QThread):
    scan_finished = Signal(list)
    # WingetScanError - winget missing, broken, or the scan failed.
    scan_failed = Signal(object)

    def __init__(self, parent=None, scan=None):
        super().__init__(parent)
        # list_outdated_packages, or list_installed_ids for the standard set
        # (its set arrives as a list).
        self._scan = scan
        self._canceller = ProcessCanceller()
        self.finished.connect(self.deleteLater)

    def request_cancel(self) -> None:
        # The closing window (G6): ends winget's process tree instead of
        # waiting out the scan. A cancelled scan emits nothing.
        self._canceller.cancel()

    def run(self) -> None:
        try:
            result = list((self._scan or list_outdated_packages)(canceller=self._canceller))
        except WingetScanError as exc:
            if not self._canceller.cancelled:
                self.scan_failed.emit(exc)
            return
        except Exception as exc:  # an escaped crash left the panel on "scanning..." forever
            if not self._canceller.cancelled:
                self.scan_failed.emit(WingetScanError("error", "failed", detail=f"{type(exc).__name__}: {exc}"))
            return
        if not self._canceller.cancelled:
            self.scan_finished.emit(result)


class WingetUpdateRunner(QThread):
    # Each winget upgrade is a blocking subprocess call - runs off the GUI
    # thread so the window stays responsive, mirroring uninstaller.py.
    package_started = Signal(str)
    # (package id, ok, output, winget's exit code or None)
    package_finished = Signal(str, bool, str, object)
    # (package id, winget's output so far, started) - the Cancel button
    # (request_cancel): the package winget was running (started=True) and
    # every queued one that never started (started=False, output "").
    package_cancelled = Signal(str, str, bool)
    all_finished = Signal()

    def __init__(self, packages: list, parent=None, install: bool = False, user_note: str = ""):
        super().__init__(parent)
        self._packages = packages
        self._user_note = user_note
        # install=True: StandardApps through install_package (P-11).
        self._install = install
        self._stop_requested = False
        self._cancel_requested = False
        self._canceller = ProcessCanceller()
        # Packages waiting behind the current one - what closing would skip.
        self.queued = max(0, len(packages) - 1)
        # A semaphore the panel releases once a finished package is on record;
        # the next one waits for it. None: no waiting.
        self.recorded = None
        self.finished.connect(self.deleteLater)

    def request_stop(self) -> None:
        # The in-flight package's subprocess call can't be interrupted (and
        # now has its own taskkill-on-timeout bound), but this stops the
        # loop from starting any further package - the app can shut down
        # after at most one more package's worst-case duration instead of
        # the whole remaining batch's.
        self._stop_requested = True

    def request_cancel(self) -> None:
        # The technician's Cancel: unlike request_stop it also ends the
        # in-flight winget process tree, and the packages left are reported
        # as cancelled rather than silently dropped.
        self._cancel_requested = True
        self._stop_requested = True
        self._canceller.cancel()

    def run(self) -> None:
        for index, package in enumerate(self._packages):
            if self._stop_requested:
                self._emit_cancelled(self._packages[index:])
                break
            self.queued = len(self._packages) - index - 1
            self.package_started.emit(package.id)
            try:
                if self._install:
                    ok, output, code = install_package(package, canceller=self._canceller)
                else:
                    ok, output, code = update_package(package, canceller=self._canceller, user_note=self._user_note)
            except UpdateCancelled as exc:
                self.package_cancelled.emit(package.id, exc.output, True)
                self._emit_cancelled(self._packages[index + 1:])
                break
            self.package_finished.emit(package.id, ok, output, code)
            if self.recorded is not None:
                while not self.recorded.acquire(timeout=0.2) and not self._stop_requested:
                    pass
        self.all_finished.emit()

    def _emit_cancelled(self, packages: list[OutdatedPackage]) -> None:
        if self._cancel_requested:
            for package in packages:
                self.package_cancelled.emit(package.id, "", False)

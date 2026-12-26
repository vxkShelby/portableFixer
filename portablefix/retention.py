"""Client-data retention (review S8/P1): what the stick keeps about client PCs,
listed and - only on explicit confirmation - deleted.

Every run leaves, keyed by its run_id (a UTC timestamp + random suffix):
  Reports/<host>_<run_id>.{html,json}, pc_<run_id>_client.*, handoff zips
  Logs/<run_id>.jsonl, Logs/<run_id>_msi/
  Backups/<run_id>/ (registry hives, undo.ps1, item/state backups)
plus files not tied to one run: Logs/crash.log, native_crash*.log, qt.log
(dated by their mtime) and the
derived Reports/visits.{csv,html} (every client; listed with any purge).
and the m18 actions write to the root of the drive the app runs from:
  PortableFix_Backups/<PC>_<yyyyMMdd_HHmmss>/ (user files)
  PortableFix_ReinstallPrep/<PC>/<yyyyMMdd_HHmmss>_* (plain-text Wi-Fi keys, OEM key)

Only direct children of those folders are ever touched. Nothing is followed
through a junction or symlink: every entry is lstat-ed, a reparse point is
removed as the link itself, and a data folder that is itself a reparse point
is not scanned at all. Qt-free: the CLI, the window and the tests share it.
"""

import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import undo
from .history import CLIENT_SUFFIX
from .paths import system_tool
from .visits import _read_visit

STATE_FOLDERS = ("Reports", "Logs", "Backups")
STICK_BACKUPS = "PortableFix_Backups"
STICK_REINSTALL_PREP = "PortableFix_ReinstallPrep"
_RUN_ID = re.compile(r"(\d{8}T\d{6})-[0-9a-f]{8}")
_STICK_BACKUP = re.compile(r"^(?P<host>.+)_(?P<ts>\d{8}_\d{6})$")
_PREP_ENTRY = re.compile(r"^(?P<ts>\d{8}_\d{6})_")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_DIRECTORY = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10)
# Not per run: crash logs dated by mtime; visits.* summarise every run, so
# they go with any purge (`--visits` rebuilds them from what is left).
_UNDATED_LOGS = ("crash.log", "native_crash.log", "native_crash.prev.log", "qt.log")
_VISITS = ("visits.csv", "visits.html")


@dataclass
class Artefact:
    path: Path
    root: Path  # the data folder it is a direct child of
    when: datetime  # timezone-aware
    hostname: str  # "" when no report names the PC
    size: int
    # What lstat saw at listing time - (st_dev, st_ino) of the root and the
    # entry, and the root's real path - so purge() notices a swap since.
    identity: tuple = ()


def _identity(artefact: Artefact) -> tuple:
    root, entry = os.lstat(artefact.root), os.lstat(artefact.path)
    return (root.st_dev, root.st_ino, entry.st_dev, entry.st_ino, os.path.realpath(artefact.root))


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _is_dir(st: os.stat_result) -> bool:
    return stat.S_ISDIR(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _DIRECTORY)


def _real_dir(path: Path) -> bool:
    """An existing folder that is not a junction/symlink."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return _is_dir(st) and not _is_link(st)


def _size(path: Path) -> int:
    """Bytes under `path`; a link counts as nothing and is never entered."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if _is_link(st):
        return 0
    if not _is_dir(st):
        return st.st_size
    try:
        with os.scandir(path) as entries:
            return sum(_size(Path(e.path)) for e in entries)
    except OSError:
        return 0


def _children(folder: Path) -> list[Path]:
    if not _real_dir(folder):
        return []
    try:
        with os.scandir(folder) as entries:
            return [Path(e.path) for e in entries]
    except OSError:
        return []


def _run_hosts(reports: Path) -> dict[str, str]:
    """run_id -> computer name, from the technician's <host>_<run_id>.json."""
    hosts = {}
    for path in _children(reports):
        match = _RUN_ID.search(path.name)
        if not match or path.suffix != ".json" or path.stem.endswith(CLIENT_SUFFIX):
            continue
        run_id = match.group(0)
        visit = _read_visit(path) if path.is_file() and not path.is_symlink() else None
        host = visit.hostname if visit and visit.hostname else path.stem.removesuffix(f"_{run_id}")
        if host and host != path.stem:
            hosts[run_id] = host
    # A run without a report: every audit line carries the hostname.
    for path in _children(reports.parent / "Logs"):
        match = _RUN_ID.fullmatch(path.stem)
        if not match or path.suffix != ".jsonl" or match.group(0) in hosts or not _plain_file(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                # Bounded: a .jsonl with no newline would be read whole.
                host = json.loads(f.readline(65536)).get("hostname")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(host, str) and host:
            hosts[match.group(0)] = host
    return hosts


def _plain_file(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return not _is_dir(st) and not _is_link(st)


def _mtime_artefacts(root: Path, names: tuple) -> list[Artefact]:
    found = []
    for name in names:
        path = root / name
        # Empty: nothing to delete. This session's native_crash.log is held
        # open, so its purge could only fail with "Access is denied".
        if _plain_file(path) and os.lstat(path).st_size and not _held_open(path):
            found.append(Artefact(path, root, datetime.fromtimestamp(os.lstat(path).st_mtime, timezone.utc), "", 0))
    return found


def _held_open(path: Path) -> bool:
    # sys.modules, not an import: diagnostics pulls in Qt.
    log = getattr(sys.modules.get(f"{__package__}.diagnostics"), "_native_log", None)
    try:
        return log is not None and not log.closed and os.path.samefile(log.name, path)
    except OSError:
        return False


def _local(stamp: str) -> datetime | None:
    try:
        return datetime.strptime(stamp, "%Y%m%d_%H%M%S").astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def find_artefacts(state_dir: Path, stick_root: Path | None = None, *, older_than_days: int | None = None,
                   pc: str | None = None, keep_run_id: str = "", now: datetime | None = None) -> list[Artefact]:
    """Oldest-first client-data entries, filtered by age and/or computer name.
    `keep_run_id`: the window's own run, never offered for deletion."""
    found: list[Artefact] = []
    state_dir = Path(state_dir)
    hosts = _run_hosts(state_dir / "Reports")
    for name in STATE_FOLDERS:
        root = state_dir / name
        for path in _children(root):
            match = _RUN_ID.search(path.name)
            if not match or match.group(0) == keep_run_id:
                continue
            when = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            found.append(Artefact(path, root, when, hosts.get(match.group(0), ""), 0))
    found += _mtime_artefacts(state_dir / "Logs", _UNDATED_LOGS)
    if stick_root is not None:
        stick_root = Path(stick_root)
        root = stick_root / STICK_BACKUPS
        for path in _children(root):
            match = _STICK_BACKUP.match(path.name)
            when = _local(match.group("ts")) if match else None
            if when:
                found.append(Artefact(path, root, when, match.group("host"), 0))
        for root in _children(stick_root / STICK_REINSTALL_PREP):
            for path in _children(root):
                match = _PREP_ENTRY.match(path.name)
                when = _local(match.group("ts")) if match else None
                if when:
                    found.append(Artefact(path, root, when, root.name, 0))
    if older_than_days is not None:
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=older_than_days)
        found = [a for a in found if a.when < cutoff]
    if pc is not None:
        found = [a for a in found if a.hostname.casefold() == pc.strip().casefold()]
    if found:
        found += _mtime_artefacts(state_dir / "Reports", _VISITS)
    for artefact in found:
        artefact.size = _size(artefact.path)
        try:
            artefact.identity = _identity(artefact)
        except OSError:
            pass  # gone already; purge() refuses an artefact without one
    return sorted(found, key=lambda a: (a.when, str(a.path)))


def _remove(path: Path) -> None:
    """Delete `path` without following any junction/symlink inside it."""
    st = os.lstat(path)
    if _is_link(st):
        # The link itself, never what it points to.
        (os.rmdir if _is_dir(st) else os.unlink)(path)
        return
    if _is_dir(st):
        with os.scandir(path) as entries:
            children = [Path(e.path) for e in entries]
        # Swapped for a junction between the lstat and the listing: the
        # children would be someone else's files - touch none of them.
        # ponytail: a swap after this check is still a (tiny) race; closing it fully needs handle-relative deletes.
        again = os.lstat(path)
        if _is_link(again) or (again.st_dev, again.st_ino) != (st.st_dev, st.st_ino):
            raise OSError(f"{path} changed while being deleted")
        for child in children:
            _remove(child)
        try:
            os.rmdir(path)
        except PermissionError:
            # Read-only folder (Windows known folders, kept by robocopy in the
            # m18 backups). Re-checked first so a junction swapped in is never
            # touched; Python 3.12's chmod on Windows does not follow links.
            again = os.lstat(path)
            if _is_link(again) or (again.st_dev, again.st_ino) != (st.st_dev, st.st_ino):
                raise
            os.chmod(path, stat.S_IWRITE)
            os.rmdir(path)
        return
    try:
        os.unlink(path)
    except PermissionError:
        # A read-only file (copied from a client PC) refuses deletion on Windows.
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def purge(artefacts: list[Artefact]) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Delete what find_artefacts listed; (deleted, [(path, error)])."""
    deleted, failed = [], []
    for artefact in artefacts:
        # Re-checked right before deleting: the data folder must still be a
        # real folder (not a junction) holding this entry, and neither it,
        # any folder above it, nor the entry was swapped since the listing.
        try:
            same = bool(artefact.identity) and _identity(artefact) == artefact.identity
        except OSError:
            same = False
        if artefact.path.parent != artefact.root or not _real_dir(artefact.root) or not same:
            failed.append((artefact.path, "not inside a PortableFix data folder, or changed since it was listed"))
            continue
        try:
            _remove(artefact.path)
            deleted.append(artefact.path)
            if artefact.root.name == "Backups" and _RUN_ID.fullmatch(artefact.path.name):
                undo.forget_sha256(artefact.path.name)
        except OSError as exc:
            failed.append((artefact.path, str(exc)))
    for root in {a.root for a in artefacts if a.root.parent.name == STICK_REINSTALL_PREP}:
        try:
            root.rmdir()  # the <PC> folder, once empty - its name is client data too
        except OSError:
            pass
    return deleted, failed


def format_size(size: int) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def describe(artefact: Artefact) -> str:
    when = artefact.when.astimezone().strftime("%Y-%m-%d %H:%M")
    return f"{when}  {format_size(artefact.size):>9}  {artefact.hostname or '?'}  {artefact.path}"


def bitlocker_unprotected(path: Path, run=subprocess.run) -> bool | None:
    """True when the volume holding `path` is not BitLocker-protected, False
    when it is, None when that cannot be told (not elevated, no manage-bde,
    no drive letter). -ProtectionAsErrorLevel answers in the exit code (0
    protected, 1 not), so the localized text is never parsed."""
    drive = Path(path).drive
    exe = system_tool("manage-bde")
    if not re.fullmatch(r"[A-Za-z]:", drive) or not os.path.isfile(exe):
        return None
    try:
        result = run(
            [exe, "-status", drive, "-ProtectionAsErrorLevel"], capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: False, 1: True}.get(result.returncode)

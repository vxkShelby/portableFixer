import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QThread, Signal

from . import elevation, signing
from .sha256sums import _sha256_unless_stopped, compute_sha256, parse_sha256sums_text
from .version import APP_VERSION, is_newer, parse_version  # noqa: F401

# The Qt-free core lives in update_swap; these names are re-exported because
# main.py, the GUI and the tests have always reached them through updater.
from .update_swap import (  # noqa: F401
    DATA_ALLOWLIST,
    MANIFEST_EXE,
    REASON_BLOCKED,
    REASON_CANCELLED,
    REASON_EXITED,
    REASON_SPAWN_ERROR,
    REASON_TIMEOUT,
    SWAP_FOLDERS,
    UPDATE_STATUS_ABORTED,
    UPDATE_STATUS_HANDED_OFF,
    UPDATE_STATUS_IN_PROGRESS,
    UPDATE_STATUS_OK,
    UPDATE_STATUS_OK_SUMS_STALE,
    UPDATE_STATUS_ROLLBACK_FAILED,
    UPDATE_STATUS_ROLLED_BACK,
    STAGE_DIR_NAME,
    LaunchResult,
    StagedUpdate,
    UpdateStageCancelled,
    UpdateStageError,
    _remove_tree,
    latest_log_dir,
    launch_swap,
    stage_update,
    update_log_dir,
    update_status_path,
)

GITHUB_API_LATEST_RELEASE = "https://api.github.com/repos/vxkShelby/portableFixer/releases/latest"
# Shown with every update failure: the way out when the in-app update
# cannot work on this machine.
RELEASES_PAGE_URL = "https://github.com/vxkShelby/portableFixer/releases/latest"
_TRUSTED_DOWNLOAD_HOSTS = {"github.com", "objects.githubusercontent.com"}
# Where github.com sends a release asset download (a 302 since 2025); only
# allowed as a redirect target, never as an asset URL itself.
_TRUSTED_REDIRECT_HOSTS = _TRUSTED_DOWNLOAD_HOSTS | {"release-assets.githubusercontent.com"}
# urlretrieve has no timeout at all - a stalled connection hangs the download
# thread forever. This bounds each individual socket read/connect instead.
DOWNLOAD_TIMEOUT_SEC = 30
_DOWNLOAD_CHUNK_SIZE = 65536


def _is_trusted_download_url(url: str, hosts=_TRUSTED_DOWNLOAD_HOSTS) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in hosts


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to https on an allow-listed host (the signed
    manifest still decides; this keeps the download itself on GitHub)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_trusted_download_url(newurl, _TRUSTED_REDIRECT_HOSTS):
            raise urllib.error.HTTPError(newurl, code, "redirect to an untrusted host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_download(url: str, timeout: float):
    return urllib.request.build_opener(_TrustedRedirectHandler).open(url, timeout=timeout)


def _asset_url(assets, name: str) -> str | None:
    """browser_download_url of the first asset called name (case-insensitive)
    that has one. Malformed entries (not a mapping, no str name, no str URL)
    are skipped instead of failing the whole check; the URL is still checked
    against the allow-list by the caller."""
    for asset in assets if isinstance(assets, list) else ():
        if isinstance(asset, dict) and isinstance(asset.get("name"), str) and asset["name"].lower() == name:
            url = asset.get("browser_download_url")
            if isinstance(url, str) and url:
                return url
    return None


def _trusted(url: str | None) -> bool:
    try:
        return bool(url) and _is_trusted_download_url(url)
    except ValueError:  # urlparse: a malformed bracketed host
        return False


class UpdateVerificationError(Exception):
    pass


class UpdateDownloadCancelled(Exception):
    """The app is closing - the partial download was deleted."""


@dataclass
class UpdateInfo:
    version: str
    package_url: str
    sha256_url: str | None
    notes: str


@dataclass(frozen=True)
class UpdateCheckFailed:
    """The check itself did not work (offline, GitHub error, a newer release
    without a usable package) - not the same as "nothing newer"."""
    reason: str


def check_for_update(current_version: str, timeout: float = 5.0) -> UpdateInfo | UpdateCheckFailed | None:
    """UpdateInfo for a newer release, None when this is the latest, and
    UpdateCheckFailed when that could not be told."""
    try:
        req = urllib.request.Request(
            GITHUB_API_LATEST_RELEASE,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "PortableFix-Updater"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tag = data.get("tag_name", "")
        if not tag:
            return UpdateCheckFailed("release without a tag")
        if not is_newer(tag, current_version):
            return None
        assets = data.get("assets", [])
        package_url = _asset_url(assets, "portablefix-portable.zip")
        if not _trusted(package_url):
            return UpdateCheckFailed("newer release without a trusted package")
        sha256_url = _asset_url(assets, "portablefix-portable.zip.sha256")
        if not _trusted(sha256_url):
            sha256_url = None  # download_update refuses to install without it
        return UpdateInfo(
            version=tag.lstrip("vV"),
            package_url=package_url,
            sha256_url=sha256_url,
            notes=data.get("body", ""),
        )
    except Exception as exc:
        return UpdateCheckFailed(type(exc).__name__)


def download_update(
    info: UpdateInfo,
    dest_dir: Path,
    on_progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Path:
    # Fail closed: a release published without a .sha256 asset (CI mishap, or
    # a tampered release that simply omits it) must not be trusted silently -
    # an unverified zip is about to be swapped in as the running application.
    if not info.sha256_url:
        raise UpdateVerificationError("Release has no SHA256 manifest - refusing to install.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / "PortableFix-update.zip"
    try:
        with _open_download(info.package_url, timeout=DOWNLOAD_TIMEOUT_SEC) as resp, zip_path.open("wb") as f:
            try:
                total = int(resp.getheader("Content-Length") or 0)
            except (TypeError, ValueError):
                # A missing/malformed header means unknown size, not fatal -
                # the caller shows an indeterminate progress bar instead.
                total = 0
            downloaded = 0
            while True:
                # Checked per chunk: closing the app must not have to wait
                # for (or destroy the thread of) a 55 MB download.
                if should_stop is not None and should_stop():
                    raise UpdateDownloadCancelled()
                chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None:
                    on_progress(downloaded, total)
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    try:
        with _open_download(info.sha256_url, timeout=10) as resp:
            raw_manifest = resp.read()
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    # Research G32: the .sha256 sits in the same release as the zip, so
    # whoever can replace one can replace both - only the release key's
    # signature ties the hash to PortableFix. Fail closed like a missing asset.
    signed = signing.verified_body(raw_manifest)
    if signed is None:
        zip_path.unlink(missing_ok=True)
        raise UpdateVerificationError("SHA256 manifest is not signed with the PortableFix release key - refusing to install.")
    manifest = signed.decode("utf-8", errors="replace").split()
    # An empty or garbled manifest must fail as a verification error (which
    # the UI reports), not an IndexError, and never be compared as-is.
    expected = manifest[0].lower() if manifest else ""
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        zip_path.unlink(missing_ok=True)
        raise UpdateVerificationError("SHA256 manifest is empty or malformed - refusing to install.")
    _verify_zip_sha256(zip_path, expected, should_stop)
    return zip_path


def _verify_zip_sha256(zip_path: Path, expected: str, should_stop) -> None:
    try:
        actual = _sha256_unless_stopped(zip_path, should_stop)
    except OSError:
        zip_path.unlink(missing_ok=True)
        raise
    if actual is None:
        zip_path.unlink(missing_ok=True)
        raise UpdateDownloadCancelled()
    if actual.lower() != expected:
        zip_path.unlink(missing_ok=True)
        raise UpdateVerificationError("Downloaded package does not match expected SHA256.")


_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")


def copy_local_update(
    source_zip: Path,
    expected_sha256: str,
    dest_dir: Path,
    on_progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Path:
    """The developer switch's stand-in for download_update: copies a local
    release zip into dest_dir and verifies it the same way. A copy, because
    staging deletes the zip it was given."""
    if not _SHA256_HEX.fullmatch(expected_sha256 or ""):
        raise UpdateVerificationError("--sha256 must be the 64-digit hex SHA256 of the zip - refusing to install.")
    source_zip = Path(source_zip)
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / "PortableFix-update.zip"
    try:
        total = source_zip.stat().st_size
        copied = 0
        with source_zip.open("rb") as src, zip_path.open("wb") as dst:
            while True:
                if should_stop is not None and should_stop():
                    raise UpdateDownloadCancelled()
                chunk = src.read(_DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
                copied += len(chunk)
                if on_progress is not None:
                    on_progress(copied, total)
    except BaseException:
        zip_path.unlink(missing_ok=True)
        raise
    _verify_zip_sha256(zip_path, expected_sha256.lower(), should_stop)
    return zip_path


# Deliberately just the classic UAC-virtualized legacy-app roots (this is
# what actually fools a naive write-probe), not every conceivable protected
# path. A custom folder an admin locked down by hand isn't virtualized, so
# is_writable()'s own write-then-read-back probe already fails on it
# correctly without needing to be listed here - this list only needs to
# cover the paths where that probe can be silently fooled.
_PROTECTED_ROOT_ENV_VARS = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData", "WinDir")


def needs_elevation_for_update(directory: Path) -> bool:
    # A non-admin process's writes under Program Files/Windows are often
    # silently redirected by UAC file virtualization to
    # %LOCALAPPDATA%\VirtualStore\... instead of actually failing - a naive
    # write-then-read-back probe in is_writable() would "succeed" against
    # that shadow copy while the real target stays untouched, and the swap
    # script (running as powershell.exe, which is NOT virtualized) then
    # fails for real on every rename. Rather than trying to out-clever
    # virtualization, refuse outright when installed under a protected
    # system path and not elevated.
    if elevation.is_admin():
        return False
    try:
        resolved = str(directory.resolve()).casefold()
    except OSError:
        resolved = str(directory).casefold()
    for env_var in _PROTECTED_ROOT_ENV_VARS:
        root = os.environ.get(env_var)
        if not root:
            continue
        root = root.rstrip("\\").casefold()
        if resolved == root or resolved.startswith(root + "\\"):
            return True
    return False


def is_writable(directory: Path) -> bool:
    if needs_elevation_for_update(directory):
        return False
    probe = directory / ".update_write_test"
    try:
        if not directory.exists():
            return False
        probe.write_text("x", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def recover_interrupted_swap(install_dir: Path) -> list[str]:
    """Puts back any App/Modules/Vendor folder that an interrupted update
    swap (USB stick pulled, power lost) left behind only as X.old. Runs at
    startup, before modules load. App.old itself can only be restored by
    PortableFix.cmd - without App\\ there is no exe to run this - so in
    practice this covers Modules/Vendor. Returns the restored folder names."""
    restored = []
    for name in SWAP_FOLDERS:
        live = install_dir / name
        backup = install_dir / f"{name}.old"
        try:
            if backup.is_dir() and not live.exists():
                backup.rename(live)
                restored.append(name)
        except OSError:
            continue
    return restored


def finish_interrupted_swap(install_dir: Path) -> bool | None:
    """A swap killed (power loss, logoff) after it renamed the new App into
    place but before it copied the package's Data files leaves the new exe
    next to the OLD signed manifest: every module blocked, and the stage - the
    only copy of the right files - about to be deleted by
    cleanup_update_leftovers, because its version is now the running one. When
    the stage's signed manifest names the exe that is running, the remaining
    renames and the Data copies are finished here. True when they were, False
    when there is nothing to finish, None when it failed and a later start can
    try again (a file locked by an antivirus). Before
    recover_interrupted_swap, which would put the old folders back."""
    stage_dir = Path(install_dir) / STAGE_DIR_NAME
    try:
        roots = [p for p in stage_dir.iterdir() if p.is_dir()]
        if len(roots) != 1 or (roots[0] / "App").exists():
            return False
        data = roots[0] / "Data"
        signed = signing.verified_body((data / "SHA256SUMS").read_bytes())
        if signed is None:
            return False
        manifest = parse_sha256sums_text(signed.decode("utf-8"))
        if compute_sha256(Path(install_dir) / "App" / "PortableFix.exe") != manifest.get(MANIFEST_EXE):
            return False
        for name in SWAP_FOLDERS[1:]:
            staged, live, backup = roots[0] / name, Path(install_dir) / name, Path(install_dir) / f"{name}.old"
            if staged.exists():
                if live.exists():  # put back by an earlier start
                    if backup.exists():
                        _remove_tree(backup)
                    live.rename(backup)
                staged.rename(live)
            elif not live.exists():
                return False
        for name in DATA_ALLOWLIST:
            if (data / name).is_file():
                shutil.copyfile(data / name, Path(install_dir) / "Data" / name)
    except (FileNotFoundError, UnicodeDecodeError):
        return False
    except OSError:
        return None
    return True


def swap_in_progress(install_dir: Path) -> bool:
    """The last swap script never got to its outcome. Leaves the status for
    consume_update_status, the window's."""
    try:
        text = update_status_path(install_dir).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    return text.strip() == UPDATE_STATUS_IN_PROGRESS


def consume_update_status(install_dir: Path) -> str | None:
    """Reads and deletes the status the last swap script left behind, so each
    outcome is reported exactly once. A status that cannot be deleted
    (write-protected stick) is a leftover that would be reported at every
    start, so it is not reported at all."""
    path = update_status_path(install_dir)
    try:
        status = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return None
    try:
        path.unlink()
    except OSError:
        return None
    return status or None


def update_status_message_key(status: str | None, restored: list[str]) -> str | None:
    """i18n key describing the last update's outcome, or None when there's
    nothing to tell (no update ran, or it succeeded cleanly)."""
    if status == UPDATE_STATUS_ROLLBACK_FAILED:
        return "update_status_rollback_failed"
    if status == UPDATE_STATUS_IN_PROGRESS or restored:
        return "update_status_interrupted"
    if status in (UPDATE_STATUS_ABORTED, UPDATE_STATUS_ROLLED_BACK):
        return "update_status_failed"
    if status == UPDATE_STATUS_HANDED_OFF:
        # The app handed off and quit, but the swap never even started
        # working - it was killed or died after proving it was running.
        return "update_status_incomplete"
    if status == UPDATE_STATUS_OK_SUMS_STALE:
        return "update_status_sums_stale"
    return None


_DAY_SEC = 24 * 3600
_LOG_KEEP_SEC = 14 * _DAY_SEC
# Everything launch_swap and the swap script write into update_log_dir().
_UPDATE_LOG_PATTERNS = ("launch_*.txt", "popen_launch_*.log", "update_log_*.txt", "swap_*.ps1", "swap_*.json", "swap_*.marker")


def _age_sec(path: Path, now: float) -> float:
    try:
        return now - path.stat().st_mtime
    except OSError:
        return 0.0


def _stage_version(stage_dir: Path) -> str | None:
    try:
        version = (stage_dir / "version.txt").read_text(encoding="utf-8").strip() or None
        if version is not None:
            parse_version(version)  # an unparsable version is treated as none: the stage is removed
        return version
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def cleanup_update_leftovers(
    install_dir: Path,
    *,
    temp_dir: Path | None = None,
    log_dir: Path | None = None,
    current_version: str | None = None,
    now: float | None = None,
) -> list[Path]:
    """Removes what earlier update attempts left behind: download folders,
    a stage that can no longer be installed, old launch/update logs and the
    generated scripts of versions up to 1.11. Called at startup only, after
    main() made sure no swap is running. Best effort; returns what it
    removed."""
    now = time.time() if now is None else now
    current_version = current_version or APP_VERSION
    if temp_dir is None:
        try:
            temp_dir = Path(tempfile.gettempdir())
        except OSError:
            temp_dir = None
    if log_dir is None:
        log_dir = update_log_dir()
    candidates: list[Path] = []
    if temp_dir is not None:
        # A failed or abandoned download; a live one belongs to this very
        # process and cannot exist yet at startup.
        candidates += [p for p in temp_dir.glob("PortableFixUpdate_*") if _age_sec(p, now) > _DAY_SEC]
        # The generated swap scripts of <= 1.11.x, never cleaned up by them.
        candidates += list(temp_dir.glob("portablefix_update_*.ps1"))
    stage_dir = Path(install_dir) / STAGE_DIR_NAME
    # finish_interrupted_swap still needs the stage of a swap that is not finished.
    if stage_dir.exists() and not swap_in_progress(install_dir):
        version = _stage_version(stage_dir)
        if _age_sec(stage_dir, now) > _DAY_SEC or version is None or not is_newer(version, current_version):
            candidates.append(stage_dir)
    if log_dir is not None:
        for pattern in _UPDATE_LOG_PATTERNS:
            candidates += [p for p in log_dir.glob(pattern) if _age_sec(p, now) > _LOG_KEEP_SEC]
    removed = []
    for path in candidates:
        try:
            _remove_tree(path)
        except OSError:
            continue
        removed.append(path)
    return removed


class UpdateCheckRunner(QThread):
    check_finished = Signal(object)

    def __init__(self, current_version: str, parent=None):
        super().__init__(parent)
        self._current_version = current_version
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        info = check_for_update(self._current_version)
        self.check_finished.emit(info)


class UpdateDownloadRunner(QThread):
    """Downloads the release zip - or, for the developer switch, copies a
    local one (local_zip plus its SHA256) - and verifies it."""

    download_finished = Signal(object, str)
    progress = Signal(int, int)

    def __init__(
        self, info: UpdateInfo, dest_dir: Path, parent=None,
        local_zip: Path | None = None, local_sha256: str = "",
    ):
        super().__init__(parent)
        self._info = info
        self._dest_dir = dest_dir
        self._local_zip = local_zip
        self._local_sha256 = local_sha256
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        try:
            if self._local_zip is not None:
                path = copy_local_update(
                    self._local_zip, self._local_sha256, self._dest_dir,
                    on_progress=self.progress.emit, should_stop=self.isInterruptionRequested,
                )
            else:
                path = download_update(
                    self._info, self._dest_dir,
                    on_progress=self.progress.emit, should_stop=self.isInterruptionRequested,
                )
            self.download_finished.emit(path, "")
        except Exception as exc:
            self.download_finished.emit(None, str(exc) or type(exc).__name__)


class UpdateStageRunner(QThread):
    """Extracting and hashing ~130 MB on a slow USB stick takes a while -
    off the GUI thread, interruptible so closing the app never has to wait
    for it (or destroy it while it runs)."""

    stage_finished = Signal(object, str)
    progress = Signal(int, int)

    def __init__(self, zip_path: Path, install_dir: Path, version: str | None = None, parent=None):
        super().__init__(parent)
        self._zip_path = zip_path
        self._install_dir = install_dir
        self._version = version
        self.finished.connect(self.deleteLater)

    def _emit_progress(self, done: int, total: int) -> None:
        # The signal carries C ints; a package over 2 GB is reported in KiB.
        if total > 0x7FFFFFFF:
            done, total = done >> 10, total >> 10
        self.progress.emit(done, total)

    def run(self) -> None:
        try:
            staged = stage_update(
                self._zip_path, self._install_dir,
                should_stop=self.isInterruptionRequested, progress=self._emit_progress, version=self._version,
            )
        except Exception as exc:
            # Anything else escaping run() would end the thread without a
            # signal and leave the GUI waiting forever.
            self.stage_finished.emit(None, str(exc) or type(exc).__name__)
            return
        self.stage_finished.emit(staged, "")


class UpdateLaunchRunner(QThread):
    """Waits (up to update_swap.HANDSHAKE_TIMEOUT_SEC) for the swap script to
    prove it is running. Emits a LaunchResult; on ok the caller must quit
    right away - the script is waiting for this process to exit."""

    launch_finished = Signal(object)

    def __init__(self, staged: StagedUpdate, install_dir: Path, parent=None):
        super().__init__(parent)
        self._staged = staged
        self._install_dir = install_dir
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        try:
            result = launch_swap(self._staged, self._install_dir, should_stop=self.isInterruptionRequested)
        except Exception as exc:
            result = LaunchResult(ok=False, reason=REASON_SPAWN_ERROR, detail=f"{type(exc).__name__}: {exc}")
        self.launch_finished.emit(result)

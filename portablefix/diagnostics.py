import faulthandler
import http.client
import json
import os
import re
import sys
import time
import traceback
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from .audit_log import audit_log_path
from .paths import os_version_text

BUG_REPORT_URL = "https://github.com/vxkShelby/portableFixer/issues/new"
# The deployed server/report-relay Worker; "" hides "Send report".
REPORT_RELAY_URL = "https://portablefix-report-relay.portablefix.workers.dev"


def crash_log_path(base_dir: Path) -> Path:
    return base_dir / "Logs" / "crash.log"


# Set by main() once the window exists (the hook is installed before it):
# called with no arguments, at most once per _NOTICE_INTERVAL_SEC, so a slot
# that fails every tick does not flood the status bar.
_gui_notifier = None
_last_notice = float("-inf")
_NOTICE_INTERVAL_SEC = 10.0


def set_gui_notifier(notifier) -> None:
    global _gui_notifier
    _gui_notifier = notifier


def _notify_gui() -> None:
    global _last_notice
    now = time.monotonic()
    if _gui_notifier is None or now - _last_notice < _NOTICE_INTERVAL_SEC:
        return
    _last_notice = now
    try:
        _gui_notifier()
    except Exception:  # noqa: BLE001 - reporting a crash must not crash
        pass


def install_excepthook(base_dir: Path) -> None:
    """Uncaught exceptions in a --noconsole build vanish silently otherwise -
    this is the only place they'd ever be recorded."""
    previous_hook = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb) -> None:
        write_crash_log(base_dir, exc_value, exc_tb)
        _notify_gui()
        previous_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook


def write_crash_log(base_dir: Path, exc: BaseException, tb=None) -> None:
    """Also used for exceptions main() catches itself: those end in a
    "Startup failed" dialog and never reach sys.excepthook, so without this
    the only trace of why the app wouldn't start was that dialog's text."""
    try:
        path = crash_log_path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now(timezone.utc).isoformat()} ---\n")
            f.write(f"{os_version_text()}\n")
            traceback.print_exception(type(exc), exc, tb or exc.__traceback__, file=f)
            f.write("\n")
    except OSError:
        pass


def native_crash_log_path(base_dir: Path) -> Path:
    return base_dir / "Logs" / "native_crash.log"


def qt_log_path(base_dir: Path) -> Path:
    return base_dir / "Logs" / "qt.log"


_QT_LOG_MAX_BYTES = 512 * 1024
_native_log = None  # kept open: faulthandler writes to its file descriptor


def install_native_logging(base_dir: Path) -> None:
    """P-8: a native crash (access violation in Qt or a driver DLL) and Qt's
    own warnings, including the qFatal before an abort, left no trace in a
    --noconsole build. The last session's crash trace is kept as
    native_crash.prev.log; qt.log restarts once it passes the cap. Local
    files only: nothing is sent anywhere."""
    global _native_log
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    native, qt_log = native_crash_log_path(base_dir), qt_log_path(base_dir)
    try:
        native.parent.mkdir(parents=True, exist_ok=True)
        if native.is_file() and native.stat().st_size:
            os.replace(native, native.with_name("native_crash.prev.log"))
        _native_log = native.open("w", encoding="utf-8")
        # Only the failing thread: walking the others while they run reads freed frames. COM raises
        # harmless 0x8001010D when a screen reader looks in, and that walk crashed the app (0xC000041D).
        faulthandler.enable(file=_native_log, all_threads=False)
        if qt_log.is_file() and qt_log.stat().st_size > _QT_LOG_MAX_BYTES:
            qt_log.unlink()
    except OSError:
        return
    written = 0
    logged = (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg)

    def handler(mode, context, message) -> None:
        nonlocal written
        if mode not in logged:
            return
        line = f"{datetime.now(timezone.utc).isoformat()} {mode.name}: {message}\n"
        if sys.stderr is not None:
            try:
                sys.stderr.write(line)  # what Qt's default handler would have shown (CI, a console run)
            except (OSError, ValueError):
                pass
        if written + len(line) > _QT_LOG_MAX_BYTES and mode != QtMsgType.QtFatalMsg:
            return
        try:
            # Opened per line: never held open, so a purge can delete it, and
            # closed before a qFatal aborts right after this returns.
            with qt_log.open("a", encoding="utf-8") as f:
                f.write(line)
            written += len(line)
        except OSError:
            pass

    qInstallMessageHandler(handler)


_REPORT_FRAMES = 15
_REPORT_MESSAGE_LIMIT = 1000  # a longer one pushed the source lines out of the report
# From where a path starts to the end of the line. Where it ends cannot be told
# apart from the text around it (spaces, apostrophes, a second path), so all goes.
_PATHS = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\|(?<![\w:/])//(?=[\w?.])|\bfile:/+)[^\n]*")
# A file name that ends the line stays. One with a space may be a client's, and
# a folder ("Firma s.r.o") has none of these endings.
_LAST_FILE = re.compile(
    r"""[\\/]([^\\/\s'"]+\.(?:bat|cmd|csv|dat|db|dll|exe|html|inf|ini|json|jsonl|log|md|msi|ps1|py|pyd|qss|reg|sys|tmp|txt|xml|yaml|yml|zip))['")\].,;:]*\s*$""",
    re.I,
)
_URL_REPORT_LIMIT = 4000  # a longer "new issue" URL is refused by GitHub or cut by the browser


def _mask_path(match: re.Match) -> str:
    """Folders name clients and companies; only a file name stays."""
    name = _LAST_FILE.search(match[0])
    return "<path>\\" + name[1] if name else "<path>"


def error_report(version: str, exc: BaseException) -> str:
    """What a user can paste or file about `exc`: the version, Windows, the
    source lines it went through (file names only, no folders and no values)
    and the message with personal data masked."""
    from . import redaction

    try:
        mask = redaction.local_profile_names() + redaction.local_account_names()
        message = redaction.redact_text(str(exc), (), mask, redaction.local_hostnames())
        # Folders outside C:\Users name clients and companies too.
        message = _PATHS.sub(_mask_path, message)[:_REPORT_MESSAGE_LIMIT]
    except Exception:  # noqa: BLE001 - reporting a crash must not crash
        message = "(message left out: it could not be checked for personal data)"
    frames = traceback.extract_tb(exc.__traceback__)[-_REPORT_FRAMES:]
    where = "".join(f"  {Path(f.filename).name}:{f.lineno} in {f.name}\n" for f in frames)
    return f"PortableFix {version}\n{os_version_text()}\n{type(exc).__name__}: {message}\n{where}"


def send_report(version: str, report: str) -> bool:
    """Posts `report` to the relay, on the user's click only. False when it
    did not arrive; https only."""
    if not REPORT_RELAY_URL.startswith("https://"):
        return False
    request = urllib.request.Request(
        REPORT_RELAY_URL,
        # Not \\u-escaped: that could push a non-English message past the relay's size cap.
        data=json.dumps({"version": version, "report": report[:_URL_REPORT_LIMIT]}, ensure_ascii=False).encode("utf-8", "replace"),
        headers={"Content-Type": "application/json", "User-Agent": "PortableFix"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - https checked above
            return response.status == 201
    except (OSError, ValueError, http.client.HTTPException):
        return False


def build_bug_report_url(version: str, report: str = "") -> str:
    """GitHub issues are English-only by convention, so the pre-filled
    title/body stay untranslated regardless of the app's UI language."""
    title = f"Bug report (v{version})"
    body = (
        "Describe what happened. Do not attach the diagnostics zip here - "
        "this tracker is public and the zip may still hold machine details; "
        f"share it privately if asked.\n\nOS: {os_version_text()}"
    )
    if report:
        body += (
            "\n\nThis issue is public: read the error report below and remove any names before you submit."
            f"\n\nError report:\n```\n{report[:_URL_REPORT_LIMIT]}\n```"
        )
    query = urlencode({"title": title, "body": body})
    return f"{BUG_REPORT_URL}?{query}"


_DIAG_README = """PortableFix diagnostics export
==============================
Personal data (user names, addresses, serial numbers, Wi-Fi names) is masked
in every file. The computer name and other machine details are not - share
this zip privately, never on a public issue tracker.

Files:
{members}
"""


def _current_run_id(base_dir: Path) -> str:
    # The newest audit log is the run in progress when the caller does not say.
    try:
        logs = [p for p in (base_dir / "Logs").glob("*.jsonl") if p.is_file()]
    except OSError:
        return ""
    return max(logs, key=lambda p: p.stat().st_mtime).stem if logs else ""


def collect_members(base_dir: Path, run_id: str | None = None) -> list[tuple[str, bytes]]:
    """The redacted files an export of this run holds: crash.log plus the
    run's audit log and report. Other clients' runs on the same stick never
    appear (research G20). `run_id` None = the newest audit log."""
    from . import handoff, redaction, report

    run_id = run_id or _current_run_id(base_dir)
    mask = redaction.local_profile_names() + redaction.local_account_names()
    hosts = redaction.local_hostnames()
    members: list[tuple[str, bytes]] = []
    crash = crash_log_path(base_dir)
    if crash.is_file():
        text = crash.read_text(encoding="utf-8", errors="replace")
        members.append(("Logs/crash.log", redaction.redact_text(text, (), mask, hosts).encode("utf-8")))
    for extra in (native_crash_log_path(base_dir), native_crash_log_path(base_dir).with_name("native_crash.prev.log"),
                  qt_log_path(base_dir)):
        if extra.is_file() and extra.stat().st_size:
            text = extra.read_text(encoding="utf-8", errors="replace")
            members.append((f"Logs/{extra.name}", redaction.redact_text(text, (), mask, hosts).encode("utf-8")))
    audit = audit_log_path(base_dir, run_id) if run_id else None
    if audit is not None and audit.is_file():
        members.append((f"Logs/{audit.name}", handoff._redacted_audit_log(audit, [], mask, hosts)))
    for json_path in sorted((base_dir / "Reports").glob(f"*_{run_id}.json")) if run_id else []:
        data = handoff._load_report_json(json_path)
        if data is None:
            continue
        redacted = report.redact_report_data(data, mask)
        # The technician's <hostname>_<run> file is read, but the export names
        # its redacted copy without the computer name.
        stem = f"pc_{run_id}"
        members.append((f"Reports/{stem}.json", json.dumps(redacted, indent=2, ensure_ascii=False).encode("utf-8")))
        if json_path.with_suffix(".html").is_file():
            members.append((f"Reports/{stem}.html", report.render_report_html(redacted).encode("utf-8")))
    return members


def export_diagnostics_zip(base_dir: Path, dest_path: Path, run_id: str | None = None) -> None:
    """Write collect_members() to a zip (every file redacted)."""
    members = collect_members(base_dir, run_id)
    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README_DIAGNOSTICS.txt", _DIAG_README.format(members="\n".join(name for name, _ in members)))
        for name, payload in members:
            zf.writestr(name, payload)

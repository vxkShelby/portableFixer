import json
import sys
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from portablefix.diagnostics import (
    build_bug_report_url,
    crash_log_path,
    export_diagnostics_zip,
    install_excepthook,
)


def test_build_bug_report_url_points_at_github_issues_with_title_and_body():
    url = build_bug_report_url("1.10.0")

    parsed = urlparse(url)
    assert parsed.netloc == "github.com"
    assert parsed.path == "/vxkShelby/portableFixer/issues/new"

    query = parse_qs(parsed.query)
    assert "1.10.0" in query["title"][0]
    assert "diagnostics" in query["body"][0].lower()
    assert "privately" in query["body"][0]


def _write_run(base, run_id, output):
    (base / "Logs").mkdir(exist_ok=True)
    entry = {"timestamp": "2026-01-01T00:00:00+00:00", "module_id": "m01", "action_id": "a", "command": "x",
             "exit_code": 0, "output": output, "dry_run": False, "hostname": "PC", "run_id": run_id}
    (base / "Logs" / f"{run_id}.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
    (base / "Reports").mkdir(exist_ok=True)
    data = {"run_id": run_id, "hostname": "PC", "language": "en", "generated_at": "2026-01-01T00:00:00+00:00",
            "os": "Windows", "snapshot_before": {}, "snapshot_after": {}, "actions": [dict(entry, label="A", risk="SAFE")],
            "requires_restart": [], "module_summary": [], "job": {}, "events": [], "restore_points": []}
    (base / "Reports" / f"PC_{run_id}.json").write_text(json.dumps(data), encoding="utf-8")
    (base / "Reports" / f"PC_{run_id}.html").write_text(f"<html>{output}</html>", encoding="utf-8")


def test_export_diagnostics_zip_holds_only_the_current_run_redacted(tmp_path, monkeypatch):
    monkeypatch.setattr("portablefix.redaction.local_profile_names", lambda: [])
    monkeypatch.setattr("portablefix.redaction.local_account_names", lambda: [])
    _write_run(tmp_path, "run1", "C:\\Users\\jan\\x SSID : Home5G")
    _write_run(tmp_path, "run2", "old C:\\Users\\jan\\x SSID : Home5G")
    (tmp_path / "Logs" / "crash.log").write_text("Traceback C:\\Users\\jan\\app.py", encoding="utf-8")

    dest = tmp_path / "out.zip"
    export_diagnostics_zip(tmp_path, dest, run_id="run1")

    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
        texts = {n: zf.read(n).decode("utf-8") for n in names}
    assert names == {"README_DIAGNOSTICS.txt", "Logs/crash.log", "Logs/run1.jsonl",
                     "Reports/pc_run1.json", "Reports/pc_run1.html"}
    for name, text in texts.items():
        assert "jan" not in text, name
        assert "Home5G" not in text, name
    assert "Logs/run1.jsonl" in texts["README_DIAGNOSTICS.txt"]
    assert "<user>" in texts["Logs/crash.log"]
    assert "&lt;ssid&gt;" in texts["Reports/pc_run1.html"]


def test_export_diagnostics_zip_defaults_to_the_newest_run(tmp_path, monkeypatch):
    monkeypatch.setattr("portablefix.redaction.local_profile_names", lambda: [])
    _write_run(tmp_path, "run1", "a")
    _write_run(tmp_path, "run2", "b")
    import os
    os.utime(tmp_path / "Logs" / "run1.jsonl", (1, 1))

    dest = tmp_path / "out.zip"
    export_diagnostics_zip(tmp_path, dest)

    with zipfile.ZipFile(dest) as zf:
        assert "Logs/run2.jsonl" in zf.namelist()
        assert "Logs/run1.jsonl" not in zf.namelist()


def test_export_diagnostics_zip_skips_missing_folders(tmp_path):
    dest = tmp_path / "out.zip"
    export_diagnostics_zip(tmp_path, dest)

    with zipfile.ZipFile(dest) as zf:
        assert zf.namelist() == ["README_DIAGNOSTICS.txt"]


def test_install_excepthook_writes_crash_log_and_calls_previous_hook(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: calls.append(a))

    install_excepthook(tmp_path)
    try:
        raise ValueError("boom")
    except ValueError:
        sys.excepthook(*sys.exc_info())

    assert calls, "previous excepthook was not called"
    log_text = crash_log_path(tmp_path).read_text(encoding="utf-8")
    assert "ValueError: boom" in log_text


def test_write_crash_log_records_a_caught_exception(tmp_path):
    # main() catches startup exceptions itself (they never reach
    # sys.excepthook) - this is what keeps a trace of them on disk.
    from portablefix.diagnostics import write_crash_log

    try:
        raise RuntimeError("startup exploded")
    except RuntimeError as exc:
        write_crash_log(tmp_path, exc)

    log_text = crash_log_path(tmp_path).read_text(encoding="utf-8")
    assert "RuntimeError: startup exploded" in log_text
    assert "Traceback" in log_text


def test_excepthook_notifies_the_window_once_per_interval(tmp_path, monkeypatch):
    from portablefix import diagnostics

    notices = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(diagnostics, "_last_notice", float("-inf"))
    monkeypatch.setattr(diagnostics, "_gui_notifier", None)
    install_excepthook(tmp_path)
    hook = sys.excepthook

    try:
        raise ValueError("before the window exists")
    except ValueError as exc:
        hook(type(exc), exc, exc.__traceback__)  # no notifier yet: only the log
    diagnostics.set_gui_notifier(lambda: notices.append(1))
    for _ in range(3):
        try:
            raise ValueError("slot failed")
        except ValueError as exc:
            hook(type(exc), exc, exc.__traceback__)

    assert notices == [1]  # rate-limited
    assert crash_log_path(tmp_path).read_text(encoding="utf-8").count("Traceback") == 4


def test_excepthook_survives_a_failing_notifier(tmp_path, monkeypatch):
    from portablefix import diagnostics

    def broken():
        raise RuntimeError("window gone")

    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(diagnostics, "_last_notice", float("-inf"))
    monkeypatch.setattr(diagnostics, "_gui_notifier", broken)
    install_excepthook(tmp_path)
    try:
        raise ValueError("x")
    except ValueError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
    assert crash_log_path(tmp_path).is_file()


def test_native_logging_keeps_the_last_crash_and_writes_qt_warnings(tmp_path):
    # P-8: Qt warnings (and the qFatal before an abort) and native crashes
    # reach Logs\ instead of vanishing in the --noconsole build.
    import faulthandler

    from PySide6.QtCore import qInstallMessageHandler, qWarning

    from portablefix import diagnostics

    (tmp_path / "Logs").mkdir()
    diagnostics.native_crash_log_path(tmp_path).write_text("Windows fatal exception: access violation", encoding="utf-8")
    try:
        diagnostics.install_native_logging(tmp_path)
        qWarning("QThread: Destroyed while thread is still running")
    finally:
        qInstallMessageHandler(None)
        faulthandler.disable()
        diagnostics._native_log.close()
    assert "access violation" in (tmp_path / "Logs" / "native_crash.prev.log").read_text(encoding="utf-8")
    assert diagnostics.native_crash_log_path(tmp_path).read_text(encoding="utf-8") == ""
    assert "QtWarningMsg: QThread: Destroyed" in diagnostics.qt_log_path(tmp_path).read_text(encoding="utf-8")


def test_native_logging_never_walks_the_stacks_of_running_threads(tmp_path):
    # UI Automation makes COM raise 0x8001010D, which it handles itself. Dumping every
    # thread for it read frames in use by other threads and crashed the app at start.
    import ctypes
    import faulthandler
    import threading

    from PySide6.QtCore import qInstallMessageHandler

    from portablefix import diagnostics

    done = threading.Event()
    other = threading.Thread(target=done.wait)
    other.start()
    try:
        diagnostics.install_native_logging(tmp_path)
        with pytest.raises(OSError):  # ctypes catches it, as COM does
            ctypes.WinDLL("kernel32").RaiseException(0x8001010D, 0, 0, None)
    finally:
        done.set()
        other.join()
        qInstallMessageHandler(None)
        faulthandler.disable()
        diagnostics._native_log.close()
    log = diagnostics.native_crash_log_path(tmp_path).read_text(encoding="utf-8")
    assert "0x8001010d" in log and "test_diagnostics.py" in log
    assert "threading.py" not in log


def test_error_report_names_the_source_line_without_folders_or_personal_data(monkeypatch):
    from portablefix import redaction
    from portablefix.diagnostics import error_report

    monkeypatch.setattr(redaction, "local_profile_names", lambda users_dir=None: ["Jozef"])
    monkeypatch.setattr(redaction, "local_account_names", lambda: [])
    monkeypatch.setattr(redaction, "local_hostnames", lambda: ["DESKTOP-ABC123"])
    try:
        raise TypeError(r"bad value in C:\Users\Jozef\x.json on DESKTOP-ABC123")
    except TypeError as exc:
        report = error_report("1.2.3", exc)
    assert "PortableFix 1.2.3" in report and "TypeError: bad value in" in report
    assert "test_diagnostics.py:" in report
    assert "Jozef" not in report and "DESKTOP-ABC123" not in report
    assert str(Path(__file__).parent) not in report

    body = parse_qs(urlparse(build_bug_report_url("1.2.3", report + "x" * 9000)).query)["body"][0]
    assert "TypeError" in body and len(body) < 4500
    # The pre-filled issue says who will be able to read it.
    assert "public" in body.split("```")[0].split("OS:")[1]


def test_send_report_posts_only_to_a_configured_https_relay(monkeypatch):
    from portablefix import diagnostics

    posted = []

    class Response:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(diagnostics.urllib.request, "urlopen", lambda request, timeout: posted.append(request) or Response())
    for url in ("", "http://relay.example/"):
        monkeypatch.setattr(diagnostics, "REPORT_RELAY_URL", url)
        assert diagnostics.send_report("1.2.3", "boom") is False
    assert posted == []
    monkeypatch.setattr(diagnostics, "REPORT_RELAY_URL", "https://relay.example/")
    assert diagnostics.send_report("1.2.3", "boom") is True
    assert json.loads(posted[0].data) == {"version": "1.2.3", "report": "boom"}
    assert diagnostics.send_report("1.2.3", "\u017e" * 9000) is True
    assert len(posted[-1].data) < 16 * 1024  # the relay's MAX_BYTES

    def unreachable(request, timeout):
        raise OSError("offline")

    monkeypatch.setattr(diagnostics.urllib.request, "urlopen", unreachable)
    assert diagnostics.send_report("1.2.3", "boom") is False


def test_error_report_drops_folder_names_and_keeps_the_source_lines_of_a_long_message():
    from portablefix.diagnostics import error_report

    try:
        raise PermissionError(13, "Permission denied", r"E:\Klienti\Firma Horvath sro\Data\settings.json")
    except PermissionError as exc:
        report = error_report("1.2.3", exc)
    assert "Horvath" not in report and "Klienti" not in report and "settings.json" in report
    try:
        raise ValueError("\u017e" * 9000)
    except ValueError as exc:
        report = error_report("1.2.3", exc)
    assert "test_diagnostics.py:" in report and len(report) < 2000


@pytest.mark.parametrize("message", [
    r"cannot open C:\Data\FirmaNovak",
    repr(r"D:\Klienti\FirmaNovak"),
    r'"E:\Zakazky\Firma Novak s.r.o" is in use',
    r"\\server\share\FirmaNovak",
    "//server/share/FirmaNovak",
    r"C:\Users\x\O'Brien\FirmaNovak: access denied",
    r"cannot copy C:\Temp\a to D:\Klienti\FirmaNovak",
    r"robocopy C:\Temp D:\Klienti\FirmaNovak /E",
    r"C:\A;D:\Klienti\FirmaNovak",
    r"C:\Klienti\James' Bakery\FirmaNovak",
    r"D:\Clients' files\FirmaNovak\x.yaml: error",
    r"C:\Data\FirmaNovak does not contain config.json",
    r"D:\Klienti\Firma Novak.json",
    r"\\?\UNC\server\share\FirmaNovak",
    "file://server/share/FirmaNovak",
    "file:///C:/Klienti/FirmaNovak",
])
def test_error_report_drops_a_path_that_ends_in_a_folder(message):
    from portablefix.diagnostics import error_report

    report = error_report("1.2.3", ValueError(message))
    assert "Novak" not in report and "<path>" in report


def test_error_report_keeps_web_addresses():
    from portablefix.diagnostics import error_report

    report = error_report("1.2.3", ValueError("no answer from https://api.github.com/repos"))
    assert "https://api.github.com/repos" in report

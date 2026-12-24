"""GUI side of the Windows diagnostics in the client package (G19).

A module of its own (not test_gui_main_window.py) so these run without a
real batch: the reports are faked, the summary dialog is built directly.
Only the report commands are faked - any other Popen (none is expected
here) still goes to the real subprocess.
"""

import json
import os
import socket
import subprocess
import time
import zipfile

import pytest

from PySide6.QtWidgets import QCheckBox, QDialog, QFileDialog, QLabel, QMessageBox, QPushButton

from portablefix import handoff
from portablefix.gui.mw_reports import PackageDialog
from reports_page import reports_buttons, reports_page

RUN_ID = "20260924T100000-abcd"
REPORT_COMMANDS = {os.path.basename(spec.argv[0]).lower() for spec in handoff.DIAGNOSTIC_REPORTS}
_REAL_POPEN = subprocess.Popen


class _FakeReport:
    """A report command that writes a small file and exits 0 - or, while
    `hang` is set, never exits until it is killed."""

    calls: list = []
    procs: list = []
    hang = False

    def __new__(cls, argv, *args, **kwargs):
        if os.path.basename(str(argv[0])).lower().removesuffix(".exe") not in REPORT_COMMANDS:
            return _REAL_POPEN(argv, *args, **kwargs)
        return object.__new__(cls)

    def __init__(self, argv, stdin=None, stdout=None, stderr=None, creationflags=0):
        type(self).calls.append(list(argv))
        type(self).procs.append(self)
        self.killed = False
        if hasattr(stdout, "write"):
            stdout.write(b"data")
        else:
            out_path = next(a for a in argv[1:] if a.count(os.sep) > 1)
            with open(out_path, "wb") as fh:
                fh.write(b"data")

    def wait(self, timeout=None):
        if type(self).hang and not self.killed:
            # Like a real wait: sleep the poll interval, do not spin.
            time.sleep(min(timeout or 0, 0.05))
            raise subprocess.TimeoutExpired("fake", timeout)
        return 0

    def kill(self):
        self.killed = True


@pytest.fixture
def fake_reports(monkeypatch, patch_popen):
    _FakeReport.calls = []
    _FakeReport.procs = []
    _FakeReport.hang = False
    patch_popen(handoff, _FakeReport)
    # The fake has no real PID for taskkill /T (tests/test_handoff.py covers
    # the real tree kill); a real Popen that is not a report keeps it.
    real_kill_tree = handoff.kill_process_tree
    monkeypatch.setattr(
        handoff, "kill_process_tree",
        lambda proc, **kw: proc.kill() if isinstance(proc, _FakeReport) else real_kill_tree(proc, **kw),
    )
    monkeypatch.setattr(handoff, "_has_battery", lambda: True)
    monkeypatch.setattr(handoff, "_find_winget", lambda: None)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda parent, title, default, filters: (default, filters))
    yield _FakeReport
    # Torn down before qtbot closes the window: a test that failed while
    # `hang` was set would otherwise block closeEvent's wait forever.
    _FakeReport.hang = False


def _window(make_window, dry_run=False):
    host = socket.gethostname()
    data = {"run_id": RUN_ID, "generated_at": "2026-09-24T10:00:00+00:00", "actions": [{"exit_code": 0, "dry_run": dry_run}]}
    return make_window(dry_run=dry_run, run_id=RUN_ID, files={
        f"Reports/{host}_{RUN_ID}.json": json.dumps(data),
        f"Reports/{host}_{RUN_ID}.html": "<html></html>",
    })


def _package(tmp_path):
    return tmp_path / "Reports" / f"PortableFix_{socket.gethostname()}_{RUN_ID}.zip"


def _history_handoff_button(window):
    assert reports_page(window).keys() == [(socket.gethostname(), RUN_ID)]
    return reports_buttons(window)["Save client package"]


@pytest.fixture(autouse=True)
def package_dialog(monkeypatch):
    """The package dialog, answered with Save: set ["diagnostics"] to tick
    "Add Windows diagnostics"; ["paths"] are the paths it offered."""
    state = {"diagnostics": False, "paths": []}

    def answer(dialog):
        state["paths"].append(dialog.path_edit.text())
        dialog.diagnostics_checkbox.setChecked(state["diagnostics"])
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PackageDialog, "exec", answer)
    return state


def _wait_idle(qtbot, window):
    qtbot.waitUntil(lambda: window._handoff_runner is None, timeout=10000)


def test_diagnostics_checkboxes_are_off_by_default_and_off_runs_no_report(tmp_path, fake_reports, make_window):
    window = _window(make_window)
    # No tick on any page: each package asks in its own dialog.
    assert window.findChildren(QCheckBox, "handoffDiagnostics") == []
    # The results dialog asks through the package dialog: the tick is off
    # every time one opens, and no longer sits between the buttons.
    window._show_batch_summary(tmp_path / "report.html")
    assert window._summary_dialog.findChildren(QCheckBox, "handoffDiagnostics") == []
    package_dialog = PackageDialog(tmp_path / "x.zip", language="en", redact=False)
    assert not package_dialog.diagnostics_checkbox.isChecked()
    assert package_dialog.diagnostics_checkbox.objectName() == "handoffDiagnostics"
    assert window._t("package_not_redacted") in [label.text() for label in package_dialog.findChildren(QLabel)]
    assert package_dialog.confirm_button.isEnabled()
    package_dialog.path_edit.setText(" ")
    assert not package_dialog.confirm_button.isEnabled() and not package_dialog.reason_label.isHidden()

    _history_handoff_button(window).click()

    # Unticked: built at once on the GUI thread, no report ran.
    assert window._handoff_runner is None
    assert fake_reports.calls == []
    with zipfile.ZipFile(_package(tmp_path)) as zf:
        assert not any(n.startswith("diagnostics/") for n in zf.namelist())


def test_reports_page_package_collects_diagnostics_in_worker_with_dry_run_note(
        qtbot, tmp_path, fake_reports, make_window, package_dialog):
    window = _window(make_window, dry_run=True)
    package_dialog["diagnostics"] = True

    _history_handoff_button(window).click()

    assert window._handoff_runner is not None
    _wait_idle(qtbot, window)
    with zipfile.ZipFile(_package(tmp_path)) as zf:
        names = set(zf.namelist())
    assert {"diagnostics/README.txt", "diagnostics/systeminfo.csv", "diagnostics/msinfo32.nfo"} <= names
    console = window.console.toPlainText()
    assert window._t("handoff_diag_dry_run_note") in console
    assert window._t("handoff_diag_started") in console
    assert window._t("handoff_saved").format(path=_package(tmp_path)) in console
    assert not window._handoff_folder_button.isHidden()


def test_package_dialog_tick_collects_diagnostics(qtbot, tmp_path, fake_reports, make_window, monkeypatch):
    window = _window(make_window)
    window._show_batch_summary(tmp_path / "report.html")
    dialog = window._summary_dialog
    [button] = [b for b in dialog.findChildren(QPushButton) if b.text() == "Save client package"]

    def answer(package_dialog):
        assert package_dialog.path_edit.text() == str(_package(tmp_path))
        package_dialog.diagnostics_checkbox.setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PackageDialog, "exec", answer)

    button.click()

    assert window._handoff_runner is not None
    _wait_idle(qtbot, window)
    with zipfile.ZipFile(_package(tmp_path)) as zf:
        assert "diagnostics/README.txt" in zf.namelist()
    # Not in DRY-RUN: no note about it.
    assert window._t("handoff_diag_dry_run_note") not in window.console.toPlainText()


def test_second_diagnostics_package_is_refused_while_one_runs(
        qtbot, tmp_path, fake_reports, monkeypatch, make_window, package_dialog):
    window = _window(make_window)
    fake_reports.hang = True
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: infos.append(text))
    package_dialog["diagnostics"] = True
    button = _history_handoff_button(window)

    button.click()
    first = window._handoff_runner
    qtbot.waitUntil(lambda: bool(fake_reports.procs), timeout=5000)
    button.click()

    # Told to wait (the tick is chosen in the dialog, so it was asked); the
    # first one untouched.
    assert infos == [window._t("handoff_diag_busy")]
    assert len(package_dialog["paths"]) == 2
    assert window._handoff_runner is first and first.isRunning()
    fake_reports.hang = False
    _wait_idle(qtbot, window)
    assert _package(tmp_path).is_file()


def test_handoff_result_with_deleted_summary_dialog_uses_main_window(make_window, monkeypatch):
    from shiboken6 import Shiboken

    window = _window(make_window)
    dialog = QDialog(window)
    Shiboken.delete(dialog)
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "exec", lambda box: warnings.append((box.parent(), box.text() + box.detailedText()))
    )

    window._on_handoff_result(None, "failed", OSError("USB gone"), dialog)

    # The dialog closed during the minutes the reports took: the message
    # goes to the main window instead of crashing on a deleted parent.
    assert len(warnings) == 1
    parent, text = warnings[0]
    assert parent is window and "USB gone" in text
    assert window._t("handoff_failed") in window.console.toPlainText()


def test_cancelled_handoff_result_shows_nothing(make_window):
    window = _window(make_window)
    # conftest fails the test on any message box.
    window._on_handoff_result(None, "cancelled", "", None)
    assert window._handoff_runner is None


def test_closing_window_stops_diagnostics_and_kills_report(qtbot, tmp_path, fake_reports, make_window, package_dialog):
    window = _window(make_window)
    fake_reports.hang = True
    package_dialog["diagnostics"] = True
    _history_handoff_button(window).click()
    runner = window._handoff_runner
    qtbot.waitUntil(lambda: bool(fake_reports.procs), timeout=5000)
    started = time.monotonic()
    window.close()
    elapsed = time.monotonic() - started

    # Not the rest of msinfo32's 5-minute timeout: interrupted within a poll.
    assert elapsed < 5
    try:
        assert not runner.isRunning()
    except RuntimeError:
        pass  # already deleted by finished->deleteLater: it has ended
    assert fake_reports.procs[-1].killed
    # A stopped collection writes no zip at all.
    assert not _package(tmp_path).exists()


@pytest.fixture
def export_stubs(monkeypatch):
    """Stub the redaction/zip work and every dialog; record the calls."""
    from PySide6.QtGui import QDesktopServices

    from portablefix import diagnostics

    rec = {"questions": [], "exports": [], "urls": [], "answers": [QMessageBox.Yes, QMessageBox.No], "dest": ""}
    monkeypatch.setattr(
        diagnostics, "collect_members", lambda base, run_id=None: [(f"Logs/{run_id}.jsonl", b"x"), ("Reports/r.json", b"y")]
    )
    monkeypatch.setattr(diagnostics, "export_diagnostics_zip", lambda base, dest, run_id=None: rec["exports"].append((dest, run_id)))

    def question(parent, title, text, buttons, default):
        rec["questions"].append((text, buttons, default))
        return rec["answers"].pop(0)

    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (rec["dest"], ""))
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: rec["urls"].append(url.toString()))
    return rec


def test_export_diagnostics_confirms_with_members_and_defaults_to_no(export_stubs, make_window):
    window = _window(make_window)
    export_stubs["answers"] = [QMessageBox.No]
    window._on_export_diagnostics_clicked()
    [(text, buttons, default)] = export_stubs["questions"]
    assert default == QMessageBox.No
    assert f"Logs/{RUN_ID}.jsonl" in text and "Reports/r.json" in text
    assert "review" in text and "masked" in text
    assert export_stubs["exports"] == []


def test_export_diagnostics_is_scoped_to_run_and_offers_folder_without_opening_an_issue(tmp_path, export_stubs, make_window):
    window = _window(make_window)
    dest = tmp_path / "out" / "d.zip"
    export_stubs["dest"] = str(dest)
    window._on_export_diagnostics_clicked()
    assert export_stubs["exports"] == [(dest, RUN_ID)]
    saved_text, _, saved_default = export_stubs["questions"][1]
    assert str(dest) in saved_text and saved_default == QMessageBox.No
    # The user said No to "Open folder": nothing was opened, in particular no issue URL.
    assert export_stubs["urls"] == []


def test_export_diagnostics_open_folder_opens_only_the_folder(tmp_path, export_stubs, make_window):
    window = _window(make_window)
    dest = tmp_path / "out" / "d.zip"
    export_stubs["dest"] = str(dest)
    export_stubs["answers"] = [QMessageBox.Yes, QMessageBox.Yes]
    window._on_export_diagnostics_clicked()
    [url] = export_stubs["urls"]
    assert url.startswith("file:") and "github" not in url and url.endswith("/out")

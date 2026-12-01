"""Settings menu entry "Purge client data..." (review S8/P1): lists by age and
PC, warns without BitLocker, deletes only after the confirmation."""

import socket

from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox

from portablefix import retention
from portablefix.settings import Settings

OLD = "20200101T000000-aaaaaaaa"
CURRENT = "20200101T000000-cccccccc"  # the window's own run, as old as OLD


def _report(tmp_path):
    host = socket.gethostname()
    (tmp_path / "Reports").mkdir()
    (tmp_path / "Reports" / f"{host}_{OLD}.json").write_text('{"hostname": "%s", "actions": []}' % host, "utf-8")
    (tmp_path / "Backups" / OLD).mkdir(parents=True)


def _open(window, monkeypatch, answer):
    # Never the real drive root of the test machine: no stick folders.
    find = retention.find_artefacts
    monkeypatch.setattr(retention, "find_artefacts", lambda state, _stick, **kw: find(state, None, **kw))
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: True)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answer)
    seen = {}

    def run(dialog):
        seen["labels"] = [w.text() for w in dialog.findChildren(QLabel)]
        seen["listing"] = dialog.findChild(QPlainTextEdit).toPlainText()
        dialog.findChild(QSpinBox).setValue(0)
        dialog.findChild(QCheckBox).setChecked(True)
        seen["filtered"] = dialog.findChild(QPlainTextEdit).toPlainText()
        next(b for b in dialog.findChildren(QPushButton) if b.text() == "Delete…").click()
        return 0

    monkeypatch.setattr(QDialog, "exec", run)
    next(a for a in window._settings_menu.actions() if a.text() == "Purge client data…").trigger()
    return seen


def test_purge_lists_warns_and_deletes_after_yes(tmp_path, monkeypatch, make_window):
    window = make_window(Settings(language="en"), run_id=CURRENT)
    _report(tmp_path)
    (tmp_path / "Backups" / "OTHER" / "x").mkdir(parents=True)
    (tmp_path / "Logs").mkdir()
    (tmp_path / "Logs" / f"{CURRENT}.jsonl").write_text("{}", "utf-8")
    seen = _open(window, monkeypatch, QMessageBox.StandardButton.Yes)
    assert any("not BitLocker-protected" in text for text in seen["labels"])
    assert OLD in seen["listing"] and CURRENT not in seen["listing"]
    assert seen["filtered"].count(OLD) == 2
    assert not (tmp_path / "Backups" / OLD).exists()
    assert (tmp_path / "Logs" / f"{CURRENT}.jsonl").exists() and (tmp_path / "Backups" / "OTHER").exists()


def test_purge_no_deletes_nothing(tmp_path, monkeypatch, make_window):
    window = make_window(Settings(language="en"))
    _report(tmp_path)
    _open(window, monkeypatch, QMessageBox.StandardButton.No)
    assert (tmp_path / "Backups" / OLD).exists()

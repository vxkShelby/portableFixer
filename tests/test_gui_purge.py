"""Reports page, "More" menu entry "Purge client data..." (review S8/P1): lists by age and
PC, warns without BitLocker, deletes only the ticked items, after the review gate."""

import socket
from pathlib import Path

from reports_page import reports_action

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QMessageBox, QSpinBox, QTreeWidget

from portablefix import retention
from portablefix.settings import Settings

OLD = "20200101T000000-aaaaaaaa"
CURRENT = "20200101T000000-cccccccc"  # the window's own run, as old as OLD


def _report(tmp_path):
    host = socket.gethostname()
    (tmp_path / "Reports").mkdir()
    (tmp_path / "Reports" / f"{host}_{OLD}.json").write_text('{"hostname": "%s", "actions": []}' % host, "utf-8")
    (tmp_path / "Backups" / OLD).mkdir(parents=True)


def _open(window, monkeypatch, answer, untick_last=False):
    # Never the real drive root of the test machine: no stick folders.
    find = retention.find_artefacts
    monkeypatch.setattr(retention, "find_artefacts", lambda state, _stick, **kw: find(state, None, **kw))
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: True)
    # The gate is confirm_dialog.ask; conftest routes an irreversible one here.
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: asked.append(text) or answer)
    seen = {"asked": asked}

    def rows(dialog):
        tree = dialog.findChild(QTreeWidget)
        return [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]

    def run(dialog):
        seen["labels"] = [w.text() for w in dialog.findChildren(QLabel)]
        seen["listing"] = " ".join(item.text(2) for item in rows(dialog))
        dialog.findChild(QSpinBox).setValue(0)
        dialog.findChild(QCheckBox).setChecked(True)
        seen["filtered"] = [item.text(2) for item in rows(dialog)]
        assert all(item.checkState(0) == Qt.CheckState.Checked for item in rows(dialog))
        if untick_last:
            rows(dialog)[-1].setCheckState(0, Qt.CheckState.Unchecked)
        seen["kept"] = [item.text(2) for item in rows(dialog) if item.checkState(0) != Qt.CheckState.Checked]
        delete = dialog.confirm_button
        seen["button"] = delete.text()
        delete.click()
        seen["after"] = [w.text() for w in dialog.findChildren(QLabel)]
        return 0

    monkeypatch.setattr(QDialog, "exec", run)
    reports_action(window, "Purge client data…").trigger()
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
    assert len([path for path in seen["filtered"] if OLD in path]) == 2
    assert seen["button"] == window._t("purge_delete_count").format(count=2)
    # The gate shows what the button will delete, then the result stays in the dialog.
    assert len(seen["asked"]) == 1 and seen["asked"][0].count(OLD) == 2
    assert window._t("purge_done").format(deleted=2, failed=0) in seen["after"]
    assert not (tmp_path / "Backups" / OLD).exists()
    assert (tmp_path / "Logs" / f"{CURRENT}.jsonl").exists() and (tmp_path / "Backups" / "OTHER").exists()


def test_purge_no_deletes_nothing(tmp_path, monkeypatch, make_window):
    window = make_window(Settings(language="en"))
    _report(tmp_path)
    _open(window, monkeypatch, QMessageBox.StandardButton.No)
    assert (tmp_path / "Backups" / OLD).exists()


def test_an_unticked_item_survives_the_purge(tmp_path, monkeypatch, make_window):
    window = make_window(Settings(language="en"), run_id=CURRENT)
    _report(tmp_path)
    seen = _open(window, monkeypatch, QMessageBox.StandardButton.Yes, untick_last=True)
    [kept] = seen["kept"]
    assert len(seen["filtered"]) == 2 and kept not in seen["asked"][0]
    assert Path(kept).exists()
    assert [Path(path).exists() for path in seen["filtered"] if path != kept] == [False]

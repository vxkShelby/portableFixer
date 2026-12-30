"""WP-D: the shared confirmation, the undo entry point, cancel feedback and
error boxes (design review F3, F6, F8, F11)."""

import hashlib
import json
import socket

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import (
    QApplication, QDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
)

from portablefix.audit_log import audit_log_path
from reports_page import reports_buttons, reports_page
from portablefix.gui import main_window as mw
from portablefix import i18n
from portablefix.gui import confirm_dialog
from portablefix.gui.confirm_dialog import ConfirmDialog, ask, choose
from portablefix.undo import create_undo_script

_TEXT = "Really uninstall (3)?\n\n• <b>A</b>\n… and 2 more\n\nCannot be undone."


def _dialog(**options):
    return ConfirmDialog(
        "Uninstall?", _TEXT, "Uninstall (3)", language="en", risk="DESTRUCTIVE",
        listed="• <b>A</b>\n… and 2 more", lines=["<b>A</b>", "B", "C"], **options,
    )


def test_confirm_dialog_names_the_verb_defaults_to_cancel_and_lists_every_item(qtbot):
    dialog = _dialog()
    qtbot.addWidget(dialog)
    assert dialog.confirm_button.text() == "Uninstall (3)"
    assert dialog.cancel_button.isDefault() and not dialog.confirm_button.isDefault()
    # The log's text is capped; the list shows all of them, as plain text.
    assert [dialog.items_view.item(row).text() for row in range(dialog.items_view.count())] == ["<b>A</b>", "B", "C"]
    assert dialog.items_view.focusPolicy() & Qt.FocusPolicy.TabFocus
    labels = {w.text(): w for w in dialog.findChildren(QLabel)}
    for part in ("Really uninstall (3)?", "Cannot be undone."):
        assert labels[part].textFormat() == Qt.TextFormat.PlainText
    assert any("Irreversible" in text for text in labels)
    assert dialog.accessibleDescription() == _TEXT


def test_enter_and_escape_do_not_confirm(qtbot):
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Escape):
        dialog = _dialog()
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.keyClick(dialog, key)
        assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected


@pytest.mark.parametrize("button, expected", [("confirm_button", True), ("cancel_button", False)])
def test_ask_is_true_only_for_the_confirm_button(qtbot, monkeypatch, button, expected):
    def run(dialog):
        getattr(dialog, button).click()
        return dialog.result()

    monkeypatch.setattr(ConfirmDialog, "exec", run)
    assert ask(None, "t", "Sure?", "Do it", language="en") is expected


def test_the_acknowledgement_tick_gates_confirm_and_the_reason_line_says_why(qtbot):
    dialog = _dialog(acknowledge=i18n.translate("confirm_ack_irreversible", "en"))
    qtbot.addWidget(dialog)
    dialog.show()
    reason = i18n.translate("confirm_reason_tick", "en")
    assert not dialog.ack_checkbox.isChecked() and not dialog.confirm_button.isEnabled()
    # The tick's words are a wrapping label next to it; a click on them ticks it.
    assert dialog.ack_checkbox.accessibleName() == i18n.translate("confirm_ack_irreversible", "en")
    words = next(w for w in dialog.findChildren(QLabel) if w.text() == dialog.ack_checkbox.accessibleName())
    qtbot.mouseClick(words, Qt.MouseButton.LeftButton)
    assert dialog.ack_checkbox.isChecked()
    dialog.ack_checkbox.setChecked(False)
    assert dialog.reason_label.isVisible() and dialog.reason_label.text() == reason
    assert dialog.confirm_button.accessibleDescription() == reason
    # Not even a programmatic accept gets past an unticked box.
    dialog.accept()
    assert dialog.isVisible()

    dialog.ack_checkbox.setChecked(True)
    assert dialog.confirm_button.isEnabled() and not dialog.reason_label.isVisible()
    # An outside reason wins over the tick, and lifting it does not untick the gate.
    dialog.set_blocked("Needs administrator rights")
    assert not dialog.confirm_button.isEnabled() and dialog.reason_label.text() == "Needs administrator rights"
    dialog.ack_checkbox.setChecked(False)
    dialog.set_blocked("")
    assert not dialog.confirm_button.isEnabled() and dialog.reason_label.text() == reason
    assert dialog.cancel_button.isDefault()


def test_facts_notices_and_live_strip_are_on_screen_and_in_the_description(qtbot):
    strip = confirm_dialog.facts("en", "made first", "", "may be needed", "about 4 min")
    assert strip == ["Restore point: made first", "Undo: none", "Restart: may be needed", "about 4 min"]
    dialog = _dialog(
        facts=strip, live=True, heading="Uninstall 3 programs",
        notices=[(confirm_dialog.BLOCKER, "BitLocker is on"), (confirm_dialog.INFO, "Takes a while")],
    )
    qtbot.addWidget(dialog)
    labels = {w.text(): w for w in dialog.findChildren(QLabel)}
    assert labels["  |  ".join(strip)].objectName() == "dialogFacts"
    blocker = labels[i18n.translate("review_blocker", "en") + ": BitLocker is on"]
    assert (blocker.objectName(), blocker.property("kind")) == ("dialogNotice", "blocker")
    assert labels["Takes a while"].property("kind") == "info"
    assert labels[i18n.translate("live_mode_banner", "en")].objectName() == "liveModeBanner"
    assert "Uninstall 3 programs" in labels
    assert dialog.accessibleDescription() == "\n".join([_TEXT, *strip, blocker.text(), "Takes a while"])
    # Live means the confirm really changes the PC: the red button.
    assert dialog.confirm_button.property("dryrun") == "false"
    assert _dialog().confirm_button.property("dryrun") == "true"


def test_the_footer_stays_on_screen_with_200_rows_and_the_list_can_be_refilled(qtbot):
    dialog = ConfirmDialog(
        "Uninstall?", "Really?\n\nLIST\n\nCannot be undone.", "Uninstall", language="sk", listed="LIST",
        lines=[f"Program {n}" for n in range(200)], acknowledge=i18n.translate("confirm_ack_irreversible", "sk"),
    )
    qtbot.addWidget(dialog)
    dialog.show()
    available = dialog.screen().availableGeometry()
    assert dialog.height() <= available.height() and confirm_dialog.MEDIUM <= dialog.width() <= 1040
    # The list scrolls its own rows; the body around it does not need to.
    qtbot.waitUntil(lambda: dialog.items_view.verticalScrollBar().maximum() > 0, timeout=5000)
    assert dialog.findChild(QScrollArea).verticalScrollBar().maximum() == 0
    assert dialog.items_view.count() == 200
    for widget in (dialog.confirm_button, dialog.cancel_button, dialog.ack_checkbox, dialog.reason_label):
        assert dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight())), widget
    secondary = dialog.add_secondary("Check again")
    secondary.click()
    assert dialog.isVisible() and not secondary.isDefault() and dialog.cancel_button.isDefault()
    dialog.set_lines(["one.exe, 12"])
    assert dialog.items_view.count() == 1 and dialog.items_view.item(0).text() == "one.exe, 12"


@pytest.mark.parametrize("as_command", [True, False])
def test_a_command_of_thousands_of_characters_is_shown_whole_and_the_footer_stays(qtbot, as_command):
    # A per-user uninstall entry: the command comes from the client's registry.
    command = '"C:\\Users\\client\\AppData\\Local\\App\\uninstall.exe" /S ' + "/x" * 3000 + " --end-marker"
    text = f"Run this command as administrator?\n\n{command}\n\nIt runs with your rights."
    dialog = ConfirmDialog(
        "Uninstall", text, "Run the command", language="en", risk="DESTRUCTIVE",
        command=command if as_command else "",
    )
    qtbot.addWidget(dialog)
    dialog.show()
    boxes = dialog.findChildren(QPlainTextEdit)
    assert len(boxes) == 1 and boxes[0].isReadOnly() and command in boxes[0].toPlainText()
    assert boxes[0].wordWrapMode() == QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
    assert boxes[0].accessibleName() and boxes[0].focusPolicy() & Qt.FocusPolicy.TabFocus
    # Wrapped inside the box, never wider than it: no part is off to the right.
    block = boxes[0].document().findBlock(boxes[0].toPlainText().index("--end-marker"))
    lines = [block.layout().lineAt(n) for n in range(block.layout().lineCount())]
    assert len(lines) > 10 and max(line.naturalTextWidth() for line in lines) <= boxes[0].viewport().width()
    assert boxes[0].verticalScrollBar().maximum() > 0
    assert not any("--end-marker" in label.text() for label in dialog.findChildren(QLabel))
    available = dialog.screen().availableGeometry()
    assert dialog.height() <= available.height() and dialog.width() <= min(1040, available.width())
    for widget in (boxes[0], dialog.confirm_button, dialog.cancel_button):
        assert dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight())), widget
    assert dialog.cancel_button.isDefault() and dialog.accessibleDescription() == text


def test_a_body_taller_than_the_screen_scrolls_and_the_footer_does_not(qtbot):
    text = "\n\n".join(f"Paragraph {n}: " + "word " * 60 for n in range(60))
    dialog = ConfirmDialog("Long", text, "Go on", language="en", acknowledge="I understand")
    qtbot.addWidget(dialog)
    dialog.show()
    scroll = dialog.findChild(QScrollArea)
    assert dialog.height() <= dialog.screen().availableGeometry().height()
    assert scroll.verticalScrollBar().maximum() > 0 and scroll.accessibleName() == "Long"
    assert not scroll.horizontalScrollBar().isVisible()
    for widget in (dialog.confirm_button, dialog.cancel_button, dialog.reason_label):
        assert dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight())), widget
    # The tick is at the end of the body: it can be scrolled to.
    scroll.ensureWidgetVisible(dialog.ack_checkbox)
    assert scroll.viewport().rect().contains(dialog.ack_checkbox.mapTo(scroll.viewport(), dialog.ack_checkbox.rect().center()))


def test_a_notice_decides_nothing_and_shows_its_output_whole(qtbot):
    from portablefix.gui.confirm_dialog import NoticeDialog

    output = "\n".join(f"line {n} " + "x" * 300 for n in range(400))
    dialog = NoticeDialog("Preview: Flush DNS", "Nothing was changed.", language="en", output=output, parent=None)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.confirm_button is None and dialog.cancel_button.text() == i18n.translate("dialog_close", "en")
    assert dialog.cancel_button.isDefault()
    assert dialog.output_view.isReadOnly() and dialog.output_view.toPlainText() == output
    assert dialog.height() <= dialog.screen().availableGeometry().height()
    assert dialog.rect().contains(dialog.cancel_button.mapTo(dialog, dialog.cancel_button.rect().bottomRight()))
    dialog.copy_button.click()
    assert QApplication.clipboard().text() == output and dialog.isVisible()
    # A check mark for a moment; a screen reader keeps hearing what the button does.
    label = i18n.translate("notice_copy", "en")
    assert dialog.copy_button.text() == "✓" and dialog.copy_button.accessibleName() == label
    qtbot.waitUntil(lambda: dialog.copy_button.text() == label, timeout=5000)
    # Enter and accept() close nothing as "yes": there is no yes.
    dialog.accept()
    assert dialog.isVisible()
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Rejected

    plain = NoticeDialog("Restart needed", "Restart the PC to continue.", language="sk", warning=True)
    qtbot.addWidget(plain)
    assert plain.output_view is None and plain.cancel_button.text() == i18n.translate("dialog_close", "sk")
    labels = {w.text(): w for w in plain.findChildren(QLabel)}
    assert labels["Restart the PC to continue."].property("kind") == "warning"


def _history_window(make_window, tmp_path):
    files = {}
    for run_id, day in (("run_with", 1), ("run_without", 2)):
        data = {"run_id": run_id, "generated_at": f"2026-09-0{day}T10:00:00+00:00",
                "actions": [{"exit_code": 0, "dry_run": False}]}
        files[f"Reports/{socket.gethostname()}_{run_id}.json"] = json.dumps(data)
    create_undo_script(tmp_path, "run_with", steps=["Undo-One"], irreversible=["Gone for good"])
    create_undo_script(tmp_path, "run_without", irreversible=["Gone for good"])
    return make_window(run_id="run_now", files=files)


def test_history_offers_undo_only_for_a_run_with_something_to_undo(make_window, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    window = _history_window(make_window, tmp_path)
    page = reports_page(window)
    host = socket.gethostname()
    assert set(page.keys()) == {(host, "run_with"), (host, "run_without")}
    page.tree.setCurrentItem(page.item((host, "run_without")))
    assert window._t("history_undo") not in reports_buttons(window)
    page.tree.setCurrentItem(page.item((host, "run_with")))
    button = reports_buttons(window)[window._t("history_undo")]
    assert "2026-09-01" in button.accessibleName()

    button.click()

    dialog = window._undo_dialog
    script = dialog.findChild(QPlainTextEdit)
    assert script.isReadOnly() and "Undo-One" in script.toPlainText() and "Gone for good" in script.toPlainText()
    # "What it does": the steps and what cannot be reverted, without reading PowerShell.
    outline = dialog.findChild(QListWidget)
    lines = [outline.item(i).text().strip() for i in range(outline.count())]
    assert lines == [
        window._t("undo_view_reverted").format(count=1), "1. Undo-One",
        window._t("undo_view_not_reverted").format(count=1), "Gone for good",
    ]
    path = tmp_path / "Backups" / "run_with" / "undo.ps1"
    command = dialog.findChild(QLineEdit).text()
    assert str(path) in command and hashlib.sha256(path.read_bytes()).hexdigest() in command
    entries = [json.loads(line) for line in audit_log_path(tmp_path, "run_now").read_text(encoding="utf-8").splitlines()]
    assert [(e["action_id"], "run_with" in e["output"]) for e in entries] == [("undo_script_opened", True)]
    # Only the folder is ever handed to Windows, never the script itself.
    next(b for b in dialog.findChildren(QPushButton) if b.text() == window._t("open_report_folder")).click()
    assert [p.replace("/", "\\") for p in opened] == [str(path.parent)]


def test_a_script_changed_since_the_run_is_shown_without_a_command(make_window, tmp_path):
    window = _history_window(make_window, tmp_path)
    path = tmp_path / "Backups" / "run_with" / "undo.ps1"
    path.write_bytes(path.read_bytes().replace(b"Undo-One", b"Planted"))
    window._show_undo_dialog("run_with")
    dialog = window._undo_dialog
    assert "Planted" in dialog.findChild(QPlainTextEdit).toPlainText()
    # No outline of a file that may have been changed: only the script itself.
    outline = dialog.findChild(QListWidget)
    assert [outline.item(i).text() for i in range(outline.count())] == [window._t("undo_view_no_outline")]
    assert window._t("undo_dialog_unverified") in [label.text() for label in dialog.findChildren(QLabel)]
    assert dialog.findChild(QLineEdit) is None
    assert window._t("undo_dialog_copy") not in [b.text() for b in dialog.findChildren(QPushButton)]


def test_undo_of_a_script_that_is_gone_opens_nothing(make_window, tmp_path):
    window = _history_window(make_window, tmp_path)
    (tmp_path / "Backups" / "run_with" / "undo.ps1").unlink()
    window._show_undo_dialog("run_with")
    assert window._undo_dialog is None
    assert window.statusBar().currentMessage() == window._t("undo_script_missing")


def test_cancel_says_it_waits_and_the_bar_names_the_running_action(make_window, qtbot, monkeypatch):
    spoken = []
    monkeypatch.setattr(mw, "_announce_to_screen_reader", lambda widget, text: spoken.append(text))
    window = make_window(run_id="run_cancel", dry_run=False)
    # The action never starts: the batch stays on it until the test ends it.
    monkeypatch.setattr(window, "_proceed_to_action", lambda module, action: None)
    window._action_checkboxes["one"].setChecked(True)
    window.run_selected_actions()
    assert window.progress_label.text() == "One" and window.progress_label.isVisibleTo(window)

    window.cancel_button.click()

    text = window._t("batch_cancelling")
    assert window.statusBar().currentMessage() == text == window.progress_label.text() == spoken[-1]
    assert text in window.console.toPlainText()
    window._run_next()
    assert not window.progress_label.isVisibleTo(window)
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)


def test_error_box_names_the_operation_and_can_open_the_log(make_window, tmp_path, monkeypatch):
    window = make_window(run_id="run_error")
    opened, seen = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))

    def click_open_log(box):
        seen.append(box.windowTitle())
        assert "Novak" in box.detailedText()  # on this screen only
        next(b for b in box.buttons() if b.text() == window._t("open_log")).click()

    monkeypatch.setattr(QMessageBox, "exec", click_open_log)
    window._show_error(None, "Visits log", "Could not save.",
                       PermissionError(13, "Access denied", r"D:\\Clients\\Novak\\visits.csv"))

    log = tmp_path / "Logs" / "crash.log"
    assert seen == ["Visits log"] and "Visits log: PermissionError errno=13" in log.read_text(encoding="utf-8")
    assert "Novak" not in log.read_text(encoding="utf-8")
    assert [p.replace("/", "\\") for p in opened] == [str(log)]


def test_an_internal_error_leaves_one_open_log_button(make_window):
    window = make_window(run_id="run_internal")
    window.internal_error.emit()
    window.internal_error.emit()
    QApplication.processEvents()
    buttons = [b for b in window.findChildren(QPushButton) if b.text() == window._t("open_log")]
    assert len(buttons) == 1


def test_choose_has_a_third_answer_and_keeps_cancel_the_default(monkeypatch):
    seen = []

    def run(dialog):
        seen.append(dialog.cancel_button.isDefault() and not dialog.confirm_button.isDefault())
        # exec is not running here: the clicked button only sets the result.
        text = clicks.pop(0)
        next((b for b in dialog.findChildren(QPushButton) if b.text() == text), dialog.cancel_button).click()
        return dialog.result()

    monkeypatch.setattr(ConfirmDialog, "exec", run)
    clicks = ["Check again", "Continue anyway", ""]
    answers = [choose(None, "Running", "Word is running.", "Continue anyway", "Check again", language="en") for _ in range(3)]
    assert answers == [confirm_dialog.SECONDARY, confirm_dialog.CONFIRM, confirm_dialog.CANCEL]
    assert seen == [True, True, True]


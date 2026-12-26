"""Findings of the GUI audit before the release, each through the real
widgets of the window."""

from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QMessageBox

from portablefix.gui.batch_review import BatchReviewDialog
from portablefix.gui.confirm_dialog import NoticeDialog
from portablefix.gui.items_dialog import ItemsDialog
from portablefix.gui.main_window import _thread_running
from portablefix.gui.mw_reports import PackageDialog
from portablefix.items import Item
from portablefix.models import ModuleCategory
from portablefix.updater import UpdateInfo

from test_gui_main_window import (
    _checked_ids, _fake_installed_program, _grouped_window, _panel_button, _panel_rows, _primary_button, _tool_page, _uninstaller_window,
)
from test_gui_target_user import DIFFERENT, SAME
from test_gui_winget_standard_set import _open_set, _rows, _window as _winget_window

TWO_RISKS = (
    "module_id: m01_diagnostics\n"
    "actions:\n"
    "  - {id: look, label_sk: Pozri, label_en: Look, risk: SAFE, command: \"Write-Output 1\"}\n"
    "  - {id: change, label_sk: Zmen, label_en: Change, risk: MODERATE, command: \"Write-Output 2\"}\n"
)


def _idle(qtbot, window):
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=30_000)


def test_show_the_files_lists_the_changed_files(make_window):
    window = make_window()
    window.integrity_mismatches = ["App/a.dll", "Vendor/b.exe"]
    window._open_settings_dialog("help")
    dialog = window._settings_dialog
    dialog.buttons_by_action["show_integrity"].click()
    assert dialog.findChild(NoticeDialog).output_view.toPlainText() == "App/a.dll\nVendor/b.exe"
    dialog.reject()


def test_the_item_checklist_is_in_the_apps_language(make_window, monkeypatch):
    window = make_window()
    shown = []
    monkeypatch.setattr(ItemsDialog, "exec", lambda dialog: shown.append(dialog.skip_button.text()) or QDialog.DialogCode.Rejected)
    window._ask_items(window._find_action("one")[1], [Item("a", "A")])
    assert shown == [window._t("items_skip")]


def test_a_risk_filter_leaves_the_winget_panel_on_its_page(make_window):
    window = make_window(actions_yaml=TWO_RISKS)
    window._goto(ModuleCategory.WINGET)
    window.risk_filter.setCurrentIndex(window.risk_filter.findData("MODERATE"))
    assert not window._winget_panel.isHidden()
    window._goto(ModuleCategory.ALL)
    assert window._winget_panel.isHidden()


def test_the_mode_switch_renames_the_uninstall_button_at_once(qtbot, tmp_path, monkeypatch):
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_audit_un", [_fake_installed_program("App One")], dry_run=True)
    _panel_rows(card)[0].setChecked(True)
    assert _primary_button(card).text() == window._t("uninstaller_primary_preview").format(count=1)
    window.mode_live_button.click()
    assert _primary_button(card).text() == window._t("uninstaller_primary_live").format(count=1)
    window.mode_preview_button.click()
    assert _primary_button(card).text() == window._t("uninstaller_primary_preview").format(count=1)


def test_the_mode_switch_renames_the_winget_button_at_once(qtbot, tmp_path, monkeypatch):
    window, card = _winget_window(qtbot, tmp_path, monkeypatch, "run_audit_wg", True)
    _open_set(qtbot, window, card)
    assert _primary_button(card).text() == window._t("winget_primary_install_preview").format(count=1)
    window.mode_live_button.click()
    assert _primary_button(card).text() == window._t("winget_primary_install").format(count=1)


def test_the_review_says_whose_profile_the_settings_go_to(make_window, monkeypatch):
    shown = []

    def cancel(dialog):
        shown.append((dialog.review.info, [label.text() for label in dialog.findChildren(QLabel)]))
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", cancel)
    window = make_window(target=DIFFERENT, dry_run=False, actions_yaml=TWO_RISKS)
    assert window._review_batch(["change"]) is None
    [(info, texts)] = shown
    assert "klient" in info[0] and info[0] in texts

    shown.clear()
    window = make_window(target=SAME, dry_run=False, actions_yaml=TWO_RISKS)
    assert window._review_batch(["change"]) is None
    assert shown[0][0] == ()


def test_saving_the_job_after_a_switch_to_the_home_view(qtbot, make_window):
    import shiboken6

    window = make_window()
    _idle(qtbot, window)
    old_label = window.job_summary_label
    window._set_home_mode(True)
    qtbot.waitUntil(lambda: not shiboken6.isValid(old_label), timeout=5000)
    window._open_job_dialog()
    window._job_dialog.client_edit.setText("Firma")
    window._job_dialog.accept()
    assert window._job_client == "Firma" and "Firma" in window.job_button.text()


def test_quiet_mode_texts_name_the_settings_not_a_removed_toggle(make_window):
    for language, gone in (("en", ("below", "above")), ("sk", ("nižšie", "nad panelom"))):
        window = make_window(language=language)
        for key in ("quiet_mode_tooltip", "quiet_mode_status_tooltip"):
            assert not any(word in window._t(key) for word in gone)
        assert window._t("settings_section_updates") in window._t("quiet_mode_status_tooltip")


def test_settings_say_a_batch_is_what_the_language_waits_for(make_window):
    window = make_window()
    window._batch_active = True
    try:
        window._open_settings_dialog()
        dialog = window._settings_dialog
        assert dialog.language_radios["sk"].accessibleDescription() == window._t("shell_run_blocked")
        assert not dialog.language_radios["sk"].isEnabled()
        dialog.reject()
    finally:
        window._batch_active = False


def _package_dialog(qtbot, path):
    dialog = PackageDialog(path, language="en", redact=False)
    qtbot.addWidget(dialog)
    return dialog


def test_a_typed_package_path_gets_zip_and_asks_before_it_replaces(qtbot, tmp_path, monkeypatch):
    questions, answers = [], [QMessageBox.No, QMessageBox.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda _p, _t, text, *a: questions.append(text) or answers.pop(0))
    dialog = _package_dialog(qtbot, tmp_path / "new.zip")
    dialog.path_edit.setText(str(tmp_path / "client.v2"))
    assert dialog.destination() == tmp_path / "client.v2.zip"
    (tmp_path / "client.v2.zip").write_bytes(b"old")

    dialog.confirm_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted
    dialog.confirm_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert len(questions) == 2 and "client.v2.zip" in questions[0]

    # Nothing to name a file by: a reason, not an error.
    dialog.path_edit.setText(tmp_path.anchor)
    assert not dialog.confirm_button.isEnabled()


def test_the_file_pickers_own_question_is_not_asked_twice(qtbot, tmp_path, monkeypatch):
    # conftest fails the test on any question.
    picked = tmp_path / "picked.zip"
    picked.write_bytes(b"old")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(picked), ""))
    dialog = _package_dialog(qtbot, tmp_path / "new.zip")
    dialog._browse()
    dialog.confirm_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_select_all_shown_skips_folded_groups(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_audit_folded")
    window.page_select_all_action.trigger()
    assert _checked_ids(window) == set()
    assert window.statusBar().currentMessage() == window._t("shell_select_none_shown")

    window._module_groups["m06_network"].toggle.click()
    window.page_select_all_action.trigger()
    assert _checked_ids(window) == {"net_safe", "net_moderate"}
    # A folded group's own button still selects that group.
    window._module_groups["m14_printing"].select_button.click()
    assert _checked_ids(window) == {"net_safe", "net_moderate", "print_safe", "print_moderate"}


def test_an_empty_selected_only_list_has_a_way_out(make_window):
    window = make_window(actions_yaml=TWO_RISKS)
    window._action_checkboxes["look"].setChecked(True)
    window._show_selected_only(True)
    window.global_select_none_button.trigger()
    window._selection_menu.aboutToShow.emit()
    assert window.show_selected_action.isChecked() and window.show_selected_action.isEnabled()

    window._refresh_page()
    assert not window._search_empty_box.isHidden() and not window.show_all_button.isHidden()
    window.show_all_button.click()
    assert window.page_title.text() == window._t("shell_category_all")
    assert not any(row.isHidden() for row in window._action_rows.values())
    window._selection_menu.aboutToShow.emit()
    assert not window.show_selected_action.isEnabled()


def test_refresh_stays_on_the_tab_it_was_clicked_on(qtbot, tmp_path, monkeypatch):
    window, card = _winget_window(qtbot, tmp_path, monkeypatch, "run_audit_tab", True, ignored=("Fake.Old",))
    refresh = _panel_button(card, window._t("winget_refresh_button"))
    tabs = _tool_page(card).tabs
    _open_set(qtbot, window, card)
    for index, rows in ((1, {"Fake.Browser", "Fake.Zip", "Fake.Corp"}), (2, {"Fake.Old"})):
        tabs.setCurrentIndex(index)
        qtbot.waitUntil(refresh.isEnabled, timeout=10_000)
        refresh.click()
        qtbot.waitUntil(refresh.isEnabled, timeout=10_000)
        assert tabs.currentIndex() == index
        assert set(_rows(card)) == rows
    _idle(qtbot, window)


def test_check_now_answers_inside_the_settings_dialog(make_window):
    window = make_window()
    window._open_settings_dialog("updates")
    dialog = window._settings_dialog
    assert dialog.update_answer.isHidden()
    dialog.buttons_by_action["check_updates"].click()  # not a packaged build here
    assert not dialog.update_answer.isHidden()
    assert dialog.update_answer.text() == window._t("update_check_dev_build")

    window._manual_update_check = True
    window._on_update_check_finished(None)
    assert dialog.update_answer.text() == window._t("update_check_none")
    window._manual_update_check = True
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))
    assert "9.9.9" in dialog.update_answer.text()

    # The answer may come after the dialog was closed.
    dialog.reject()
    window._manual_update_check = True
    window._on_update_check_finished(None)
    assert window.statusBar().currentMessage() == window._t("update_check_none")

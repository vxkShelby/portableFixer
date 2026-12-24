"""The Settings dialog (redesign PAGES.md B12; DECISIONS.md C3, C4, D6)."""

from PySide6.QtWidgets import QLabel, QPushButton

from portablefix import i18n
from portablefix.gui.settings_dialog import SettingsDialog

_VALUES = {
    "language": "en", "theme": "auto", "home_mode": False, "technician_name": "J. Novak",
    "branding": {"company": "Novak IT", "company_id": "12345678", "contact": "0900 123 456", "logo": ""},
    "redact_for_client": True, "quiet_mode": False, "winget_auto_check": True, "version": "1.31.0",
    "update_status": "up to date", "data_dir": r"E:\PortableFix\Data", "data_size": "412 MB",
    "integrity_mismatches": [],
}
_ACTIONS = ("check_updates", "open_data_folder", "open_reports_page", "show_guide", "open_logs", "report_problem",
            "export_diagnostics", "show_integrity")


def _dialog(qtbot, **changes):
    called, emitted = [], []
    actions = {name: (lambda n=name: called.append(n)) for name in _ACTIONS}
    dialog = SettingsDialog("en", {**_VALUES, **changes}, actions)
    dialog.changed.connect(lambda key, value: emitted.append((key, value)))
    qtbot.addWidget(dialog)
    return dialog, emitted, called


def _texts(dialog):
    return [label.text() for label in dialog.findChildren(QLabel)]


def test_five_sections_each_switch_explained_on_screen(qtbot):
    dialog, emitted, called = _dialog(qtbot)
    assert dialog.sections == ["general", "technician", "updates", "data", "help"]
    assert dialog.section_list.count() == 5 and dialog.stack.currentIndex() == 0
    texts = _texts(dialog)
    for key in ("home_mode_toggle_tip", "job_redact_tooltip", "quiet_mode_tooltip", "settings_applied_on_close",
                "shortcuts_body", "settings_data_pointer"):
        assert i18n.translate(key, "en") in texts, key
    # D6: both languages by their own names.
    assert [radio.text() for radio in dialog.language_radios.values()] == ["Slovenčina", "English"]
    assert dialog.cancel_button.text() == "Close" and dialog.confirm_button is None
    assert emitted == [] and called == []
    dialog.show_section("help")
    assert dialog.stack.currentIndex() == 4 and dialog.section_list.currentRow() == 4


def test_switches_apply_at_once_and_language_and_view_when_the_dialog_closes(qtbot):
    dialog, emitted, _ = _dialog(qtbot)
    dialog.show()
    dialog.theme_radios["dark"].setChecked(True)
    dialog.quiet_checkbox.setChecked(True)
    dialog.winget_checkbox.setChecked(False)
    dialog.redact_checkbox.setChecked(False)
    assert emitted == [("theme", "dark"), ("quiet_mode", True), ("winget_auto_check", False), ("redact_for_client", False)]
    del emitted[:]
    dialog.language_radios["sk"].setChecked(True)
    dialog.view_radios[True].setChecked(True)
    dialog.technician_edit.setText(" Jana Nova ")
    dialog.branding_form.company_edit.setText("Nova IT")
    assert emitted == []
    dialog.reject()
    # Text fields are flushed first; the two that rebuild the window come last.
    assert [key for key, _ in emitted] == ["technician_name", "branding", "language", "home_mode"]
    assert dict(emitted)["technician_name"] == "Jana Nova" and dict(emitted)["branding"]["company"] == "Nova IT"
    assert dict(emitted)["language"] == "sk" and dict(emitted)["home_mode"] is True


def test_closing_an_untouched_dialog_changes_nothing(qtbot):
    dialog, emitted, _ = _dialog(qtbot)
    dialog.show()
    dialog.section_list.setCurrentRow(1)
    dialog.reject()
    assert emitted == []


def test_buttons_call_their_handlers_and_a_missing_handler_shows_no_button(qtbot):
    dialog, _, called = _dialog(qtbot)
    # C3: export and deletion live on the Reports page only.
    assert set(dialog.buttons_by_action) == set(_ACTIONS) - {"show_integrity"}
    for name in ("check_updates", "open_reports_page", "export_diagnostics"):
        dialog.buttons_by_action[name].click()
    assert called == ["check_updates", "open_reports_page", "export_diagnostics"]
    assert not any("visits" in b.text().lower() or "delete" in b.text().lower() for b in dialog.findChildren(QPushButton))
    bare = SettingsDialog("en", _VALUES)
    qtbot.addWidget(bare)
    assert bare.buttons_by_action == {}


def test_states_home_view_busy_read_only_and_a_failed_integrity_check(qtbot):
    home, _, _ = _dialog(qtbot, home_mode=True)
    assert home.sections == ["general", "updates", "data", "help"]
    assert "open_reports_page" not in home.buttons_by_action

    reason = "Wait until the running batch finishes"
    busy, emitted, _ = _dialog(qtbot, busy_reason=reason)
    assert reason in _texts(busy)
    assert not any(radio.isEnabled() for radio in (*busy.language_radios.values(), *busy.view_radios.values()))
    assert all(radio.isEnabled() for radio in busy.theme_radios.values())
    busy.reject()
    assert emitted == []

    read_only, _, _ = _dialog(qtbot, read_only=True)
    assert any(i18n.translate("settings_read_only", "en") in text for text in _texts(read_only))

    broken, _, called = _dialog(qtbot, integrity_mismatches=["a.dll", "b.py"])
    notice = broken.integrity_notice
    assert "2" in notice.text() and notice.property("kind") == "warning"
    broken.buttons_by_action["show_integrity"].click()
    assert called == ["show_integrity"]
    pending, _, _ = _dialog(qtbot, integrity_mismatches=None)
    assert any(i18n.translate("about_integrity_pending", "en") in text for text in _texts(pending))


def test_a_refused_logo_says_why_under_the_row_and_returns_the_focus(qtbot, tmp_path):
    dialog, emitted, _ = _dialog(qtbot)
    dialog.show()
    dialog.show_section("technician")
    form = dialog.branding_form
    bad = tmp_path / "logo.png"
    bad.write_bytes(b"GIF89a" + b"\x00" * 10)
    assert form.load_logo(bad) is False
    reason = i18n.translate("branding_logo_not_image", "en")
    assert form.logo_error.text() == reason and not form.logo_error.isHidden()
    assert form.choose_button.accessibleDescription() == reason and emitted == []
    assert form.preview_label.text() == "Novak IT · Company ID: 12345678\n0900 123 456"


def test_the_dialog_fits_a_small_screen_and_names_what_can_take_focus(qtbot):
    dialog, _, _ = _dialog(qtbot)
    dialog.show()
    available = dialog.screen().availableGeometry()
    assert dialog.height() <= available.height() and dialog.width() <= min(1040, available.width())
    assert dialog.rect().contains(dialog.cancel_button.mapTo(dialog, dialog.cancel_button.rect().bottomRight()))
    for row in range(dialog.section_list.count()):
        dialog.section_list.setCurrentRow(row)
        page = dialog.stack.currentWidget()
        assert page.accessibleName() == dialog.section_list.item(row).text()
        for button in page.findChildren(QPushButton):
            assert button.accessibleName() or button.text()

"""WP-C (design review F5, F14, F15): the window fits a 1366 x 768 laptop,
fixed heights follow the Windows text size, no button is under 24 px.

The offscreen platform draws every letter as a wide box, so the page-width
test loads the fonts the stylesheet names."""

import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QToolButton, QWidget

from portablefix import winget_updates
from portablefix.gui import style
from portablefix.gui.flow_layout import FlowLayout
from portablefix.gui.job_forms import BrandingForm, FormsDialog
from portablefix.gui.main_window import MainWindow
from portablefix.gui.mw_common import VISIBLE_CUSTOM_PRESETS
from portablefix.settings import MAX_CUSTOM_PRESETS, MAX_PRESET_NAME_LENGTH, Settings

from test_gui_a11y_names import _run

REPO = Path(__file__).resolve().parent.parent
LONG_PRESETS = {f"{i:02d} ".ljust(MAX_PRESET_NAME_LENGTH, "m"): ["temp_cleanup"] for i in range(MAX_CUSTOM_PRESETS)}


@pytest.fixture
def text_scale():
    yield style.set_text_scale
    style.set_text_scale(1.0)


@pytest.fixture
def real_fonts(qtbot):
    folder = Path(os.environ["WINDIR"]) / "Fonts"
    files = [folder / name for name in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "consola.ttf")]
    files += sorted((REPO / "Vendor" / "Fonts").glob("*.ttf"))
    ids = [QFontDatabase.addApplicationFont(str(path)) for path in files]
    assert "Segoe UI" in QFontDatabase.families()
    yield
    for font_id in ids:
        QFontDatabase.removeApplicationFont(font_id)


def _real_window(qtbot, tmp_path, language="sk", is_admin=False, **settings):
    window = MainWindow(
        assets_dir=REPO, state_dir=tmp_path, settings=Settings(language=language, **settings), is_admin=is_admin,
        run_id="run_small",
    )
    qtbot.addWidget(window)
    return window


def _open_groups(window):
    window._expanded_modules.update(window._module_groups)
    window._refresh_module_groups()


def _action_list(window):
    name = window._t("a11y_action_list")
    return next(s for s in window.findChildren(QScrollArea) if s.accessibleName() == name)


def test_flow_layout_wraps_and_skips_hidden_items(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    flow = FlowLayout(spacing=10)
    host.setLayout(flow)
    boxes = [QWidget() for _ in range(4)]
    for box in boxes:
        box.setFixedSize(100, 20)
        flow.addWidget(box)
    host.resize(320, 200)
    host.show()
    assert [(b.x(), b.y()) for b in boxes] == [(0, 0), (110, 0), (220, 0), (0, 30)]
    assert flow.heightForWidth(320) == 50
    assert flow.minimumSize().width() == 100
    boxes[1].hide()
    assert flow.heightForWidth(320) == 20
    assert flow.takeAt(9) is None and flow.itemAt(9) is None
    assert flow.takeAt(0).widget() is boxes[0] and flow.count() == 3


@pytest.mark.parametrize("size", [(1366, 768), (1280, 720)])
def test_every_page_fits_a_small_laptop(qtbot, tmp_path, real_fonts, size):
    for name, text in _run("20260901T100000Z_a", "2026-09-01T10:00:00+00:00").items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    window = _real_window(qtbot, tmp_path, custom_presets=dict(LONG_PRESETS))
    window.show()
    window._more_presets_button.setChecked(True)
    window.symptom_box.setText("nejde internet pomalý počítač tlačiareň")
    window.resize(*size)
    _open_groups(window)
    too_wide = {}
    for row in range(window.category_list.count()):
        window.category_list.setCurrentRow(row)
        qtbot.wait(20)
        bar = _action_list(window).horizontalScrollBar()
        if bar.maximum():
            too_wide[window.category_list.item(row).text()] = bar.maximum()
    assert too_wide == {}
    assert window.minimumSizeHint().width() <= 1280
    assert window.width() == size[0]


def test_problem_rows_fit_a_scaled_laptop_with_this_pc_open(qtbot, tmp_path, real_fonts):
    window = _real_window(qtbot, tmp_path, is_admin=True, sysinfo_collapsed=False)
    window.resize(1093, 614)
    window.show()
    window._findings = {"security.uac": {
        "id": "security.uac", "severity": "attention", "area": "security", "msg_sk": "Výzvy UAC sú oslabené.",
        "msg_en": "UAC prompts are weakened.", "fix": ["hard_uac_restore_default"]}}
    window._refresh_dashboard()
    qtbot.wait(50)
    button = window._fix_buttons["security.uac"]
    assert button.isVisible() and button.width() >= button.sizeHint().width()
    assert _action_list(window).horizontalScrollBar().maximum() == 0


def test_saved_presets_past_the_limit_fold_behind_a_button(make_window, monkeypatch):
    window = make_window(settings=Settings(language="en", custom_presets=dict(LONG_PRESETS)))
    window.show()
    window.category_list.setCurrentRow(2)  # All actions
    custom = [b for key, b in window._preset_buttons.items() if key.startswith("custom:")]
    more = window._more_presets_button
    # A preset and its menu button share a holder; that is what folds away.
    assert [b.parentWidget().isHidden() for b in custom[VISIBLE_CUSTOM_PRESETS:]] == [True] * (len(custom) - VISIBLE_CUSTOM_PRESETS)
    assert more.text() == f"More presets ({len(custom) - VISIBLE_CUSTOM_PRESETS})"
    more.click()
    assert all(b.isVisibleTo(window) for b in custom)
    more.click()
    assert not custom[-1].isVisibleTo(window)

    # A preset saved past the limit is ticked, so it must be on screen.
    del window.settings.custom_presets[next(iter(LONG_PRESETS))]
    assert window._save_custom_preset("new one", ["temp_cleanup"])
    button = window._preset_buttons["custom:new one"]
    assert button.isChecked() and window._more_presets_button.isChecked()

    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)  # "Delete preset?"
    for name in list(window.settings.custom_presets)[VISIBLE_CUSTOM_PRESETS:]:
        window._delete_custom_preset(name)
    assert window._more_presets_button is None


def test_read_only_mode_is_a_short_pill_and_a_banner(qtbot, tmp_path):
    for language in ("sk", "en"):
        window = _real_window(qtbot, tmp_path, language=language)
        window.show()
        assert len(window.admin_label.text()) <= 12
        assert window.readonly_banner.isVisible()
        assert window.readonly_banner_label.text() == window._t("readonly_banner")
        assert window.readonly_banner.isAncestorOf(window.restart_admin_button)


def test_the_banner_is_hidden_for_an_administrator(make_window):
    window = make_window()
    window.show()
    assert not window.readonly_banner.isVisible()


def test_command_boxes_follow_the_text_size(qtbot, make_window, monkeypatch, text_scale):
    # The winget rows' progress bars are gone: the elapsed seconds are text in the list's State column.
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])
    text_scale(2.0)
    window = make_window(actions_yaml=(
        "module_id: m01_diagnostics\n"
        "actions:\n"
        "  - {id: one, label_sk: J, label_en: One, risk: MODERATE, command: \"Write-Output 1\","
        " undo_command: \"Write-Output 2\"}\n"
    ))
    window.show()
    window._action_detail_toggles["one"].setChecked(True)
    command, undo = window._action_detail_panels["one"].findChildren(QPlainTextEdit)
    assert command.height() >= 3 * command.fontMetrics().lineSpacing()
    assert undo.height() >= 2 * undo.fontMetrics().lineSpacing()


def test_the_run_bar_keeps_its_buttons_whole_at_a_large_text_size(qtbot, make_window, text_scale):
    text_scale(2.0)
    window = make_window()
    window.show()
    assert window._console_collapsed and window._console_panel.isHidden()
    for button in (window.console_collapse_button, window.run_button, window.global_select_button):
        qtbot.waitUntil(lambda b=button: b.height() >= b.sizeHint().height(), timeout=5_000)


def test_form_fields_follow_the_text_size(qtbot, make_window, text_scale):
    text_scale(2.0)
    window = make_window()
    window._open_job_dialog()
    dialogs = [window._job_dialog, FormsDialog("sk", None, None), BrandingForm("sk", {})]
    for dialog in dialogs[1:]:
        qtbot.addWidget(dialog)
    for dialog in dialogs:
        dialog.show()
        for box in [b for b in dialog.findChildren(QPlainTextEdit) if b.isVisible()]:  # not another tab's
            assert box.height() >= 2 * box.fontMetrics().lineSpacing()


def test_tab_leaves_the_multi_line_fields(qtbot, make_window):
    window = make_window()
    window._open_job_dialog()
    dialogs = [window._job_dialog, FormsDialog("en", None, None), BrandingForm("en", {})]
    for dialog in dialogs[1:]:
        qtbot.addWidget(dialog)
    boxes = 0
    for dialog in dialogs:
        dialog.show()
        for box in [b for b in dialog.findChildren(QPlainTextEdit) if b.isVisible()]:  # not another tab's
            for key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                box.setFocus()
                QTest.keyClick(box, key)
                assert box.toPlainText() == ""
                assert dialog.focusWidget() is not box
            boxes += 1
    assert boxes == 4


def test_every_small_button_is_at_least_24_px(qtbot, tmp_path):
    window = _real_window(qtbot, tmp_path, custom_presets={"mine": ["temp_cleanup"]})
    window.resize(1366, 768)
    window.show()
    _open_groups(window)
    small, seen = set(), 0
    for row in range(window.category_list.count()):
        window.category_list.setCurrentRow(row)
        qtbot.wait(20)
        for button in window.findChildren(QToolButton) + window.findChildren(QPushButton):
            if isinstance(button, QToolButton) or button.objectName() in ("selectionBtn", "presetBtn"):
                if button.isVisible():
                    seen += 1
                    if button.width() < 24 or button.height() < 24:
                        small.add((button.objectName(), button.text(), button.width(), button.height()))
    assert seen > 100
    assert small == set()


def test_every_navigation_entry_fits_a_1093x614_window(qtbot, tmp_path, real_fonts):
    """SHELL.md step 1 / C20: 1366 x 768 at 125 % leaves 1093 x 614. In
    Preview mode with no notice the whole navigation shows without scrolling."""
    window = _real_window(qtbot, tmp_path, is_admin=True)
    window.resize(1093, 614)
    window.show()
    qtbot.waitExposed(window)
    assert (window.width(), window.height()) == (1093, 614)  # the minimum size allows it
    assert not window._notice_rows.isVisibleTo(window)
    nav = window.category_list
    entries = [row for row, category in enumerate(window._categories_order) if category is not None]
    assert len(entries) >= 11  # twelve once the Reports page lands
    assert nav.verticalScrollBar().maximum() == 0
    for row in entries:
        rect = nav.visualItemRect(nav.item(row))
        assert rect.height() >= 24 and 0 <= rect.top() and rect.bottom() <= nav.viewport().height()
    # The run bar is on screen too, with Run in it.
    assert window.run_button.isVisibleTo(window)
    assert window.run_bar.geometry().bottom() <= window.centralWidget().height()
    # With room for it, the groups keep their gaps.
    gaps = [row for row, category in enumerate(window._categories_order) if category is None]
    assert gaps and not any(nav.item(row).isHidden() for row in gaps)


def test_every_navigation_entry_fits_1093x614_with_two_notices(qtbot, tmp_path, real_fonts):
    """Read-only, an internal error and an update that downloads: two rows
    and "+1" beside the second. The list gives up its gaps, not an entry."""
    window = _real_window(qtbot, tmp_path, is_admin=False)
    window.resize(1093, 614)
    window.show()
    qtbot.waitExposed(window)
    # All at once, as one layout pass: the list shrinks in a single step.
    window.internal_error.emit()
    window.update_banner_label.setText("Downloading the update…")
    window.update_banner.setVisible(True)
    qtbot.wait(50)
    assert window.internal_error_banner.isVisible() and window.readonly_banner.isVisible()
    more = window.notices_more_button
    assert more.isVisible() and more.text() == "+1" and not window.update_banner.isVisible()
    assert more.geometry().center().y() in range(window.readonly_banner.geometry().top(), window.readonly_banner.geometry().bottom())
    nav = window.category_list
    gaps = [row for row, category in enumerate(window._categories_order) if category is None]
    assert all(nav.item(row).isHidden() for row in gaps)
    assert nav.verticalScrollBar().maximum() == 0
    for row in (r for r in range(nav.count()) if r not in gaps):
        rect = nav.visualItemRect(nav.item(row))
        assert 0 <= rect.top() and rect.bottom() <= nav.viewport().height()
    more.click()
    assert window.update_banner.isVisible() and not more.isVisible()

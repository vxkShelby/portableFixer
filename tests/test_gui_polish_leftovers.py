"""GUI review leftovers (W5): console pop-out vs full screen (G9), screen
reader names (G15), console colours across a language/theme switch (G21),
no language rebuild mid-batch (G17) and the batch's own mode on its
_system audit records (G1 follow-up)."""

import json

from portablefix.audit_log import audit_log_path
from portablefix.gui import style


def test_full_screen_does_nothing_while_the_console_is_popped_out(make_window):
    window = make_window()
    window.resize(900, 700)
    window._on_console_popout_clicked()
    try:
        assert not window.console_fullscreen_button.isEnabled()
        window._on_console_fullscreen_toggled()
        assert window._console_fullscreen is False
        assert window._main_splitter.sizes()[0] > 0
    finally:
        window._console_window.close()
    assert window.console_fullscreen_button.isEnabled()


def test_popping_out_leaves_full_screen_first(make_window):
    window = make_window()
    window.resize(900, 700)
    window._on_console_fullscreen_toggled()
    window._on_console_popout_clicked()
    try:
        assert window._console_fullscreen is False
    finally:
        window._console_window.close()


def test_consoles_list_and_progress_have_accessible_names(make_window):
    window = make_window()
    for widget in (window.console, window.category_list, window.progress_bar):
        assert widget.accessibleName()


def test_language_toggle_keeps_the_console_colours(make_window):
    window = make_window()
    window._append_console("[FAILED] something")
    assert style.CONSOLE_COLORS["error"] in window.console.document().toHtml()

    window._on_toggle_language()

    assert "[FAILED] something" in window.console.toPlainText()
    assert style.CONSOLE_COLORS["error"] in window.console.document().toHtml()


def test_theme_switch_recolours_lines_already_printed(make_window):
    window = make_window()
    window._set_theme("light")
    window._append_console("[FAILED] something")
    light = style.CONSOLE_COLORS["error"]

    window._set_theme("dark")

    dark = style.CONSOLE_COLORS["error"]
    assert dark != light
    html = window.console.document().toHtml()
    assert dark in html and light not in html


def test_settings_menu_language_entry_does_nothing_mid_batch(make_window):
    window = make_window()
    window._batch_active = True
    try:
        window._on_toggle_language()
        assert window.settings.language == "en"
    finally:
        window._batch_active = False


def test_system_records_carry_the_batch_mode_not_the_setting(tmp_path, make_window):
    window = make_window(dry_run=True)
    # What run_selected_actions sets for the all-SAFE "Analyze this PC".
    window._batch_dry_run = False
    window._log_system_event("batch_review", 0, "reviewed", dry_run=window._batch_dry_run)
    window._batch_active = True
    try:
        window._log_system_event("restart_pending", 0, "in batch")
    finally:
        window._batch_active = False
    window._log_system_event("intake", 0, "outside a batch")

    lines = audit_log_path(tmp_path, "run_test").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["dry_run"] for line in lines] == [False, False, True]

"""P-10 hardware function tests reached from the hand-over form, and the
checklist of all nine checks. CI runs this file in its main pytest process,
like test_gui_intake.py."""

import array
import io
import types
import wave

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QLabel

from portablefix import i18n, intake
from portablefix.gui import hw_tests, job_forms, style


def _channels(data: bytes) -> tuple[list[int], list[int]]:
    with wave.open(io.BytesIO(data)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth()) == (2, 2)
        frames = array.array("h", wav.readframes(wav.getnframes()))
    return list(frames[0::2]), list(frames[1::2])


def test_tone_is_valid_stereo_wav_with_silence_on_the_other_channel():
    left, right = _channels(hw_tests.make_tone_wav("left"))
    assert max(map(abs, left)) > 5000 and not any(right)
    left, right = _channels(hw_tests.make_tone_wav("right"))
    assert max(map(abs, right)) > 5000 and not any(left)


def test_speaker_test_plays_left_then_right(monkeypatch):
    played = []
    fake = types.SimpleNamespace(SND_MEMORY=4, PlaySound=lambda data, flags: played.append((data, flags)))
    monkeypatch.setattr(hw_tests, "winsound", fake)
    hw_tests._play_left_then_right()
    assert [data for data, _ in played] == [hw_tests.make_tone_wav("left"), hw_tests.make_tone_wav("right")]
    assert all(flags == fake.SND_MEMORY for _, flags in played)


def test_key_presses_light_keys_and_esc_does_not_close(qtbot):
    dialog = hw_tests.HwTestDialog("keyboard", "en")
    qtbot.addWidget(dialog)
    dialog.show()
    keyboard = dialog.content
    for key in (Qt.Key.Key_A, Qt.Key.Key_Tab, Qt.Key.Key_Escape, Qt.Key.Key_Return):
        qtbot.keyClick(keyboard, key)
    assert keyboard.pressed == {"A", "Tab", "Esc", "Enter"}
    assert "A" not in keyboard.missing() and "B" in keyboard.missing()
    assert " B " in f" {keyboard.missing_label.text()} "
    assert dialog.isVisible() and dialog.outcome == ""
    # Not colour alone: the cell text gets a mark, and the count is a text line.
    assert keyboard.key_labels["A"].text() == "✓A" and keyboard.key_labels["B"].text() == "B"
    assert dialog.progress_label.text() == f"4 of {len(keyboard.key_labels)} pressed"
    # A short Esc only tests the key: the map still takes the keyboard.
    assert not keyboard._exit_timer.isActive()
    assert keyboard.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_holding_esc_leaves_the_key_map_for_the_result_buttons(qtbot, monkeypatch):
    monkeypatch.setattr(hw_tests, "EXIT_HOLD_MS", 30)
    dialog = hw_tests.HwTestDialog("keyboard", "en")
    qtbot.addWidget(dialog)
    dialog.show()
    keyboard = dialog.content
    assert i18n.translate("hw_test_keyboard_exit", "en") in keyboard.accessibleDescription()
    qtbot.keyPress(keyboard, Qt.Key.Key_Escape)
    # Windows repeats a held key as more presses: they must not restart the wait.
    QApplication.sendEvent(keyboard, QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier, 0x01, 0, 0, "", True))
    qtbot.waitUntil(lambda: keyboard.focusPolicy() == Qt.FocusPolicy.ClickFocus, timeout=3000)
    assert dialog.focusWidget() is dialog.not_tested_button
    assert dialog.isVisible() and dialog.outcome == ""
    # Tab now stays with the buttons, and all three take the keyboard.
    for button in (dialog.pass_button, dialog.fail_button, dialog.not_tested_button):
        assert button.focusPolicy() & Qt.FocusPolicy.TabFocus
    dialog.not_tested_button.click()
    assert not dialog.isVisible() and dialog.outcome == ""


def test_done_marks_take_the_theme_colour_and_none_in_high_contrast(qtbot, monkeypatch):
    monkeypatch.setattr(style, "is_high_contrast", lambda *a: False)
    keyboard = hw_tests.KeyboardMap("en")
    qtbot.addWidget(keyboard)

    def press(key):
        QApplication.sendEvent(keyboard, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, 0, 0, 0, ""))

    press(Qt.Key.Key_A)
    assert style.PALETTES[style.active_theme()]["ok"] in keyboard.key_labels["A"].styleSheet()
    monkeypatch.setattr(style, "is_high_contrast", lambda *a: True)
    press(Qt.Key.Key_B)
    assert keyboard.key_labels["B"].text() == "✓B"
    assert "background" not in keyboard.key_labels["B"].styleSheet()
    targets = hw_tests.TouchpadTargets("en")
    qtbot.addWidget(targets)
    targets.mark("left")
    assert targets.target_labels["left"].text() == "✓ Left click"
    assert "background" not in targets.target_labels["left"].styleSheet()


def test_scan_code_names_the_physical_key(qtbot):
    # Slovak QWERTZ: the key Qt calls Y sits where the US map has Z.
    keyboard = hw_tests.KeyboardMap("sk")
    qtbot.addWidget(keyboard)
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Y, Qt.KeyboardModifier.NoModifier, 0x2C, 0, 0, "y")
    QApplication.sendEvent(keyboard, event)
    assert keyboard.pressed == {"Z"}


def test_numpad_keys_do_not_light_the_top_row_or_arrows(qtbot):
    # G2-2: numpad 7 (scan 0x47) is Qt's Key_7; numpad 8 without NumLock is Key_Up.
    keyboard = hw_tests.KeyboardMap("en")
    qtbot.addWidget(keyboard)
    for key, scan in ((Qt.Key.Key_7, 0x47), (Qt.Key.Key_Up, 0x48), (Qt.Key.Key_Delete, 0x53)):
        QApplication.sendEvent(keyboard, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, scan, 0, 0, ""))
    assert keyboard.pressed == set()


def test_a_second_sound_click_while_playing_is_skipped(monkeypatch):
    # G2-8: a second thread would cut the first tone off and mix the channels.
    played = []
    monkeypatch.setattr(hw_tests, "winsound", types.SimpleNamespace(SND_MEMORY=4, PlaySound=lambda *a: played.append(1)))
    with hw_tests._SOUND_LOCK:
        hw_tests._play_left_then_right()
    assert played == []
    hw_tests._play_left_then_right()
    assert played == [1, 1]


def test_every_key_pressed_says_so(qtbot):
    keyboard = hw_tests.KeyboardMap("en")
    qtbot.addWidget(keyboard)
    for row in hw_tests.KEYBOARD_ROWS:
        for _label, scan, qt_key in row:
            QApplication.sendEvent(keyboard, QKeyEvent(
                QEvent.Type.KeyPress, qt_key or Qt.Key.Key_unknown, Qt.KeyboardModifier.NoModifier, scan, 0, 0, ""))
    assert keyboard.missing() == []
    assert keyboard.missing_label.text() == i18n.translate("hw_test_keyboard_all", "en")


def test_display_cycle_esc_leaves_full_screen(qtbot):
    dialog = hw_tests.HwTestDialog("display", "en")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start_display()
    cycle = dialog.colour_cycle
    assert cycle.isVisible() and cycle.isFullScreen()
    assert cycle.screen() is dialog.screen()
    # The first colour says how to go on and how to leave, for two seconds.
    assert cycle.note.isVisible() and cycle.note.text() == i18n.translate("hw_test_display_keys", "en")
    assert cycle._note_timer.isActive() and cycle._note_timer.interval() == 2000
    qtbot.keyClick(cycle, Qt.Key.Key_Space)
    assert cycle.index == 1 and not cycle.note.isVisible()
    qtbot.keyClick(cycle, Qt.Key.Key_Escape)
    assert not cycle.isVisible() and dialog.isVisible()


def test_display_cycle_closes_after_the_last_colour(qtbot):
    dialog = hw_tests.HwTestDialog("display", "en")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start_display()
    cycle = dialog.colour_cycle
    for _ in hw_tests.DISPLAY_COLOURS[1:]:
        qtbot.mouseClick(cycle, Qt.MouseButton.LeftButton)
    assert cycle.isVisible() and cycle.index == len(hw_tests.DISPLAY_COLOURS) - 1
    qtbot.mouseClick(cycle, Qt.MouseButton.LeftButton)
    assert not cycle.isVisible()


def test_touchpad_targets(qtbot):
    targets = hw_tests.TouchpadTargets("en")
    qtbot.addWidget(targets)
    targets.show()
    qtbot.mouseClick(targets, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(targets, Qt.MouseButton.RightButton)
    qtbot.mouseDClick(targets, Qt.MouseButton.LeftButton)
    for delta in (120, -120):
        QApplication.sendEvent(targets, QWheelEvent(
            QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert targets.done == set(hw_tests.TOUCHPAD_TARGETS)


def test_touchpad_progress_is_a_text_line(qtbot):
    dialog = hw_tests.HwTestDialog("touchpad", "en")
    qtbot.addWidget(dialog)
    assert dialog.progress_label.text() == "0 of 5 gestures seen"
    for target in hw_tests.TOUCHPAD_TARGETS[:3]:
        dialog.content.mark(target)
    dialog.content.mark("left")  # seen twice counts once
    assert dialog.progress_label.text() == "3 of 5 gestures seen"


def test_not_tested_is_a_button_and_leaves_no_result(qtbot):
    dialog = hw_tests.HwTestDialog("display", "en")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.progress_label is None
    assert dialog.not_tested_button.text() == "Not tested"
    assert not any(b.isDefault() or b.autoDefault() for b in (dialog.pass_button, dialog.fail_button, dialog.not_tested_button))
    dialog.not_tested_button.click()
    assert not dialog.isVisible() and dialog.outcome == ""


def test_camera_and_microphone_say_the_judgement_is_the_technicians(qtbot):
    for check in hw_tests.EXTERNAL_URLS:
        dialog = hw_tests.HwTestDialog(check, "en")
        qtbot.addWidget(dialog)
        texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
        assert i18n.translate("hw_test_external_judge", "en") in texts


def test_sound_unavailable_says_why_as_text(qtbot, monkeypatch):
    monkeypatch.setattr(hw_tests, "winsound", None)
    dialog = hw_tests.HwTestDialog("sound", "en")
    qtbot.addWidget(dialog)
    assert isinstance(dialog.content, QLabel)
    assert dialog.content.text() == i18n.translate("hw_test_sound_unavailable", "en")


def _select(checklist, check):
    tree = checklist.tree
    items = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    tree.setCurrentItem(next(item for item in items if item.data(0, Qt.ItemDataRole.UserRole) == check))
    return tree.currentItem()


def test_checklist_shows_all_nine_checks_and_counts_them(qtbot):
    checklist = hw_tests.HardwareChecklist("en", {"keyboard": "pass", "sound": "fail", "touchpad": "na"})
    qtbot.addWidget(checklist)
    assert checklist.tree.topLevelItemCount() == len(intake.OUTTAKE_CHECKS) == 9
    assert checklist.summary_label.text() == "3 of 9 checked · 1 failed"
    # Unknown checks and values are not counted.
    checklist.set_results({"keyboard": "pass", "sound": "fail", "touchpad": "na", "wifi": "pass", "usb": "x", "y": "pass"})
    assert checklist.summary_label.text() == "4 of 9 checked · 1 failed"
    assert checklist.results() == {"keyboard": "pass", "sound": "fail", "touchpad": "na", "wifi": "pass"}
    rows = {check: _select(checklist, check) for check in intake.OUTTAKE_CHECKS}
    assert [rows[c].text(1) for c in ("keyboard", "sound", "touchpad", "display")] == ["Pass", "Fail", "N/A", "Not tested"]
    assert rows["camera"].text(2) == "opens Windows Camera"
    assert rows["microphone"].text(2) == "opens Sound settings"
    assert {rows[c].text(2) for c in ("wifi", "usb", "charging")} == {"no test: judge and set it yourself"}
    # A check without a test has no Test button to press; one with a result offers "again".
    _select(checklist, "usb")
    assert not checklist.test_button.isEnabled()
    _select(checklist, "keyboard")
    assert checklist.test_button.isEnabled() and checklist.test_button.text() == "Test again…"
    _select(checklist, "display")
    assert checklist.test_button.text() == "Test…"
    assert checklist.result_buttons[intake.CHECK_NA].accessibleName() == "Display: N/A"


def test_checklist_emits_the_result_the_technician_sets(qtbot):
    checklist = hw_tests.HardwareChecklist("en", {"usb": "pass"})
    qtbot.addWidget(checklist)
    seen = []
    checklist.result_changed.connect(lambda check, value: seen.append((check, value)))
    _select(checklist, "charging")
    checklist.result_buttons[intake.CHECK_FAIL].click()
    _select(checklist, "usb")
    checklist.result_buttons[""].click()  # "Not tested" clears a result
    checklist.result_buttons[intake.CHECK_NA].click()
    assert seen == [("charging", "fail"), ("usb", ""), ("usb", "na")]
    # The list shows only what the owner saved and gave back.
    assert checklist.results() == {"usb": "pass"}
    checklist.result_buttons[intake.CHECK_PASS].click()  # already Pass: nothing to save
    assert len(seen) == 3


def test_checklist_test_result_goes_out_and_not_tested_keeps_the_row(qtbot):
    checklist = hw_tests.HardwareChecklist("en")
    qtbot.addWidget(checklist)
    seen = []
    checklist.result_changed.connect(lambda check, value: seen.append((check, value)))
    _select(checklist, "keyboard")
    checklist.test_button.click()
    assert checklist.test_dialog.check == "keyboard"
    checklist.test_dialog.pass_button.click()
    assert seen == [("keyboard", "pass")] and checklist.test_dialog is None
    checklist.open_test("sound")
    checklist.test_dialog.not_tested_button.click()
    checklist.open_test("usb")  # no test for it
    assert seen == [("keyboard", "pass")] and checklist.test_dialog is None


def test_checklist_row_says_when_a_result_was_not_saved(qtbot):
    checklist = hw_tests.HardwareChecklist("en")
    qtbot.addWidget(checklist)
    seen = []
    checklist.result_changed.connect(lambda check, value: seen.append((check, value)))
    row = _select(checklist, "wifi")
    assert checklist.retry_button.isHidden()
    checklist.mark_unsaved("wifi", "fail")
    assert row.text(1) == "Not tested" and row.text(2) == 'the result "Fail" could not be saved'
    assert not checklist.retry_button.isHidden()
    checklist.retry_button.click()
    assert seen == [("wifi", "fail")]
    checklist.set_results({"wifi": "fail"})
    assert row.text(1) == "Fail" and checklist.retry_button.isHidden()


def test_pass_click_sets_the_form_field(qtbot):
    forms = job_forms.FormsDialog("sk", None, intake.OuttakeForm(checks={"keyboard": "fail"}))
    qtbot.addWidget(forms)
    assert set(forms.test_buttons) == set(hw_tests.TESTS)
    forms.test_buttons["keyboard"].click()
    forms.hw_dialog.pass_button.click()
    assert forms.check_combos["keyboard"].currentData() == intake.CHECK_PASS
    assert forms.outtake_form().checks == {"keyboard": intake.CHECK_PASS}
    assert forms.hw_dialog is None


def test_test_rows_have_screen_reader_names(qtbot):
    # G2-5: the form label's buddy is the row, so the combo and button had no check name.
    forms = job_forms.FormsDialog("en", None, None)
    qtbot.addWidget(forms)
    label = i18n.translate("outtake_check_keyboard", "en")
    assert forms.check_combos["keyboard"].accessibleName() == label
    assert forms.test_buttons["keyboard"].accessibleName() == f"{i18n.translate('hw_test_button', 'en')} - {label}"


def test_fail_and_close_on_external_tests(qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(hw_tests.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    forms = job_forms.FormsDialog("en", None, None)
    qtbot.addWidget(forms)
    forms.test_buttons["camera"].click()
    forms.hw_dialog.content.click()
    assert opened == ["microsoft.windows.camera:"]
    forms.hw_dialog.fail_button.click()
    assert forms.check_combos["camera"].currentData() == intake.CHECK_FAIL
    # Closed without a result: the field keeps what it had.
    forms.test_buttons["microphone"].click()
    forms.hw_dialog.reject()
    assert forms.check_combos["microphone"].currentData() == ""


def test_hardware_page_result_lands_in_the_hand_over_form(make_window):
    window = make_window(language="en", run_id="run_hw_page")
    assert window.category_list.item(window.category_list.count() - 1).text() == "Job and hand-over"
    assert set(window._hw_test_rows) == set(hw_tests.TESTS)
    button, result = window._hw_test_rows["keyboard"]
    button.click()
    window._hw_dialog.fail_button.click()
    assert result.text() == "Fail" and button.accessibleName().endswith("Fail")
    # Closed without a result: nothing is saved.
    window._hw_test_rows["sound"][0].click()
    window._hw_dialog.reject()
    window._open_forms_dialog()
    forms = window._forms_dialog
    assert forms.outtake_form().checks == {"keyboard": intake.CHECK_FAIL}
    # And back: the form's change shows on the page.
    forms.check_combos["keyboard"].setCurrentIndex(forms.check_combos["keyboard"].findData(intake.CHECK_PASS))
    forms.accept()
    assert result.text() == "Pass"


def test_every_test_has_its_check_and_texts():
    assert set(hw_tests.TESTS) <= set(intake.OUTTAKE_CHECKS)
    keys = [f"hw_test_{kind}_{check}" for kind in ("title", "hint") for check in hw_tests.TESTS]
    keys += [f"hw_test_touchpad_{target}" for target in hw_tests.TOUCHPAD_TARGETS]
    keys += [f"hw_test_open_{check}" for check in hw_tests.EXTERNAL_URLS]
    keys += [f"hw_list_opens_{check}" for check in hw_tests.EXTERNAL_URLS]
    keys += [f"hw_test_progress_{check}" for check in ("keyboard", "touchpad")]
    keys += [f"hw_list_col_{name}" for name in ("check", "result", "note")]
    missing = [key for key in keys for lang in ("sk", "en") if key not in i18n._STRINGS[lang]]
    assert missing == []

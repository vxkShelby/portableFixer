"""GUI side of research G20's intake / hand-over forms, the manual work
timer, the batch duration and the report branding - reached from the Job
details dialog. CI runs this file in its main pytest process; locally,
like every GUI test, it can also run one test per process."""

import functools
import json
import time

import pytest
from PySide6.QtCore import QDateTime

from portablefix import branding, intake, report
from portablefix.audit_log import audit_log_path
from portablefix.gui import job_forms
from portablefix.settings import Settings, load_settings

RUN_ID = "20260925T120000-g20a"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x01" * 32


@pytest.fixture
def make_window(make_window):
    return functools.partial(make_window, run_id=RUN_ID)


def _system_events(tmp_path, kind, run_id=RUN_ID):
    path = audit_log_path(tmp_path, run_id)
    if not path.exists():
        return []
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [e for e in entries if e["module_id"] == "_system" and e["action_id"] == kind]


def _fill_forms(dialog: job_forms.FormsDialog) -> None:
    dialog.problem_edit.setPlainText("Pomalý štart")
    dialog.condition_checkboxes["scratches"].setChecked(True)
    dialog.condition_checkboxes["cracked_screen"].setChecked(True)
    dialog.condition_edit.setPlainText("Škrabanec na veku")
    dialog.accessories_edit.setText("nabíjačka")
    dialog.backup_combo.setCurrentIndex(dialog.backup_combo.findData("waiver"))
    dialog.password_combo.setCurrentIndex(dialog.password_combo.findData("reset"))
    dialog.check_combos["wifi"].setCurrentIndex(dialog.check_combos["wifi"].findData("pass"))
    dialog.check_combos["usb"].setCurrentIndex(dialog.check_combos["usb"].findData("fail"))
    dialog.handed_to_edit.setText("Ján Novák")
    dialog.handed_at_edit.setDateTime(QDateTime.fromString("2026-09-25 16:30", job_forms.HANDED_AT_FORMAT))


def test_job_dialog_offers_the_forms_branding_and_timer(tmp_path, make_window):
    window = make_window(Settings(language="sk"))
    window._open_job_dialog()
    texts = {b.text() for b in window._job_dialog.findChildren(job_forms.QPushButton)}
    assert {"Prevzatie / odovzdanie…", "Branding reportu…", "Spustiť"} <= texts
    assert window._work_timer_widget.time_label.text() == "0:00:00"
    # Both open over the Job details window.
    buttons = {b.text(): b for b in window._job_dialog.findChildren(job_forms.QPushButton)}
    buttons["Prevzatie / odovzdanie…"].click()
    assert window._forms_dialog.parent() is window._job_dialog
    window._forms_dialog.reject()
    buttons["Branding reportu…"].click()
    assert window._branding_dialog.parent() is window._job_dialog
    window._branding_dialog.reject()


def test_forms_are_saved_as_system_events_and_shown_again(tmp_path, make_window):
    window = make_window()
    window._open_forms_dialog()
    dialog = window._forms_dialog
    assert dialog.tabs.count() == 2
    assert [dialog.tabs.tabText(i) for i in range(2)] == ["Intake", "Hand-over"]
    _fill_forms(dialog)
    dialog.accept()

    [intake_event] = _system_events(tmp_path, intake.INTAKE_EVENT)
    [outtake_event] = _system_events(tmp_path, intake.OUTTAKE_EVENT)
    saved_intake = json.loads(intake_event["output"])
    assert saved_intake == {
        "problem": "Pomalý štart", "condition": "Škrabanec na veku",
        "condition_flags": ["scratches", "cracked_screen"], "accessories": "nabíjačka",
        "backup": "waiver", "password_handling": "reset",
    }
    assert json.loads(outtake_event["output"]) == {
        "checks": {"wifi": "pass", "usb": "fail"}, "handed_to": "Ján Novák", "handed_at": "2026-09-25 16:30",
    }

    # Opened again, the dialog shows what was saved.
    window._open_forms_dialog()
    again = window._forms_dialog
    assert again.problem_edit.toPlainText() == "Pomalý štart"
    assert again.condition_checkboxes["cracked_screen"].isChecked()
    assert not again.condition_checkboxes["liquid_damage"].isChecked()
    assert again.backup_combo.currentData() == "waiver"
    assert again.check_combos["usb"].currentData() == "fail"
    assert again.check_combos["camera"].currentData() == ""
    assert again.handed_at_edit.dateTime().toString(job_forms.HANDED_AT_FORMAT) == "2026-09-25 16:30"
    # OK without a change adds no copy to the audit log.
    again.accept()
    assert len(_system_events(tmp_path, intake.INTAKE_EVENT)) == 1
    assert len(_system_events(tmp_path, intake.OUTTAKE_EVENT)) == 1


def test_forms_have_no_password_input(tmp_path, make_window):
    window = make_window()
    window._open_forms_dialog()
    dialog = window._forms_dialog
    # The password row is a choice of how it was handled, not a text field.
    assert [dialog.password_combo.itemData(i) for i in range(dialog.password_combo.count())] == [
        "", "not_needed", "given_by_client", "reset",
    ]
    assert dialog.password_combo.isEditable() is False
    line_edits = dialog.findChildren(job_forms.QLineEdit)
    assert all(edit.echoMode() == edit.EchoMode.Normal for edit in line_edits)
    # Only the accessories, the hand-over name and the date editor's own line edit.
    assert dialog.accessories_edit in line_edits and dialog.handed_to_edit in line_edits


def test_untouched_forms_log_nothing_and_cancel_logs_nothing(tmp_path, make_window, monkeypatch):
    window = make_window()
    window._open_forms_dialog()
    window._forms_dialog.accept()
    window._open_forms_dialog()
    _fill_forms(window._forms_dialog)
    monkeypatch.setattr(job_forms.FormsDialog, "ask_unsaved", lambda self: job_forms.DISCARD)
    window._forms_dialog.reject()
    assert _system_events(tmp_path, intake.INTAKE_EVENT) == []
    assert _system_events(tmp_path, intake.OUTTAKE_EVENT) == []


def test_closing_a_changed_form_asks_and_an_untouched_one_closes_at_once(qtbot, monkeypatch):
    answers, saved = [], []
    monkeypatch.setattr(job_forms.FormsDialog, "ask_unsaved", lambda self: answers.pop(0))

    def form():
        dialog = job_forms.FormsDialog("en", None, None)
        qtbot.addWidget(dialog)
        dialog.accepted.connect(lambda: saved.append(dialog.intake_form().problem))
        dialog.show()
        return dialog

    # Untouched: no question (the empty answer list would raise).
    dialog = form()
    assert not dialog.has_changes()
    dialog.reject()
    assert not dialog.isVisible()

    dialog = form()
    dialog.problem_edit.setPlainText("Slow start")
    assert dialog.has_changes()
    answers[:] = [job_forms.KEEP_EDITING, job_forms.DISCARD]
    dialog.reject()
    assert dialog.isVisible() and dialog.problem_edit.toPlainText() == "Slow start"
    dialog.reject()
    assert not dialog.isVisible() and saved == []

    dialog = form()
    dialog.problem_edit.setPlainText("Slow start")
    answers[:] = [job_forms.SAVE]
    dialog.reject()
    assert not dialog.isVisible() and saved == ["Slow start"]
    assert dialog.confirm_button.text() == "Save" and dialog.cancel_button.text() == "Close"
    assert "at once" in dialog.reason_label.text()


def test_the_unsaved_question_keeps_editing_by_default(qtbot, monkeypatch):
    from portablefix.gui.confirm_dialog import ConfirmDialog

    def press(name):
        def run(dialog):
            assert dialog.cancel_button.isDefault() and dialog.cancel_button.text() == "Keep editing"
            buttons = {b.text(): b for b in dialog.findChildren(job_forms.QPushButton)}
            if name:
                buttons[name].click()
            else:
                dialog.reject()
            return dialog.result()
        return run

    forms = job_forms.FormsDialog("en", None, None)
    qtbot.addWidget(forms)
    for name, expected in (("", job_forms.KEEP_EDITING), ("Keep editing", job_forms.KEEP_EDITING),
                           ("Discard changes", job_forms.DISCARD), ("Save", job_forms.SAVE)):
        monkeypatch.setattr(ConfirmDialog, "exec", press(name))
        assert forms.ask_unsaved() == expected


def test_hand_over_checks_are_four_way_rows_with_a_count(qtbot):
    from PySide6.QtWidgets import QRadioButton

    forms = job_forms.FormsDialog("en", None, intake.OuttakeForm(checks={"wifi": "pass", "usb": "fail"}))
    qtbot.addWidget(forms)
    total = len(intake.OUTTAKE_CHECKS)
    assert forms.checked_label.text() == f"2 of {total} checked"
    choice = forms.check_combos["sound"]
    radios = choice.findChildren(QRadioButton)
    assert [r.text() for r in radios if r.isChecked()] == ["—"] and choice.currentData() == ""
    # Each button says which check it belongs to; the dash is spoken in words.
    names = {r.accessibleName() for r in radios}
    label = choice.accessibleName()
    assert names == {f"{label} - Pass", f"{label} - Fail", f"{label} - N/A", f"{label} - not filled in"}
    next(r for r in radios if r.text() == "N/A").click()
    assert choice.currentData() == "na" and forms.checked_label.text() == f"3 of {total} checked"
    assert forms.outtake_form().checks == {"wifi": "pass", "usb": "fail", "sound": "na"}
    choice.setCurrentIndex(0)
    assert forms.checked_label.text() == f"2 of {total} checked"


def test_a_hardware_test_from_the_form_is_saved_at_once_when_asked_to(qtbot):
    at_once = []
    forms = job_forms.FormsDialog("en", None, None, save_check=lambda key, outcome: at_once.append((key, outcome)))
    qtbot.addWidget(forms)
    forms.test_buttons["keyboard"].click()
    forms.hw_dialog.pass_button.click()
    assert at_once == [("keyboard", "pass")] and forms.check_combos["keyboard"].currentData() == "pass"
    # Already on record: closing does not ask about it.
    assert not forms.has_changes()
    forms.test_buttons["keyboard"].click()
    forms.hw_dialog.reject()
    assert at_once == [("keyboard", "pass")]


def test_job_tab_edits_client_and_note_and_shows_settings_read_only(qtbot):
    opened, toggles = [], []
    job = job_forms.JobFields(
        client="Mrs. Kovacova", note="", technician="J. Novak", redacted=True,
        load_timer_entries=lambda: [], log_timer_toggle=toggles.append, open_settings=lambda: opened.append(1),
    )
    forms = job_forms.FormsDialog("en", None, None, job=job)
    qtbot.addWidget(forms)
    assert forms.windowTitle() == "Job - Mrs. Kovacova"
    assert [forms.tabs.tabText(i) for i in range(3)] == ["Job", "Intake", "Hand-over"]
    texts = [label.text() for label in forms.findChildren(job_forms.QLabel)]
    assert "J. Novak" in texts and "names and addresses are masked" in texts
    links = [b for b in forms.findChildren(job_forms.QPushButton) if b.text() == "Change in Settings…"]
    assert len(links) == 2 and len({b.accessibleName() for b in links}) == 2
    links[0].click()
    assert opened == [1]
    forms.client_edit.setText("Mr. Novak")
    forms.note_edit.setPlainText("Called first")
    assert forms.has_changes() and forms.job_values() == ("Mr. Novak", "Called first")
    # The timer acts at once and is not an unsaved change.
    forms.accept()
    forms.work_timer.toggle()
    assert toggles == [intake.TIMER_START] and not forms.has_changes()
    assert job_forms.FormsDialog("en", None, None, job=job_forms.JobFields()).windowTitle() == "Job"


def test_clearing_a_saved_form_removes_it_from_the_report(tmp_path, make_window):
    window = make_window()
    window._open_forms_dialog()
    window._forms_dialog.problem_edit.setPlainText("Nejde Wi-Fi")
    window._forms_dialog.accept()
    window._open_forms_dialog()
    window._forms_dialog.problem_edit.setPlainText("")
    window._forms_dialog.accept()
    assert len(_system_events(tmp_path, intake.INTAKE_EVENT)) == 2
    data = report.build_report_data(tmp_path, RUN_ID, window.modules, "en", {}, {})
    assert "intake" not in data


def test_work_timer_starts_and_stops_and_is_kept_for_the_run(tmp_path, make_window):
    window = make_window()
    window._open_job_dialog()
    timer = window._work_timer_widget
    assert timer.toggle_button.text() == "Start"
    timer.toggle()
    assert timer.toggle_button.text() == "Stop"
    assert [e["decision"] for e in _system_events(tmp_path, intake.WORK_TIMER_EVENT)] == ["start"]
    window._job_dialog.reject()

    # Another window of the same run (PortableFix started again) finds it running.
    other = make_window()
    other._open_job_dialog()
    assert other._work_timer_widget.toggle_button.text() == "Stop"
    other._work_timer_widget.toggle()
    assert [e["decision"] for e in _system_events(tmp_path, intake.WORK_TIMER_EVENT)] == ["start", "stop"]
    assert other._work_timer_widget.toggle_button.text() == "Start"
    assert intake.timer_state(report.read_audit_entries(tmp_path, RUN_ID)).running_since is None


def test_work_timer_that_could_not_be_written_does_not_pretend_to_run(tmp_path, monkeypatch, make_window):
    window = make_window()
    window._open_job_dialog()
    monkeypatch.setattr(window, "_log_system_event", lambda *a, **kw: None)
    window._work_timer_widget.toggle()
    assert window._work_timer_widget.toggle_button.text() == "Start"


def test_batch_end_logs_its_duration_and_the_report_gets_the_branding(qtbot, tmp_path, monkeypatch, make_window):
    logo = branding.encode_logo(PNG)
    window = make_window(Settings(language="en", branding_company="Servis s.r.o.", branding_logo=logo))
    captured = {}

    def fake_generate_report(*args, **kwargs):
        captured.update(kwargs)
        raise OSError("stop here")

    monkeypatch.setattr(report, "generate_report", fake_generate_report)
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})
    window._batch_active = True
    window._batch_started_at = time.monotonic() - 125
    window._queue = []
    window._run_next()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)
    [event] = _system_events(tmp_path, intake.BATCH_DURATION_EVENT)
    assert 125 <= json.loads(event["output"])["seconds"] <= 135
    assert window._batch_started_at is None
    assert captured["branding"]["company"] == "Servis s.r.o."
    assert captured["branding"]["logo"] == logo


def test_branding_dialog_saves_to_settings_and_validates_the_logo(tmp_path, make_window):
    window = make_window()
    window._open_branding_dialog()
    dialog = window._branding_dialog
    assert dialog.logo_label.text() == "no logo"
    assert not dialog.remove_logo_button.isEnabled()
    fake = tmp_path / "logo.png"
    fake.write_bytes(b"GIF89a" + b"\x00" * 10)
    assert dialog.load_logo(fake) is False
    assert dialog.logo_error.text() == "The logo must be a PNG or JPEG image."
    big = tmp_path / "big.png"
    big.write_bytes(PNG + b"\x00" * branding.MAX_LOGO_BYTES)
    assert dialog.load_logo(big) is False
    assert dialog.logo_error.text() == "The logo is larger than 256 KB."
    assert dialog.logo == ""
    good = tmp_path / "good.jpg"
    good.write_bytes(PNG)
    assert dialog.load_logo(good) is True
    assert dialog.logo_error.isHidden()
    assert dialog.logo_label.text() == "logo set (1 KB)"
    dialog.company_edit.setText("  Servis s.r.o. ")
    dialog.company_id_edit.setText("12345678")
    dialog.contact_edit.setPlainText("0900 123 456")
    dialog.accept()

    saved = load_settings(tmp_path)
    assert saved.branding_company == "Servis s.r.o."
    assert saved.branding_company_id == "12345678"
    assert saved.branding_contact == "0900 123 456"
    assert branding.decode_logo(saved.branding_logo)[0] == "image/png"

    # Remove and cancel: nothing changes; remove and OK: the logo is gone.
    window._open_branding_dialog()
    window._branding_dialog.remove_logo()
    window._branding_dialog.reject()
    assert load_settings(tmp_path).branding_logo
    window._open_branding_dialog()
    window._branding_dialog.remove_logo()
    window._branding_dialog.accept()
    assert load_settings(tmp_path).branding_logo == ""
    assert load_settings(tmp_path).branding_company == "Servis s.r.o."


def test_forms_dialog_is_slovak(tmp_path, make_window):
    window = make_window(Settings(language="sk"))
    window._open_forms_dialog()
    dialog = window._forms_dialog
    assert dialog.windowTitle() == "Prevzatie a odovzdanie PC"
    assert dialog.condition_checkboxes["liquid_damage"].text() == "poškodenie tekutinou"
    assert dialog.backup_combo.itemText(2) == "Klient zálohu odmieta a riziko straty dát berie na seba"
    assert dialog.check_combos["display"].itemText(1) == "V poriadku"


def _end_batch(qtbot, window, monkeypatch):
    # A real batch end: the duration is logged and the real report written.
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})
    window._batch_active = True
    window._batch_started_at = time.monotonic() - 60
    window._queue = []
    window._run_next()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=20000)


def _report_json(tmp_path, run_id=RUN_ID):
    [path] = (tmp_path / "Reports").glob(f"*_{run_id}.json")
    return json.loads(path.read_text(encoding="utf-8"))


def test_hand_over_saved_after_the_last_batch_rewrites_the_report(qtbot, tmp_path, monkeypatch, make_window):
    # Not DRY-RUN: only a real batch's time counts as work time.
    window = make_window(Settings(language="en", dry_run=False))
    _end_batch(qtbot, window, monkeypatch)
    assert "outtake" not in _report_json(tmp_path)

    # The PC is tested and handed over after the repair.
    window._open_forms_dialog()
    window._forms_dialog.handed_to_edit.setText("Ján")
    window._forms_dialog.check_combos["wifi"].setCurrentIndex(window._forms_dialog.check_combos["wifi"].findData("pass"))
    window._forms_dialog.accept()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=20000)
    data = _report_json(tmp_path)
    assert data["outtake"]["handed_to"] == "Ján"
    assert data["outtake"]["checks"][0]["result"] == "pass"
    assert data["work_time"]["batch_count"] == 1
    assert window.console.toPlainText().splitlines()[-1] == "[PortableFix] The report was updated (intake / hand-over, work time)."


def test_timer_stopped_after_the_last_batch_rewrites_the_report(qtbot, tmp_path, monkeypatch, make_window):
    # Not DRY-RUN: only a real batch's time counts as work time.
    window = make_window(Settings(language="en", dry_run=False))
    window._open_job_dialog()
    window._work_timer_widget.toggle()
    # No report yet: nothing to rewrite, the batch end writes it.
    assert window._report_runner is None
    _end_batch(qtbot, window, monkeypatch)
    assert _report_json(tmp_path)["work_time"]["timer_running"] is True

    window._work_timer_widget.toggle()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=20000)
    assert _report_json(tmp_path)["work_time"]["timer_running"] is False


def test_forms_saved_before_any_report_do_not_write_one(tmp_path, make_window):
    window = make_window()
    window._open_forms_dialog()
    window._forms_dialog.handed_to_edit.setText("Ján")
    window._forms_dialog.accept()
    assert window._report_runner is None
    assert not (tmp_path / "Reports").exists() or not list((tmp_path / "Reports").glob("*.json"))


def test_forms_saved_during_a_batch_or_while_a_report_is_written(tmp_path, monkeypatch, make_window):
    window = make_window()
    window._report_written = True
    calls = []

    def no_runner(*args, **kwargs):
        calls.append(kwargs)
        raise AssertionError("no report may start here")

    monkeypatch.setattr(report, "ReportRunner", no_runner)
    # A running batch writes its own report at the end.
    window._batch_active = True
    window._refresh_report()
    assert calls == [] and window._report_refresh_pending is False
    # A report being written may have read the log already: one more follows.
    window._batch_active = False
    window._report_runner = object()
    window._refresh_report()
    assert calls == [] and window._report_refresh_pending is True
    started = []
    window._report_runner = None
    monkeypatch.setattr(window, "_refresh_report", lambda: started.append(True))
    window._run_pending_report_refresh()
    assert started == [True] and window._report_refresh_pending is False

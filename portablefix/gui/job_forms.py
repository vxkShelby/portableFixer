"""Intake / hand-over forms, the manual work timer and the report branding
(research G20) - reached from the Job details dialog. Everything here is
optional and never blocks a batch.

The widgets only collect and show values; main_window writes them (the
forms and the timer as `_system` audit events, the branding into
settings). Their rules live in the Qt-free intake.py and branding.py.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from PySide6.QtCore import QDateTime, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import hw_tests, style
from .confirm_dialog import MEDIUM, ConfirmDialog, DialogShell
from .mw_common import fit_lines
from .. import branding, i18n, intake

# The format of OuttakeForm.handed_at - local time, as the technician sees it.
HANDED_AT_FORMAT = "yyyy-MM-dd HH:mm"


def _combo(language: str, key_prefix: str, choices: tuple[str, ...], current: str) -> QComboBox:
    # The first item is "not filled in" - every field stays optional.
    combo = QComboBox()
    combo.addItem(i18n.translate("forms_choice_none", language), "")
    for choice in choices:
        combo.addItem(i18n.translate(f"{key_prefix}{choice}", language), choice)
    index = combo.findData(current)
    combo.setCurrentIndex(max(index, 0))
    return combo


class ResultChoice(QWidget):
    """Pass / Fail / N/A / not filled in as four radio buttons in a row, so
    the state of every check shows at a glance. Tab stops once per row, the
    arrow keys move inside it. Read and set like the combo box it replaces."""

    changed = Signal()

    def __init__(self, language: str, name: str, current: str, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # Index 0 is "not filled in", as in the combo; it is shown last.
        self._values = ("",) + tuple(intake.CHECK_RESULTS)
        self._buttons: list[QRadioButton] = []
        self.setAccessibleName(name)
        for value in self._values:
            text = i18n.translate(f"outtake_result_{value}" if value else "forms_choice_none", language)
            button = QRadioButton(text)
            spoken = text if value else i18n.translate("forms_choice_none_a11y", language)
            button.setAccessibleName(f"{name} - {spoken}")
            button.setChecked(value == (current if current in self._values else ""))
            button.toggled.connect(lambda checked: checked and self.changed.emit())
            self._buttons.append(button)
        for button in self._buttons[1:] + self._buttons[:1]:
            layout.addWidget(button)
        layout.addStretch(1)

    def currentData(self) -> str:
        return next(value for value, button in zip(self._values, self._buttons) if button.isChecked())

    def findData(self, value: str) -> int:
        return self._values.index(value) if value in self._values else -1

    def setCurrentIndex(self, index: int) -> None:
        self._buttons[index].setChecked(True)

    def itemText(self, index: int) -> str:
        return self._buttons[index].text()


@dataclass
class JobFields:
    """The Job tab (redesign PAGES.md B6). Technician and redaction are
    settings: shown here, changed in Settings through `open_settings`."""
    client: str = ""
    note: str = ""
    technician: str = ""
    redacted: bool = False
    load_timer_entries: Callable[[], list[dict]] | None = None
    log_timer_toggle: Callable[[str], None] | None = None
    open_settings: Callable[[], None] | None = None


KEEP_EDITING, SAVE, DISCARD = "keep", "save", "discard"


class FormsDialog(DialogShell):
    """Tabs: Intake (the state the PC was received in) and Hand-over (Pass /
    Fail / N/A per function, who took it and when); with `job`, a Job tab
    before them. Fields are saved by Save (the `accepted` signal). The work
    timer and, with `save_check`, a hardware test's result are saved at
    once. Closing with unsaved changes asks first."""

    def __init__(self, language: str, intake_form: intake.IntakeForm | None,
                 outtake_form: intake.OuttakeForm | None, parent=None, *, job: JobFields | None = None,
                 save_check: Callable[[str, str], None] | None = None):
        title = i18n.translate("forms_dialog_title", language)
        if job is not None:
            title = i18n.translate("job_tab", language)
            if job.client:
                title = i18n.translate("job_window_title", language).format(client=job.client)
        super().__init__(title, language=language, width=MEDIUM, parent=parent)
        self._language = language
        self._save_check = save_check
        intake_form = intake_form or intake.IntakeForm()
        outtake_form = outtake_form or intake.OuttakeForm()
        self.tabs = QTabWidget()
        if job is not None:
            self.tabs.addTab(self._build_job(job), self._t("job_tab"))
        self.tabs.addTab(self._build_intake(intake_form), self._t("forms_tab_intake"))
        self.tabs.addTab(self._build_outtake(outtake_form), self._t("forms_tab_outtake"))
        self.body.addWidget(self.tabs)
        # Which things wait for Save and which do not: a hint, not a reason
        # the button is disabled.
        self.reason_label.setObjectName("dialogFacts")
        self.reason_label.setText(self._t("forms_footer_hint"))
        self.reason_label.show()
        self.add_buttons(self._t("dialog_save"), self._t("dialog_close"))
        # A form: Enter saves, as OK did.
        self.confirm_button.setDefault(True)
        self._saved = self._state()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self._language)

    def _state(self) -> dict:
        state = {"intake": self.intake_form().to_dict(), "handed_to": self.handed_to_edit.text(),
                 "handed_at": self.handed_at_edit.dateTime().toString(HANDED_AT_FORMAT)}
        state.update({f"check:{key}": choice.currentData() for key, choice in self.check_combos.items()})
        if self.client_edit is not None:
            state["job"] = self.job_values()
        return state

    def has_changes(self) -> bool:
        return self._state() != self._saved

    def accept(self) -> None:
        super().accept()
        self._saved = self._state()

    def reject(self) -> None:
        if self.has_changes():
            answer = self.ask_unsaved()
            if answer == SAVE:
                self.accept()
                return
            if answer != DISCARD:
                return
        super().reject()

    def ask_unsaved(self) -> str:
        """Save / Discard / Keep editing; Keep editing is the default and
        the Esc answer, so nothing typed is lost by a slip."""
        dialog = ConfirmDialog(
            self._t("forms_unsaved_title"), self._t("forms_unsaved_text"), self._t("dialog_save"),
            cancel_text=self._t("forms_keep_editing"), language=self._language, parent=self,
        )
        discard = dialog.add_secondary(self._t("forms_discard"))
        discard.clicked.connect(lambda: dialog.done(2))
        try:
            return {QDialog.DialogCode.Accepted.value: SAVE, 2: DISCARD}.get(dialog.exec(), KEEP_EDITING)
        finally:
            dialog.deleteLater()

    client_edit: QLineEdit | None = None

    def _build_job(self, job: JobFields) -> QWidget:
        page = QWidget()
        grid = QFormLayout(page)
        self.client_edit = QLineEdit(job.client)
        self.client_edit.setObjectName("searchBox")
        self.client_edit.setMaxLength(120)
        grid.addRow(self._t("job_client_label"), self.client_edit)
        self.note_edit = QPlainTextEdit(job.note)
        fit_lines(self.note_edit, 4)
        self.note_edit.setTabChangesFocus(True)
        grid.addRow(self._t("job_note_label"), self.note_edit)
        if job.load_timer_entries is not None and job.log_timer_toggle is not None:
            self.work_timer = WorkTimerWidget(self._language, job.load_timer_entries, job.log_timer_toggle, parent=page)
            grid.addRow(self._t("work_timer_label"), self.work_timer)
        for label_key, value in (
            ("job_technician_row", job.technician or self._t("forms_choice_none")),
            ("job_copies_row", self._t("job_copies_masked" if job.redacted else "job_copies_plain")),
        ):
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            shown = QLabel(value)
            shown.setTextFormat(Qt.TextFormat.PlainText)
            row_layout.addWidget(shown, 1)
            if job.open_settings is not None:
                link = QPushButton(self._t("job_change_in_settings"))
                link.setObjectName("selectionBtn")
                link.setAutoDefault(False)
                link.setAccessibleName(f"{self._t(label_key)} - {self._t('job_change_in_settings')}")
                link.clicked.connect(lambda _checked=False: job.open_settings())
                row_layout.addWidget(link)
            grid.addRow(self._t(label_key), row)
        return page

    def job_values(self) -> tuple[str, str]:
        """(client, note) of the Job tab."""
        return self.client_edit.text(), self.note_edit.toPlainText()

    def _build_intake(self, form: intake.IntakeForm) -> QWidget:
        page = QWidget()
        grid = QFormLayout(page)
        self.problem_edit = QPlainTextEdit(form.problem)
        fit_lines(self.problem_edit, 3)
        self.problem_edit.setTabChangesFocus(True)
        grid.addRow(self._t("intake_problem_label"), self.problem_edit)
        flags_row = QWidget()
        # Two by two - four in a row made the dialog too wide.
        flags_layout = QGridLayout(flags_row)
        flags_layout.setContentsMargins(0, 0, 0, 0)
        self.condition_checkboxes: dict[str, QCheckBox] = {}
        for index, flag in enumerate(intake.CONDITION_FLAGS):
            box = QCheckBox(self._t(f"intake_flag_{flag}"))
            box.setChecked(flag in form.condition_flags)
            self.condition_checkboxes[flag] = box
            flags_layout.addWidget(box, index // 2, index % 2)
        grid.addRow(self._t("intake_condition_label"), flags_row)
        self.condition_edit = QPlainTextEdit(form.condition)
        self.condition_edit.setPlaceholderText(self._t("intake_condition_placeholder"))
        fit_lines(self.condition_edit, 2)
        self.condition_edit.setTabChangesFocus(True)
        # No form label of its own: a placeholder is not a name.
        self.condition_edit.setAccessibleName(self._t("intake_condition_placeholder").rstrip("…"))
        grid.addRow("", self.condition_edit)
        self.accessories_edit = QLineEdit(form.accessories)
        self.accessories_edit.setObjectName("searchBox")
        self.accessories_edit.setMaxLength(intake.MAX_ACCESSORIES_LENGTH)
        self.accessories_edit.setPlaceholderText(self._t("intake_accessories_placeholder"))
        grid.addRow(self._t("intake_accessories_label"), self.accessories_edit)
        self.backup_combo = _combo(self._language, "intake_backup_", intake.BACKUP_CHOICES, form.backup)
        grid.addRow(self._t("intake_backup_label"), self.backup_combo)
        # Only how the password was handled - there is no field for the
        # password itself, on purpose.
        self.password_combo = _combo(
            self._language, "intake_password_", intake.PASSWORD_CHOICES, form.password_handling,
        )
        self.password_combo.setToolTip(self._t("intake_password_note"))
        grid.addRow(self._t("intake_password_label"), self.password_combo)
        note = QLabel(self._t("intake_password_note"))
        note.setWordWrap(True)
        grid.addRow("", note)
        return page

    def _build_outtake(self, form: intake.OuttakeForm) -> QWidget:
        page = QWidget()
        grid = QFormLayout(page)
        # The name is the tests' and the callers'; each is a ResultChoice.
        self.check_combos: dict[str, ResultChoice] = {}
        self.test_buttons: dict[str, QPushButton] = {}
        self.hw_dialog: hw_tests.HwTestDialog | None = None
        self.checked_label = QLabel()
        grid.addRow("", self.checked_label)
        for key in intake.OUTTAKE_CHECKS:
            label_text = self._t(f"outtake_check_{key}")
            combo = ResultChoice(self._language, label_text, form.checks.get(key, ""))
            combo.changed.connect(self._update_checked)
            self.check_combos[key] = combo
            if key not in hw_tests.TESTS:
                grid.addRow(label_text, combo)
                continue
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.addWidget(combo, 1)
            test_button = QPushButton(self._t("hw_test_button"))
            test_button.setAccessibleName(f"{self._t('hw_test_button')} - {label_text}")
            test_button.setObjectName("selectionBtn")
            test_button.clicked.connect(lambda _checked=False, k=key: self.open_hw_test(k))
            self.test_buttons[key] = test_button
            row_layout.addWidget(test_button)
            grid.addRow(label_text, row)
        self.handed_to_edit = QLineEdit(form.handed_to)
        self.handed_to_edit.setObjectName("searchBox")
        self.handed_to_edit.setMaxLength(intake.MAX_NAME_LENGTH)
        grid.addRow(self._t("outtake_handed_to_label"), self.handed_to_edit)
        when_row = QWidget()
        when_layout = QHBoxLayout(when_row)
        when_layout.setContentsMargins(0, 0, 0, 0)
        saved = QDateTime.fromString(form.handed_at, HANDED_AT_FORMAT) if form.handed_at else QDateTime()
        self.handed_at_edit = QDateTimeEdit(saved if saved.isValid() else QDateTime.currentDateTime())
        self.handed_at_edit.setDisplayFormat(HANDED_AT_FORMAT)
        self.handed_at_edit.setCalendarPopup(True)
        when_layout.addWidget(self.handed_at_edit, 1)
        now_button = QPushButton(self._t("outtake_now_button"))
        now_button.setObjectName("selectionBtn")
        now_button.clicked.connect(lambda _checked=False: self.handed_at_edit.setDateTime(QDateTime.currentDateTime()))
        when_layout.addWidget(now_button)
        # The form label's buddy is the row, not the field.
        self.handed_at_edit.setAccessibleName(self._t("outtake_handed_at_label").rstrip(":"))
        grid.addRow(self._t("outtake_handed_at_label"), when_row)
        self._update_checked()
        return page

    def _update_checked(self) -> None:
        done = sum(1 for choice in self.check_combos.values() if choice.currentData())
        self.checked_label.setText(self._t("outtake_checked_count").format(count=done, total=len(self.check_combos)))

    def open_hw_test(self, key: str) -> None:
        """Opens the hardware test for one check (P-10); its Pass / Fail
        fills in that check's field and, with `save_check`, is saved at once
        like a test from the hardware list. Window-modal, not exec(): the
        form stays responsive and tests can click the result."""
        self.hw_dialog = hw_tests.HwTestDialog(key, self._language, self)
        self.hw_dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog = self.hw_dialog

        def done(_code: int) -> None:
            combo = self.check_combos[key]
            if dialog.outcome:
                combo.setCurrentIndex(max(combo.findData(dialog.outcome), 0))
                if self._save_check is not None:
                    self._save_check(key, dialog.outcome)
                    self._saved[f"check:{key}"] = dialog.outcome
            if self.hw_dialog is dialog:
                self.hw_dialog = None  # WA_DeleteOnClose deletes it
        dialog.finished.connect(done)
        dialog.open()

    def intake_form(self) -> intake.IntakeForm:
        return intake.IntakeForm.from_dict({
            "problem": self.problem_edit.toPlainText(),
            "condition": self.condition_edit.toPlainText(),
            "condition_flags": [flag for flag, box in self.condition_checkboxes.items() if box.isChecked()],
            "accessories": self.accessories_edit.text(),
            "backup": self.backup_combo.currentData() or "",
            "password_handling": self.password_combo.currentData() or "",
        })

    def outtake_form(self) -> intake.OuttakeForm:
        return intake.OuttakeForm.from_dict({
            "checks": {key: combo.currentData() for key, combo in self.check_combos.items() if combo.currentData()},
            "handed_to": self.handed_to_edit.text(),
            "handed_at": self.handed_at_edit.dateTime().toString(HANDED_AT_FORMAT),
        })


class WorkTimerWidget(QWidget):
    """The optional manual timer on the Job details (G20): start / stop,
    the total so far. Its state is read back from the run's audit log every
    time - what the widget shows is what the report will count."""

    def __init__(self, language: str, load_entries: Callable[[], list[dict]],
                 log_toggle: Callable[[str], None], parent=None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        super().__init__(parent)
        self._language = language
        self._load_entries = load_entries
        self._log_toggle = log_toggle
        self._clock = clock
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.time_label = QLabel()
        layout.addWidget(self.time_label, 1)
        self.toggle_button = QPushButton()
        self.toggle_button.setObjectName("selectionBtn")
        self.toggle_button.clicked.connect(lambda _checked=False: self.toggle())
        layout.addWidget(self.toggle_button)
        self.setToolTip(i18n.translate("work_timer_tooltip", language))
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._refresh_label)
        self.reload()

    def reload(self) -> None:
        self.state = intake.timer_state(self._load_entries())
        running = self.state.running_since is not None
        self.toggle_button.setText(i18n.translate("work_timer_stop" if running else "work_timer_start", self._language))
        if running:
            self._tick.start(1000)
        else:
            self._tick.stop()
        self._refresh_label()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def hideEvent(self, event) -> None:
        # The Job details dialog is closed, not deleted: no ticking behind it.
        self._tick.stop()
        super().hideEvent(event)

    def _refresh_label(self) -> None:
        self.time_label.setText(intake.format_clock(self.state.total_seconds(self._clock())))

    def toggle(self) -> None:
        running = self.state.running_since is not None
        self._log_toggle(intake.TIMER_STOP if running else intake.TIMER_START)
        # Re-read: a write that failed (the USB stick was pulled) leaves the
        # timer as it was instead of showing time that is not on record.
        self.reload()


class BrandingForm(QWidget):
    """Company, company ID (IČO), contact and logo for the report header,
    with the logo's picture and a preview of the header. The logo is
    checked (magic bytes, size) as soon as it is picked; a bad one is
    refused here with the reason, never saved. `changed` fires when a field
    is left or the logo changes."""

    changed = Signal()

    def __init__(self, language: str, values: dict, parent=None):
        super().__init__(parent)
        self._language = language
        self.logo = values.get("logo", "") if branding.decode_logo(values.get("logo")) else ""
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(self._t("branding_hint"))
        hint.setWordWrap(True)
        form.addRow(hint)
        self.company_edit = QLineEdit(values.get("company", ""))
        self.company_edit.setObjectName("searchBox")
        self.company_edit.setMaxLength(branding.MAX_COMPANY_LENGTH)
        form.addRow(self._t("branding_company_label"), self.company_edit)
        self.company_id_edit = QLineEdit(values.get("company_id", ""))
        self.company_id_edit.setObjectName("searchBox")
        self.company_id_edit.setMaxLength(branding.MAX_COMPANY_ID_LENGTH)
        form.addRow(self._t("branding_company_id_label"), self.company_id_edit)
        self.contact_edit = QPlainTextEdit(values.get("contact", ""))
        fit_lines(self.contact_edit, 2)
        self.contact_edit.setTabChangesFocus(True)
        form.addRow(self._t("branding_contact_label"), self.contact_edit)
        logo_row = QWidget()
        logo_layout = QHBoxLayout(logo_row)
        logo_layout.setContentsMargins(0, 0, 0, 0)
        self.logo_picture = QLabel()
        logo_layout.addWidget(self.logo_picture)
        self.logo_label = QLabel()
        logo_layout.addWidget(self.logo_label, 1)
        self.choose_button = QPushButton(self._t("branding_logo_choose"))
        self.choose_button.setObjectName("selectionBtn")
        self.choose_button.setAutoDefault(False)
        self.choose_button.setAccessibleName(f"{self._t('branding_logo_label')} {self._t('branding_logo_choose')}")
        self.choose_button.clicked.connect(lambda _checked=False: self._choose_logo())
        logo_layout.addWidget(self.choose_button)
        self.remove_logo_button = QPushButton(self._t("branding_logo_remove"))
        self.remove_logo_button.setObjectName("selectionBtn")
        self.remove_logo_button.setAutoDefault(False)
        self.remove_logo_button.setAccessibleName(f"{self._t('branding_logo_label')} {self._t('branding_logo_remove')}")
        self.remove_logo_button.clicked.connect(lambda _checked=False: self.remove_logo())
        logo_layout.addWidget(self.remove_logo_button)
        form.addRow(self._t("branding_logo_label"), logo_row)
        self.logo_error = QLabel("")
        self.logo_error.setObjectName("dialogNotice")
        self.logo_error.setProperty("kind", "warning")
        self.logo_error.setWordWrap(True)
        self.logo_error.setVisible(False)
        form.addRow("", self.logo_error)
        self.preview_label = QLabel()
        self.preview_label.setObjectName("historyText")
        self.preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_label.setWordWrap(True)
        form.addRow(self._t("branding_preview_label"), self.preview_label)
        for edit in (self.company_edit, self.company_id_edit):
            edit.textChanged.connect(self._refresh_preview)
            edit.editingFinished.connect(self.changed)
        self.contact_edit.textChanged.connect(self._refresh_preview)
        self._refresh_logo()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self._language)

    def _refresh_preview(self, *_args) -> None:
        values = self.values()
        first = " · ".join(part for part in (
            values["company"],
            f"{self._t('branding_company_id_label')} {values['company_id']}" if values["company_id"] else "",
        ) if part)
        self.preview_label.setText("\n".join(part for part in (first, values["contact"]) if part) or "—")

    def _refresh_logo(self) -> None:
        pixmap = QPixmap()
        if self.logo:
            size_kb = max(1, round(len(self.logo) * 3 / 4 / 1024))
            self.logo_label.setText(self._t("branding_logo_set").format(size=size_kb))
            pixmap.loadFromData(base64.b64decode(self.logo))
        else:
            self.logo_label.setText(self._t("branding_logo_none"))
        if not pixmap.isNull():
            pixmap = pixmap.scaledToHeight(40, Qt.TransformationMode.SmoothTransformation)
        self.logo_picture.setPixmap(pixmap)
        self.logo_picture.setVisible(not pixmap.isNull())
        self.remove_logo_button.setEnabled(bool(self.logo))
        self._refresh_preview()

    def _choose_logo(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self._t("branding_logo_label"), "", self._t("branding_logo_filter"))
        if path:
            self.load_logo(path)

    def load_logo(self, path) -> bool:
        """Takes the logo from `path` when it passes the checks; otherwise
        keeps the previous one and says why. True when it was taken."""
        try:
            self.logo = branding.load_logo_file(path)
        except branding.LogoError as error:
            reason = self._t(f"branding_logo_{error.code}")
            self.logo_error.setText(reason)
            self.logo_error.setVisible(True)
            # Heard, not only seen: the reason is read with the button the
            # focus goes back to.
            self.choose_button.setAccessibleDescription(reason)
            self.choose_button.setFocus()
            return False
        self._clear_error()
        self._refresh_logo()
        self.changed.emit()
        return True

    def _clear_error(self) -> None:
        self.logo_error.setVisible(False)
        self.choose_button.setAccessibleDescription("")

    def remove_logo(self) -> None:
        self.logo = ""
        self._clear_error()
        self._refresh_logo()
        self.changed.emit()

    def values(self) -> dict:
        return {
            "company": branding.clean_text(self.company_edit.text(), branding.MAX_COMPANY_LENGTH),
            "company_id": branding.clean_text(self.company_id_edit.text(), branding.MAX_COMPANY_ID_LENGTH),
            "contact": branding.clean_text(self.contact_edit.toPlainText(), branding.MAX_CONTACT_LENGTH),
            "logo": self.logo,
        }


class BrandingDialog(QDialog):
    """The branding form in a dialog of its own, saved by OK. Settings
    shows the same form as a section (settings_dialog)."""

    def __init__(self, language: str, values: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.translate("branding_dialog_title", language))
        self.setStyleSheet(style.stylesheet())
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        self.form = BrandingForm(language, values, self)
        layout.addWidget(self.form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(i18n.translate("dialog_cancel", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def __getattr__(self, name: str):
        # The form's fields and methods, as when the dialog held them itself.
        if name == "form":
            raise AttributeError(name)
        return getattr(self.form, name)

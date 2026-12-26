"""The Settings dialog (redesign PAGES.md B12, DECISIONS.md C3, C4, D6): one
home for every switch, each with its explanation as visible text.

The dialog only shows values and reports changes; the main window owns the
settings. `values` is what to show, `actions` the handlers of the buttons (a
button without a handler is not shown), and `changed(key, value)` fires for
each setting: at once, except "language" and "home_mode", which rebuild the
window and so fire when the dialog closes.

values: language, theme, home_mode, technician_name, branding (dict),
redact_for_client, quiet_mode, winget_auto_check, version, update_status,
data_dir, data_size, integrity_mismatches (None while checking), read_only,
busy_reason (why language and view cannot change now).
actions: check_updates, update_details, open_data_folder, open_reports_page,
export_visits, purge_data, show_guide, open_logs, report_problem,
export_diagnostics, show_integrity."""

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QRadioButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)

from . import style
from .. import i18n
from ..settings import MAX_TECHNICIAN_NAME_LENGTH
from .confirm_dialog import LARGE, WARNING, DialogShell
from .job_forms import BrandingForm

SECTIONS = ("general", "technician", "updates", "data", "help")
# Hidden in the Home view, as their features are.
_TECHNICIAN_ONLY = ("technician",)


class SettingsDialog(DialogShell):
    changed = Signal(str, object)

    def __init__(self, language: str, values: dict, actions: dict[str, Callable[[], None]] | None = None, parent=None):
        super().__init__(i18n.translate("settings_button_tooltip", language), language=language, width=LARGE, parent=parent)
        self._values = dict(values)
        self._actions = actions or {}
        # What the window was told last; language and view only on close.
        self._pending = {"language": self._values.get("language", language), "home_mode": bool(self._values.get("home_mode"))}
        self._sent = dict(self._pending)
        self.buttons_by_action: dict[str, QPushButton] = {}

        if self._values.get("read_only"):
            self._notice(self.body, self._t("settings_read_only"))
        columns = QHBoxLayout()
        self.section_list = QListWidget()
        self.section_list.setObjectName("categoryList")
        self.section_list.setAccessibleName(self._t("settings_sections_a11y"))
        self.section_list.setFixedWidth(200)
        self.stack = QStackedWidget()
        self.sections: list[str] = []
        for name in SECTIONS:
            if name in _TECHNICIAN_ONLY and self._pending["home_mode"]:
                continue
            title = self._t(f"settings_section_{name}")
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(12, 0, 12, 0)
            heading = QLabel(title)
            heading.setObjectName("sectionHeading")
            layout.addWidget(heading)
            getattr(self, f"_build_{name}")(layout)
            layout.addStretch(1)
            # The section scrolls, never the dialog.
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setAccessibleName(title)
            scroll.setWidget(page)
            scroll.viewport().setAutoFillBackground(False)
            page.setAutoFillBackground(False)
            self.stack.addWidget(scroll)
            self.section_list.addItem(title)
            self.sections.append(name)
        self.section_list.currentRowChanged.connect(self._on_section)
        self.section_list.setCurrentRow(0)
        columns.addWidget(self.section_list)
        columns.addWidget(self.stack, 1)
        self.body.addLayout(columns, 1)
        self.add_close()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self.language)

    def show_section(self, name: str) -> None:
        """E.g. "help" for F1 and "Keyboard shortcuts"."""
        if name in self.sections:
            self.section_list.setCurrentRow(self.sections.index(name))

    def _on_section(self, row: int) -> None:
        self._flush()
        self.stack.setCurrentIndex(row)

    # -- small builders --------------------------------------------------

    def _text(self, layout, text: str, name: str = "") -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        # Paths and names: never markup.
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)
        return label

    def _notice(self, layout, text: str) -> QLabel:
        label = self._text(layout, f"{self._t('review_warning')}: {text}", "dialogNotice")
        label.setProperty("kind", WARNING)
        return label

    def _radios(self, layout, title: str, options: list[tuple[object, str]], current, on_pick) -> dict:
        """One exclusive row with its title; Tab stops once, arrows move."""
        self._text(layout, title)
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        radios = {}
        for value, text in options:
            radio = QRadioButton(text)
            radio.setAccessibleName(f"{title}: {text}")
            radio.setChecked(value == current)
            radio.toggled.connect(lambda checked, v=value: checked and on_pick(v))
            row_layout.addWidget(radio)
            radios[value] = radio
        row_layout.addStretch(1)
        layout.addWidget(row)
        return radios

    def _switch(self, layout, key: str, text: str, explanation: str) -> QCheckBox:
        """A tick with its explanation on screen, not in a tooltip."""
        box = QCheckBox(text)
        box.setChecked(bool(self._values.get(key)))
        box.setAccessibleDescription(explanation)
        box.toggled.connect(lambda checked: self.changed.emit(key, checked))
        layout.addWidget(box)
        if explanation:
            self._text(layout, explanation, "summaryHint")
        return box

    def _action_row(self, layout, entries: list[tuple[str, str]]) -> None:
        row = QHBoxLayout()
        for action, text in entries:
            handler = self._actions.get(action)
            if handler is None:
                continue
            button = QPushButton(text)
            button.setObjectName("selectionBtn")
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, h=handler: h())
            row.addWidget(button)
            self.buttons_by_action[action] = button
        row.addStretch(1)
        layout.addLayout(row)

    # -- sections --------------------------------------------------------

    def _build_general(self, layout) -> None:
        # Each language by its own name, so it can be found in the wrong one.
        self.language_radios = self._radios(
            layout, self._t("settings_language"), [("sk", "Slovenčina"), ("en", "English")],
            self._pending["language"], lambda value: self._pending.__setitem__("language", value),
        )
        self.theme_radios = self._radios(
            layout, self._t("settings_menu_theme"), [(value, self._t(f"theme_{value}")) for value in style.THEMES],
            self._values.get("theme", "auto"), lambda value: self.changed.emit("theme", value),
        )
        self.view_radios = self._radios(
            layout, self._t("settings_view"),
            [(False, self._t("wizard_mode_tech")), (True, self._t("wizard_mode_home"))],
            self._pending["home_mode"], lambda value: self._pending.__setitem__("home_mode", value),
        )
        self._text(layout, self._t("home_mode_toggle_tip"), "summaryHint")
        busy = self._values.get("busy_reason", "")
        self._text(layout, busy or self._t("settings_applied_on_close"), "summaryHint")
        for radio in (*self.language_radios.values(), *self.view_radios.values()):
            radio.setEnabled(not busy)
            radio.setAccessibleDescription(busy)

    def _build_technician(self, layout) -> None:
        name_label = self._text(layout, self._t("settings_technician_name"))
        self.technician_edit = QLineEdit(self._values.get("technician_name", ""))
        self.technician_edit.setObjectName("searchBox")
        self.technician_edit.setMaxLength(MAX_TECHNICIAN_NAME_LENGTH)
        self.technician_edit.editingFinished.connect(self._flush)
        name_label.setBuddy(self.technician_edit)
        layout.addWidget(self.technician_edit)
        self.branding_form = BrandingForm(self.language, self._values.get("branding") or {})
        self._sent.update(technician_name=self.technician_edit.text().strip(), branding=self.branding_form.values())
        self.branding_form.changed.connect(self._flush)
        layout.addWidget(self.branding_form)
        self.redact_checkbox = self._switch(
            layout, "redact_for_client", self._t("job_redact_label"), self._t("job_redact_tooltip"),
        )

    def _build_updates(self, layout) -> None:
        status = self._values.get("update_status", "")
        self._text(layout, " · ".join(part for part in (f"PortableFix {self._values.get('version', '')}".strip(), status) if part))
        self._action_row(layout, [
            ("check_updates", self._t("settings_check_now")), ("update_details", self._t("shell_update_details")),
        ])
        # The answer to "Check now": the status bar is behind this dialog.
        self.update_answer = self._text(layout, "")
        self.update_answer.hide()
        self.quiet_checkbox = self._switch(layout, "quiet_mode", self._t("quiet_mode_toggle"), self._t("quiet_mode_tooltip"))
        self.winget_checkbox = self._switch(layout, "winget_auto_check", self._t("settings_menu_winget_auto"), "")

    def show_update_answer(self, text: str) -> None:
        self.update_answer.setText(text)
        self.update_answer.show()

    def _build_data(self, layout) -> None:
        self._text(layout, self._t("settings_data_line").format(
            path=self._values.get("data_dir", ""), size=self._values.get("data_size", ""),
        ).removesuffix(" · "))
        if "export_visits" in self._actions or "purge_data" in self._actions:
            # Only for a caller without a Reports page; the main window passes neither.
            self._action_row(layout, [
                ("export_visits", self._t("settings_menu_visits")), ("purge_data", self._t("settings_menu_purge")),
            ])
        else:
            # One home for export and deletion: next to the list of what they touch (C3).
            self._text(layout, self._t("settings_data_pointer"), "summaryHint")
        entries = [("open_data_folder", self._t("settings_menu_reports"))]
        if not self._pending["home_mode"]:
            entries.append(("open_reports_page", self._t("settings_open_reports_page")))
        self._action_row(layout, entries)

    def _build_help(self, layout) -> None:
        mismatches = self._values.get("integrity_mismatches")
        integrity = self._t("about_integrity_pending" if mismatches is None else "about_integrity_ok")
        if mismatches:
            integrity = self._t("about_integrity_changed").format(count=len(mismatches))
            # A failed check is a notice, not part of a sentence.
            self.integrity_notice = self._notice(layout, self._t("settings_integrity_notice").format(count=len(mismatches)))
            self._action_row(layout, [("show_integrity", self._t("settings_show_files"))])
        self._text(layout, self._t("settings_version").format(version=self._values.get("version", ""), integrity=integrity))
        self._action_row(layout, [
            ("show_guide", self._t("settings_menu_help")), ("open_logs", self._t("open_log")),
        ])
        self._action_row(layout, [
            ("report_problem", self._t("report_bug_button")), ("export_diagnostics", self._t("export_diagnostics_button")),
        ])
        heading = QLabel(self._t("shortcuts_title"))
        heading.setObjectName("sectionHeading")
        layout.addWidget(heading)
        self._text(layout, self._t("shortcuts_body"))

    # -- telling the window ----------------------------------------------

    def _emit_if_new(self, key: str, value) -> None:
        if self._sent.get(key) != value:
            self._sent[key] = value
            self.changed.emit(key, value)

    def _flush(self) -> None:
        """Text fields: sent when left, and once more before closing."""
        if "technician" in self.sections and hasattr(self, "branding_form"):
            self._emit_if_new("technician_name", self.technician_edit.text().strip())
            self._emit_if_new("branding", self.branding_form.values())

    def done(self, result: int) -> None:
        self._flush()
        super().done(result)
        # Last: these rebuild the window this dialog belongs to.
        for key in ("language", "home_mode"):
            self._emit_if_new(key, self._pending[key])

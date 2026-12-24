"""Settings menu, appearance, job/branding dialogs and presets."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QWidget,
)

from . import hw_tests, job_forms, style
from .. import intake, visits
from ..settings import (
    MAX_CUSTOM_PRESETS,
    MAX_PRESET_NAME_LENGTH,
    MAX_TECHNICIAN_NAME_LENGTH,
    PRESETS,
    save_settings,
)
from ..version import APP_VERSION
from .mw_common import CUSTOM_PRESET_PREFIX, VISIBLE_CUSTOM_PRESETS, _thread_running, fit_lines


class SettingsMixin:
    """Settings menu, appearance, job/branding dialogs and presets.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _build_settings_button(self) -> QToolButton:
        """B13: the one place for the settings that were scattered over the
        sysinfo panel, the Job dialog and the dashboard. The actions only
        forward to the existing widgets and handlers; their state is
        re-read from them each time the menu opens."""
        button = self._make_icon_button("Settings", "⚙", self._t("settings_button_tooltip"))
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.settings_button = button
        menu = QMenu(button)
        # C9: here only while a newer PortableFix is known (_refresh_update_indicator).
        self.update_menu_action = menu.addAction("")
        self.update_menu_action.triggered.connect(lambda _checked=False: self._on_update_button_clicked())
        self.update_menu_action.setVisible(False)
        target_language = "English" if self.settings.language == "sk" else "Slovenčina"
        menu.addAction(self._t("language_switch_tooltip").format(language=target_language)).triggered.connect(
            lambda _checked=False: self._on_toggle_language())
        # Parent it explicitly and hold a reference: PySide can free the
        # submenu returned by addMenu(str) once the Python wrapper is collected.
        theme_menu = QMenu(self._t("settings_menu_theme"), menu)
        menu.addMenu(theme_menu)
        self._theme_menu = theme_menu
        theme_actions = {}
        for value in style.THEMES:
            theme_actions[value] = theme_menu.addAction(self._t(f"theme_{value}"))
            theme_actions[value].setCheckable(True)
            theme_actions[value].triggered.connect(lambda _checked=False, v=value: self._set_theme(v))
        scheme_changed = getattr(QGuiApplication.styleHints(), "colorSchemeChanged", None)
        if scheme_changed is not None and not getattr(self, "_scheme_hooked", False):
            self._scheme_hooked = True
            scheme_changed.connect(self._on_color_scheme_changed)
        home = menu.addAction(self._t("home_mode_toggle"))
        home.setCheckable(True)
        home.setToolTip(self._t("home_mode_toggle_tip"))
        home.triggered.connect(lambda checked: self._set_home_mode(checked))
        # Quiet mode (G33) is switched here; the "This PC" panel shows its effect.
        quiet = menu.addAction(self._t("quiet_mode_toggle"))
        quiet.setCheckable(True)
        quiet.setToolTip(self._t("quiet_mode_tooltip"))
        quiet.setChecked(self.settings.quiet_mode)
        quiet.toggled.connect(self._on_quiet_mode_toggled)
        self.quiet_mode_action = quiet
        winget_auto = menu.addAction(self._t("settings_menu_winget_auto"))
        winget_auto.setCheckable(True)
        winget_auto.toggled.connect(lambda checked: self.winget_auto_check_checkbox.setChecked(checked))
        menu.addSeparator()
        redact = menu.addAction(self._t("job_redact_label"))
        redact.setCheckable(True)
        redact.toggled.connect(self._set_redact_for_client)
        menu.addAction(self._t("settings_menu_technician")).triggered.connect(
            lambda _checked=False: self._open_job_dialog())
        menu.addAction(self._t("job_branding_button")).triggered.connect(
            lambda _checked=False: self._open_branding_dialog())
        menu.addSeparator()
        menu.addAction(self._t("settings_menu_reports")).triggered.connect(
            lambda _checked=False: self._open_reports_folder())
        menu.addAction(self._t("settings_menu_visits")).triggered.connect(
            lambda _checked=False: self._export_visits_log())
        menu.addAction(self._t("settings_menu_purge")).triggered.connect(
            lambda _checked=False: self._purge_client_data())
        menu.addSeparator()
        menu.addAction(self._t("settings_menu_help")).triggered.connect(
            lambda _checked=False: self._show_first_run_hint())
        menu.addAction(f"{self._t('shortcuts_title')}\tF1").triggered.connect(
            lambda _checked=False: self._show_shortcuts_help())
        menu.addAction(self._t("export_diagnostics_button")).triggered.connect(
            lambda _checked=False: self._on_export_diagnostics_clicked())
        menu.addAction(self._t("report_bug_button")).triggered.connect(
            lambda _checked=False: self._on_report_bug_clicked())
        menu.addAction(self._t("settings_menu_about")).triggered.connect(
            lambda _checked=False: self._show_about())

        def sync() -> None:
            # setChecked on an unchanged value emits nothing, so this
            # cannot re-trigger the handlers it mirrors.
            home.setChecked(self.settings.home_mode)
            quiet.setChecked(self.settings.quiet_mode)
            winget_auto.setChecked(self.winget_auto_check_checkbox.isChecked())
            redact.setChecked(self.settings.redact_for_client)
            for value, action in theme_actions.items():
                action.setChecked(value == self.settings.theme)

        menu.aboutToShow.connect(sync)
        button.setMenu(menu)
        self._settings_menu = menu
        return button

    def _open_reports_folder(self) -> None:
        folder = self.state_dir / "Reports"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _export_visits_log(self) -> None:
        """Ask where to save the visits log (every PC's runs on this stick,
        visits.py) and write it as CSV; masked when "Redact for the client" is on."""
        dest, _ = QFileDialog.getSaveFileName(
            self, self._t("settings_menu_visits").rstrip("…"), str(self.state_dir / "Reports" / "visits.csv"),
            self._t("visits_filter"),
        )
        if not dest:
            return
        rows = visits.collect_visits(self.state_dir / "Reports", redact=self.settings.redact_for_client)
        try:
            saved = visits.write_csv(rows, Path(dest), self.settings.language)
        except OSError as exc:
            self._show_error(self, self._t("visits_title"), self._t("visits_failed"), exc)
            return
        self._append_console(self._t("visits_saved").format(count=len(rows), path=saved))

    def _about_text(self) -> str:
        if self.integrity_mismatches is None:
            integrity = self._t("about_integrity_pending")
        elif self.integrity_mismatches:
            integrity = self._t("about_integrity_changed").format(count=len(self.integrity_mismatches))
        else:
            integrity = self._t("about_integrity_ok")
        return self._t("about_text").format(
            version=APP_VERSION, integrity=integrity, state_dir=self.state_dir, logs_dir=self.state_dir / "Logs",
        )

    def _show_about(self) -> None:
        QMessageBox.information(self, self._t("settings_menu_about").rstrip("…"), self._about_text())

    def _preset_action_ids(self, preset_key: str) -> list[str]:
        if preset_key.startswith(CUSTOM_PRESET_PREFIX):
            return self.settings.custom_presets.get(preset_key[len(CUSTOM_PRESET_PREFIX):], [])
        return PRESETS.get(preset_key, [])

    def _apply_preset(self, preset_key: str) -> None:
        wanted = [aid for aid in self._preset_action_ids(preset_key) if aid in self._action_checkboxes]
        self._apply_selection(list(self._action_checkboxes), "none")
        if preset_key.startswith(CUSTOM_PRESET_PREFIX):
            # A custom preset is a snapshot of boxes the technician checked
            # by hand, opt-out ones (drv_restore_backup, ...) included - the
            # bulk "all" path would silently drop exactly those, so restore
            # every saved id as-is.
            for action_id in wanted:
                self._action_checkboxes[action_id].setChecked(True)
        else:
            self._apply_selection(wanted, "all")
        # Exclusive QButtonGroup membership already unchecks the other two
        # preset buttons on a real click; set this one explicitly too so the
        # highlight is correct even when _apply_preset is called directly
        # (e.g. from tests) for a key with no matching button.
        button = self._preset_buttons.get(preset_key)
        if button is not None:
            button.setChecked(True)
        # What "exactly this preset" means for the question a later preset
        # asks before it replaces a selection made by hand (D1).
        self._lit_preset_selection = frozenset(
            aid for aid, cb in self._action_checkboxes.items() if cb.isChecked())
        # Jump the sidebar to the category holding the first action the
        # preset just selected - without this, applying a preset checked
        # the right boxes correctly but left whichever category the sidebar
        # already happened to be on visible, which usually wasn't the one
        # the preset actually touched.
        self._reveal_actions(wanted)

    def _make_selection_button(self, text: str, on_click) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("selectionBtn")
        # clicked(bool) would overwrite a lambda's bound default argument,
        # so swallow the checked flag before invoking the handler.
        button.clicked.connect(lambda _checked=False: on_click())
        return button

    def _make_preset_button(self, text: str, preset_key: str) -> QPushButton:
        # A distinct objectName/checkable state from selectionBtn on purpose -
        # selectionBtn is shared by many one-shot action buttons elsewhere in
        # this file, and those must stay plain (non-toggling) buttons.
        button = self._make_selection_button(text, lambda: self._on_preset_clicked(preset_key))
        button.setObjectName("presetBtn")
        button.setCheckable(True)
        self._preset_button_group.addButton(button)
        self._preset_buttons[preset_key] = button
        return button

    def _preset_name(self, preset_key: str) -> str:
        if preset_key.startswith(CUSTOM_PRESET_PREFIX):
            return preset_key[len(CUSTOM_PRESET_PREFIX):]
        return self._t(f"preset_{preset_key}")

    def _preset_button_text(self, preset_key: str) -> str:
        """The name and how many of its actions this view lists."""
        count = sum(aid in self._listed_ids for aid in self._preset_action_ids(preset_key))
        return f"{self._preset_name(preset_key)} · {count}"

    def _on_preset_clicked(self, preset_key: str) -> None:
        """A click on a preset, on the Overview or in the Selection menu.
        D1: a preset replaces the selection and asks first when that would
        lose ticks made by hand; then the run bar says what it did."""
        name = self._preset_name(preset_key)
        if not self._confirm_replace_selection(name):
            # The click has lit the button already; nothing matches a preset now.
            self._clear_lit_preset()
            return
        self._apply_preset(preset_key)
        self._say_selection(self._t("shell_did_preset").format(name=name, count=len(self._lit_preset_selection)))

    def _clear_lit_preset(self) -> None:
        self._lit_preset_selection = None
        # An exclusive QButtonGroup refuses to drop to zero checked buttons
        # through setChecked(False) on the checked one - lift exclusivity for
        # the moment it takes.
        self._preset_button_group.setExclusive(False)
        for button in self._preset_button_group.buttons():
            button.setChecked(False)
        self._preset_button_group.setExclusive(True)

    def _job_info(self) -> dict:
        return {
            "technician": self.settings.technician_name,
            "client": self._job_client,
            "note": self._job_note,
        }

    def _refresh_job_button(self) -> None:
        client = self._job_client
        if client:
            shown = client if len(client) <= 24 else client[:23] + "…"
            self.job_button.setText(self._t("job_button_set").format(client=shown))
        else:
            self.job_button.setText(self._t("job_button"))
        self.job_button.setProperty("set", bool(client or self.settings.technician_name))
        self.job_button.style().unpolish(self.job_button)
        self.job_button.style().polish(self.job_button)
        # The same facts on the Job page (absent in Home mode).
        summary = getattr(self, "job_summary_label", None)
        if summary is not None:
            job = self._job_info()
            filled = any(job.values())
            summary.setText(
                " · ".join(
                    f"{self._t(f'shell_job_{field}')}: {job[field]}"
                    for field in ("client", "technician", "note") if job[field]
                ) if filled else self._t("shell_job_empty")
            )
            self.job_edit_button.setText(self._t("shell_job_edit" if filled else "shell_job_fill"))

    def _set_job(self, technician: str, client: str, note: str) -> None:
        technician = technician.strip()[:MAX_TECHNICIAN_NAME_LENGTH]
        if technician != self.settings.technician_name:
            self.settings.technician_name = technician
            self._persist_settings()
        self._job_client = client.strip()[:120]
        self._job_note = note.strip()[:2000]
        self._refresh_job_button()

    def _set_theme(self, value: str) -> None:
        """Appearance menu: remember the choice and re-skin right away."""
        if value in style.THEMES and value != self.settings.theme:
            self.settings.theme = value
            self._persist_settings()
        self._apply_theme()

    def _on_color_scheme_changed(self, _scheme=None) -> None:
        if self.settings.theme == "auto":
            self._apply_theme()

    def _apply_theme(self) -> None:
        style.set_theme(self.settings.theme)
        sheet = style.stylesheet()
        # Review G10: no app-wide sheet (it repolished every widget twice) -
        # the window's own sheet reaches its menus, tooltips and child boxes.
        self.setStyleSheet(sheet)
        if self._console_window is not None:
            self._console_window.setStyleSheet(sheet)
        self._refresh_icons()
        # G21: lines already printed take the new theme's colours too.
        self._refill_console(self.console.toPlainText())

    def _set_redact_for_client(self, checked: bool) -> None:
        if checked == self.settings.redact_for_client:
            return
        self.settings.redact_for_client = checked
        self._persist_settings()

    def _open_job_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(self._t("job_dialog_title"))
        dialog.setStyleSheet(style.stylesheet())
        dialog.setMinimumWidth(420)
        form = QFormLayout(dialog)
        technician_edit = QLineEdit(self.settings.technician_name)
        technician_edit.setObjectName("searchBox")
        technician_edit.setMaxLength(MAX_TECHNICIAN_NAME_LENGTH)
        client_edit = QLineEdit(self._job_client)
        client_edit.setObjectName("searchBox")
        client_edit.setMaxLength(120)
        note_edit = QPlainTextEdit(self._job_note)
        note_edit.setObjectName("actionDetailCommand")
        fit_lines(note_edit, 4)
        note_edit.setTabChangesFocus(True)
        form.addRow(self._t("job_technician_label"), technician_edit)
        form.addRow(self._t("job_client_label"), client_edit)
        form.addRow(self._t("job_note_label"), note_edit)
        # Research G20: a setting, not part of the job - remembered like the
        # technician's name, since it is the same choice on every visit.
        redact_checkbox = QCheckBox(self._t("job_redact_label"))
        redact_checkbox.setObjectName("jobRedact")
        redact_checkbox.setChecked(self.settings.redact_for_client)
        redact_checkbox.setToolTip(self._t("job_redact_tooltip"))
        redact_checkbox.setAccessibleDescription(self._t("job_redact_tooltip"))
        form.addRow("", redact_checkbox)
        # Research G20: the manual work timer acts at once (it is a clock,
        # not a field), the forms and the branding have dialogs of their own.
        self._work_timer_widget = job_forms.WorkTimerWidget(
            self.settings.language, self._run_audit_entries, self._log_work_timer, parent=dialog,
        )
        form.addRow(self._t("work_timer_label"), self._work_timer_widget)
        extras = QHBoxLayout()
        # Opened over the Job details window, not beside it.
        forms_button = self._make_selection_button(self._t("job_forms_button"), lambda: self._open_forms_dialog(dialog))
        forms_button.setToolTip(self._t("job_forms_tooltip"))
        extras.addWidget(forms_button)
        extras.addWidget(self._make_selection_button(self._t("job_branding_button"), lambda: self._open_branding_dialog(dialog)))
        extras.addStretch(1)
        form.addRow(extras)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        # Qt ships no Slovak translations for standard buttons - label it ourselves.
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self._t("dialog_cancel"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        (client_edit if self.settings.technician_name else technician_edit).setFocus()
        self._job_dialog = dialog
        dialog.accepted.connect(
            lambda: (
                self._set_job(technician_edit.text(), client_edit.text(), note_edit.toPlainText()),
                self._set_redact_for_client(redact_checkbox.isChecked()),
            )
        )
        dialog.open()

    def _open_forms_dialog(self, parent: QWidget | None = None) -> None:
        entries = self._run_audit_entries()
        saved_intake = intake.latest_intake(entries)
        saved_outtake = intake.latest_outtake(entries)
        dialog = job_forms.FormsDialog(
            self.settings.language,
            saved_intake[0] if saved_intake else None,
            saved_outtake[0] if saved_outtake else None,
            parent=parent or self,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._forms_dialog = dialog
        dialog.accepted.connect(lambda: self._save_forms(dialog.intake_form(), dialog.outtake_form()))
        dialog.open()

    def _save_forms(self, intake_form: intake.IntakeForm, outtake_form: intake.OuttakeForm) -> None:
        # Logged only when changed: every save is kept in the audit log, and
        # OK on an untouched dialog must not add a copy. A cleared form is
        # logged too, so the report stops showing the old one.
        entries = self._run_audit_entries()
        changed = False
        for kind, form, saved in (
            (intake.INTAKE_EVENT, intake_form, intake.latest_intake(entries)),
            (intake.OUTTAKE_EVENT, outtake_form, intake.latest_outtake(entries)),
        ):
            previous = saved[0] if saved else None
            if form.is_empty() and previous is None:
                continue
            if previous is not None and form.to_dict() == previous.to_dict():
                continue
            self._log_system_event(kind, 0, intake.form_to_output(form))
            changed = True
        if changed:
            self._refresh_hw_results()
            self._refresh_report()

    def _open_hw_test(self, check: str) -> None:
        dialog = hw_tests.HwTestDialog(check, self.settings.language, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._hw_dialog = dialog
        dialog.finished.connect(lambda _code: self._save_hw_result(check, dialog.outcome))
        dialog.open()

    def _save_hw_result(self, check: str, outcome: str) -> None:
        """A Pass / Fail from the hardware page, saved as the hand-over
        form's check - the form and the report then show it."""
        if not outcome:
            return
        entries = self._run_audit_entries()
        saved_intake = intake.latest_intake(entries)
        saved_outtake = intake.latest_outtake(entries)
        outtake_form = saved_outtake[0] if saved_outtake else intake.OuttakeForm()
        self._save_forms(
            saved_intake[0] if saved_intake else intake.IntakeForm(),
            replace(outtake_form, checks={**outtake_form.checks, check: outcome}),
        )

    def _refresh_hw_results(self) -> None:
        saved = intake.latest_outtake(self._run_audit_entries())
        checks = saved[0].checks if saved else {}
        for check, (button, result) in self._hw_test_rows.items():
            outcome = checks.get(check, "")
            text = self._t(f"outtake_result_{outcome}") if outcome else ""
            result.setText(text)
            result.setProperty("state", {intake.CHECK_PASS: "ok", intake.CHECK_FAIL: "fail"}.get(outcome, ""))
            result.style().unpolish(result)
            result.style().polish(result)
            name = f"{self._t('hw_test_button')} - {self._t(f'outtake_check_{check}')}"
            button.setAccessibleName(f"{name}, {text}" if text else name)

    def _open_branding_dialog(self, parent: QWidget | None = None) -> None:
        values = {
            "company": self.settings.branding_company,
            "company_id": self.settings.branding_company_id,
            "contact": self.settings.branding_contact,
            "logo": self.settings.branding_logo,
        }
        dialog = job_forms.BrandingDialog(self.settings.language, values, parent=parent or self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._branding_dialog = dialog
        dialog.accepted.connect(lambda: self._set_branding(dialog.values()))
        dialog.open()

    def _set_branding(self, values: dict) -> None:
        self.settings.branding_company = values.get("company", "")
        self.settings.branding_company_id = values.get("company_id", "")
        self.settings.branding_contact = values.get("contact", "")
        self.settings.branding_logo = values.get("logo", "")
        self._persist_settings()

    def _rebuild_custom_preset_buttons(self) -> None:
        layout = self._preset_layout
        while layout.count() > self._builtin_preset_items:
            widget = layout.takeAt(self._builtin_preset_items).widget()
            if widget is not None and widget is not self.save_preset_button:
                widget.deleteLater()
        for key in [k for k in self._preset_buttons if k.startswith(CUSTOM_PRESET_PREFIX)]:
            self._preset_button_group.removeButton(self._preset_buttons.pop(key))
        overflow = []
        for index, (name, action_ids) in enumerate(self.settings.custom_presets.items()):
            key = CUSTOM_PRESET_PREFIX + name
            # The preset and, joined to it, the button for its menu (Delete):
            # a right-click alone was found by nobody and has no keyboard way.
            holder = QWidget()
            pair = QHBoxLayout(holder)
            pair.setContentsMargins(0, 0, 0, 0)
            pair.setSpacing(0)
            button = self._make_preset_button(self._preset_button_text(key), key)
            button.setProperty("custom", True)
            button.setToolTip(self._tn("preset_custom_tooltip", len(action_ids), "action"))
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, b=button, n=name: self._show_custom_preset_menu(b, n, pos)
            )
            pair.addWidget(button)
            menu_button = self._make_icon_button(
                "ChevronDown", "▾", self._t("shell_preset_menu").format(name=name))
            menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(menu_button)
            menu.addAction(self._t("preset_delete").format(name=name)).triggered.connect(
                lambda _checked=False, n=name: self._delete_custom_preset(n))
            menu_button.setMenu(menu)
            pair.addWidget(menu_button)
            layout.addWidget(holder)
            if index >= VISIBLE_CUSTOM_PRESETS:
                holder.setVisible(False)
                overflow.append(holder)
        # The buttons stay buttons (checked state, their menu); only the rows
        # they would take from the page are folded away.
        self._more_presets_button = None
        if overflow:
            more = self._make_selection_button(
                self._t("presets_more").format(count=len(overflow)), lambda: None
            )
            more.setCheckable(True)

            def show_overflow(shown: bool) -> None:
                for holder in overflow:
                    holder.setVisible(shown)
                more.setText(self._t("presets_less") if shown else self._t("presets_more").format(count=len(overflow)))
            more.toggled.connect(show_overflow)
            layout.addWidget(more)
            self._more_presets_button = more
        layout.addWidget(self.save_preset_button)

    def _persist_settings(self) -> None:
        # Saved right away (not only at exit) so a crash or a yanked USB
        # stick doesn't lose a preset the technician just created.
        try:
            save_settings(self.state_dir, self.settings)
        except OSError:
            self._report_write_failure()

    def _on_save_preset_clicked(self) -> None:
        selected = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
        if not selected:
            return
        name, ok = QInputDialog.getText(self, self._t("preset_save_title"), self._t("preset_save_prompt"))
        self._save_custom_preset(name if ok else "", selected)

    def _save_custom_preset(self, name: str, action_ids: list[str]) -> bool:
        name = name.strip()[:MAX_PRESET_NAME_LENGTH]
        if not name or not action_ids:
            return False
        presets = self.settings.custom_presets
        if name in presets:
            answer = QMessageBox.question(
                self, self._t("preset_save_title"), self._t("preset_overwrite_confirm").format(name=name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
        elif len(presets) >= MAX_CUSTOM_PRESETS:
            QMessageBox.warning(
                self, self._t("preset_save_title"), self._t("preset_limit_reached").format(max=MAX_CUSTOM_PRESETS)
            )
            return False
        presets[name] = list(action_ids)
        self._persist_settings()
        self._rebuild_custom_preset_buttons()
        button = self._preset_buttons.get(CUSTOM_PRESET_PREFIX + name)
        if button is not None:
            if list(presets).index(name) >= VISIBLE_CUSTOM_PRESETS:
                self._more_presets_button.setChecked(True)
            button.setChecked(True)
        self.statusBar().showMessage(self._tn("preset_saved", len(action_ids), "action", name=name), 5000)
        return True

    def _show_custom_preset_menu(self, button: QPushButton, name: str, pos) -> None:
        menu = QMenu(self)
        delete_action = menu.addAction(self._t("preset_delete").format(name=name))
        chosen = menu.exec(button.mapToGlobal(pos))
        menu.deleteLater()  # G21: one leaked menu per right-click
        if chosen is delete_action:
            self._delete_custom_preset(name)

    def _delete_custom_preset(self, name: str) -> None:
        if self.settings.custom_presets.pop(name, None) is None:
            return
        self._persist_settings()
        self._rebuild_custom_preset_buttons()

    def _on_dry_run_toggled(self, checked: bool) -> None:
        self.settings.dry_run = checked
        self._sync_mode_switch()
        self._apply_run_button_dry_run_tint()

    def _sync_mode_switch(self) -> None:
        dry_run = bool(self.settings.dry_run)
        # Set on every click too: a click on the active half unchecks it.
        self.mode_preview_button.setChecked(dry_run)
        self.mode_live_button.setChecked(not dry_run)
        self.mode_switch.setAccessibleName(
            self._t("mode_switch_a11y").format(mode=self._t("mode_preview" if dry_run else "mode_live"))
        )
        self.live_mode_banner.setVisible(not dry_run)
        if self._console_window is not None:
            self._console_window.setWindowTitle(self._console_window_title())

    def _apply_run_button_dry_run_tint(self) -> None:
        """The Run button's look and label: amber while it would change the
        PC (QSS runButton[dryrun="false"], like riskBadge[risk=...]), the
        mode and the selected count in the label, and disabled
        (neutral grey, via QSS) while nothing is selected or a batch runs."""
        dry_run = bool(self.settings.dry_run)
        count = sum(1 for cb in self._action_checkboxes.values() if cb.isChecked())
        if count:
            self.run_button.setText(self._t("run_selected_count_dry" if dry_run else "run_selected_count").format(count=count))
        else:
            self.run_button.setText(self._t("run_selected_preview" if dry_run else "run_selected"))
        self.run_button.setProperty("dryrun", "true" if dry_run else "false")
        tip = self._t("run_dry_run_tooltip") if dry_run else self._t("run_selected")
        blocked = self._batch_start_blocked()
        if count and blocked:
            # Disabled with the reason, not a button that silently does nothing.
            tip = self._t("shell_run_blocked")
        self.run_button.setToolTip(f"{tip} (F5)")
        # What it would start, for a screen reader: the selection, or why not now.
        self.run_button.setAccessibleDescription(tip if count and blocked else self.selection_summary_button.text())
        self.run_button.setEnabled(bool(count) and not blocked)
        # Live mode is said next to the button that acts on it too.
        self.live_tag.setVisible(not dry_run)
        self.run_bar.setProperty("live", "false" if dry_run else "true")
        for widget in (self.run_button, self.run_bar):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _language_toggle_busy(self) -> bool:
        # A panel's restore point, winget scan/update or uninstall (G01)
        # finishes into that panel's widgets - a rebuild now would delete
        # them under it (and, when the runner was parented to the panel,
        # destroy its live QThread: qFatal).
        return any(_thread_running(r) for r in (
            self._pending_panel_restore_point_runner, self._winget_scan_runner,
            self._winget_update_runner, self._uninstall_runner,
        ))

    def _rebuild_refused(self) -> bool:
        if self._batch_active:
            # G17: the ⚙ menu entry, like the disabled language button and
            # Ctrl+L - a rebuild mid-batch loses the finished rows' status.
            return True
        if self._language_toggle_busy():
            self.statusBar().showMessage(self._t("language_busy"))
            return True
        return False

    def _on_toggle_language(self) -> None:
        if self._rebuild_refused():
            return
        self.settings.language = "en" if self.settings.language == "sk" else "sk"
        self._rebuild_keeping_state()

    def _set_home_mode(self, on: bool) -> None:
        """U1: Home mode lists SAFE actions only. The rebuild keeps what is
        still listed ticked; a ticked non-SAFE action has no box in Home mode
        and drops out of the selection, so nothing hidden can run."""
        if on == self.settings.home_mode or self._rebuild_refused():
            return
        self.settings.home_mode = on
        self._persist_settings()
        self._rebuild_keeping_state()
        self.statusBar().showMessage(self._t("home_mode_on" if on else "home_mode_off"), 8000)

    def _rebuild_keeping_state(self) -> None:
        # ponytail: keyboard-only/screen-reader users lose their place if a
        # full UI rebuild silently resets category and focus - remember and
        # restore both so a language switch doesn't strand them at the top.
        # By what the row shows, not its index: a Home/Tech switch changes
        # which rows exist.
        saved_category = self._current_category()
        saved_before_search = self._page_before_search
        saved_risk = self.risk_filter.currentData()
        saved_selected_only = self._selected_only
        saved_focused_action_id = next(
            (aid for aid, cb in self._action_checkboxes.items() if cb.hasFocus()), None
        )
        # The rebuild makes every widget fresh: carry the technician's work over.
        saved_checked = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
        saved_note = self._selection_note
        saved_lit = self._lit_preset_selection
        saved_console = self.console.toPlainText()
        saved_search = self.search_box.text()
        saved_symptom = self.symptom_box.text()
        help_card_open = not self.first_run_banner.isHidden()
        saved_pc_open = self.sysinfo_toggle_button.isChecked()
        if self._console_window is not None:
            self._console_window.close()  # hands the console back before the old UI goes
        old_central = self.centralWidget()
        self._action_checkboxes = {}
        # A Home/Tech switch changes which rows exist: no entry may outlive
        # its widget.
        for rows in (
            self._action_rows, self._action_status_labels, self._action_check_chips,
            self._action_detail_toggles, self._action_detail_panels, self._preview_buttons, self._module_groups,
        ):
            rows.clear()
        self._build_ui()
        self._set_sysinfo_open(saved_pc_open)
        self._bulk_selecting = True
        for action_id in saved_checked:
            checkbox = self._action_checkboxes.get(action_id)
            if checkbox is not None:
                checkbox.setChecked(True)
        self._bulk_selecting = False
        self._selection_note = saved_note
        self._lit_preset_selection = saved_lit
        if saved_console:
            self._refill_console(saved_console)
        self.symptom_box.setText(saved_symptom)
        self.first_run_banner.setVisible(help_card_open)
        self._refresh_dashboard()
        if old_central is not None:
            old_central.deleteLater()
        # The page first, then what narrows it: going to a page resets the
        # risk filter, and a search moves to "All actions" by itself.
        if saved_search:
            self._goto(saved_before_search or saved_category)
            self.search_box.setText(saved_search)
        else:
            self._goto(saved_category)
        self.risk_filter.setCurrentIndex(max(self.risk_filter.findData(saved_risk), 0))
        if saved_selected_only:
            self._show_selected_only(True)
        self._update_status_bar()
        if saved_focused_action_id is not None:
            checkbox = self._action_checkboxes.get(saved_focused_action_id)
            if checkbox is not None:
                checkbox.setFocus()

"""Report refresh, batch results, the undo view, the client package and the
deletion of old client data."""

import dataclasses
import os
import socket

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSystemTrayIcon,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from pathlib import Path

from . import confirm_dialog
from .. import handoff, i18n, intake, preflight, report, retention, snapshot, undo
from ..models import RiskLevel
from .batch_review import build_review, live_run_lines
from .confirm_dialog import LARGE, MEDIUM, WARNING, DialogShell
from .mw_common import _elapsed_text, _thread_running, copy_text, fit_lines
from .mw_common import plain_tooltip


class PackageDialog(DialogShell):
    """Where the client package of a run is saved and whether Windows'
    diagnostic reports go into it. That tick is off every time and never
    remembered: the reports hold personal data, so each package is a fresh
    choice (DECISIONS C24)."""

    def __init__(self, default_path: Path, *, language: str, redact: bool, parent=None):
        super().__init__(i18n.translate("handoff_button", language), language=language, width=MEDIUM, parent=parent)
        self.add_text(self._t("package_intro"))
        path_label = QLabel(self._t("package_save_to"))
        self.body.addWidget(path_label)
        row = QHBoxLayout()
        self.path_edit = QLineEdit(str(default_path))
        self.path_edit.setAccessibleName(path_label.text())
        row.addWidget(self.path_edit, 1)
        browse = QPushButton(self._t("package_browse"))
        browse.setObjectName("selectionBtn")
        browse.setAutoDefault(False)
        browse.clicked.connect(lambda _checked=False: self._browse())
        row.addWidget(browse)
        self.body.addLayout(row)
        self.diagnostics_checkbox = QCheckBox(self._t("handoff_include_diagnostics"))
        self.diagnostics_checkbox.setObjectName("handoffDiagnostics")
        self.diagnostics_checkbox.setAccessibleDescription(self._t("handoff_include_diagnostics_tip"))
        self.body.addWidget(self.diagnostics_checkbox)
        # Said in the dialog, not in a tooltip: it is a privacy choice.
        self.add_text(self._t("handoff_include_diagnostics_tip"), "selectionScope")
        # Whether this copy is masked, at the moment it is saved (P3).
        self.add_text(self._t("package_redacted" if redact else "package_not_redacted"))
        self.body.addStretch(1)
        self.add_buttons(self._t("package_save"))
        self.path_edit.textChanged.connect(lambda _text: self._check())
        self._agreed: Path | None = None  # the file picker asked about replacing this one
        self._check()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self.language)

    def _check(self) -> None:
        self.set_reason("" if Path(self.path_edit.text().strip()).name else self._t("package_reason_path"))

    def _browse(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(self, self.windowTitle(), self.path_edit.text(), "Zip (*.zip)")
        if dest:
            self.path_edit.setText(dest)
            self._agreed = Path(dest)

    def destination(self) -> Path:
        path = Path(self.path_edit.text().strip())
        return path if path.suffix.lower() == ".zip" else path.with_name(path.name + ".zip")

    def accept(self) -> None:
        if not self.confirm_button.isEnabled():
            return
        dest = self.destination()
        if dest != self._agreed and os.path.exists(dest) and not confirm_dialog.ask(
            self, self.windowTitle(), self._t("package_overwrite").format(name=dest.name),
            self._t("preset_overwrite_verb"), language=self.language,
        ):
            return
        super().accept()


class ReportsMixin:
    """Report refresh, batch summary and the technician hand-off package.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _run_audit_entries(self) -> list[dict]:
        return report.read_audit_entries(self.state_dir, self.run_id)

    def _log_work_timer(self, decision: str) -> None:
        self._log_system_event(
            intake.WORK_TIMER_EVENT, 0,
            "Manual work timer started." if decision == intake.TIMER_START else "Manual work timer stopped.",
            decision=decision,
        )
        self._refresh_report()

    def _refresh_report(self) -> None:
        """Rewrites the run's report after the forms or the timer changed
        (G20). The hand-over is usually filled in after the last batch, when
        the PC is tested and handed over - without this the report (and the
        handoff zip that packs it) would stay as of the last batch end."""
        if self._closed or self._batch_active or self._restarting:
            # A running batch writes its own report at the end, from the
            # same audit log; a restarting PC keeps the report written
            # before it (see _run_next).
            return
        if self._report_runner is not None:
            self._report_refresh_pending = True
            return
        if not self._report_written:
            # No report yet - the first batch end writes one with the forms.
            return
        # The snapshots of the last batch, not a new one: the report
        # describes the repair, and only the forms and the timer changed.
        runner = report.ReportRunner(
            self.state_dir, self.run_id, self.modules, self.settings.language,
            self._snapshot_before, self._snapshot_after,
            job=self._job_info(), storage_fallback=self._storage_fallback,
            redact=self.settings.redact_for_client, branding=self.settings.branding_info(), parent=self,
        )
        runner.result_ready.connect(self._on_report_refreshed)
        self._report_runner = runner
        runner.start()

    def _on_report_refreshed(self, html_path: Path | None, write_failed: bool) -> None:
        self._report_runner = None
        if self._closed:
            return
        if write_failed:
            self._report_write_failure()
        elif html_path is not None:
            self._append_console(self._t("report_refreshed"))
        self._run_pending_report_refresh()

    def _run_pending_report_refresh(self) -> None:
        if self._report_refresh_pending:
            self._report_refresh_pending = False
            self._refresh_report()

    def _notify_batch_finished(self) -> None:
        # Long batches (DISM, SFC, chkdsk) run for many minutes - a technician
        # usually switches to something else meanwhile. Flash the taskbar
        # entry and, where a system tray exists, show a notification with the
        # outcome. Nothing happens when the window is already in front.
        if self.isActiveWindow():
            return
        ok_count = sum(1 for _, code in self._batch_results if code == 0)
        failed = len(self._batch_results) - ok_count
        QApplication.alert(self, 0)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._tray_icon is None:
            self._tray_icon = QSystemTrayIcon(self.windowIcon(), self)
            self._tray_icon.activated.connect(lambda _reason: (self.showNormal(), self.activateWindow()))
        self._tray_icon.show()
        self._tray_icon.showMessage(
            self._t("batch_done_title"),
            self._t("batch_done_message").format(ok=ok_count, failed=failed),
            QSystemTrayIcon.MessageIcon.Warning if failed else QSystemTrayIcon.MessageIcon.Information,
            8000,
        )

    def _build_snapshot_metrics_widget(self) -> QWidget | None:
        rows = snapshot.compare_snapshots(self._snapshot_before, self._snapshot_after)
        if not rows:
            return None
        box = QWidget()
        box.setObjectName("summaryMetrics")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(0, 4, 0, 4)
        box_layout.setSpacing(4)
        heading = QLabel(self._t("snapshot_heading"))
        heading.setObjectName("summaryHeader")
        box_layout.addWidget(heading)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        for index, row in enumerate(rows):
            name = QLabel(self._t(row["label_key"]))
            name.setObjectName("summaryMetricName")
            values = QLabel(f"{row['before']} \u2192 {row['after']}")
            values.setObjectName("selectionScope")
            delta = QLabel(f"({row['delta']})" if row["delta"] else "")
            delta.setObjectName("summaryMetricDelta")
            delta.setProperty("trend", row["trend"] or "same")
            grid.addWidget(name, index, 0)
            grid.addWidget(values, index, 1)
            grid.addWidget(delta, index, 2)
        grid.setColumnStretch(3, 1)
        box_layout.addLayout(grid)
        if any(row["lower_bound"] for row in rows):
            note = QLabel(self._t("snapshot_lower_bound_note"))
            note.setObjectName("selectionScope")
            box_layout.addWidget(note)
        return box

    def _live_run_lines(self) -> list[str]:
        """The gate a preview skips (design review F7), as of now."""
        items = [self._find_action(action_id) for action_id, _ in self._batch_results]
        profile = preflight.profile_for(items)
        # The disk health probe can take a minute behind a busy dialog - left
        # to the live run, and said so.
        probes = dataclasses.replace(self._preflight_probes(), disk_health=lambda: None)
        lines = live_run_lines(build_review(items, preflight.run_preflight(profile, probes), self.settings.language))
        if profile.stresses_disk:
            lines.append(self._t("live_run_asks_disk"))
        return lines

    def _show_batch_summary(self, html_path: Path) -> None:
        t = self._t
        dialog = DialogShell(t("batch_results_title"), language=self.settings.language, width=LARGE, parent=self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = dialog.body

        def section(text: str) -> QLabel:
            label = QLabel(text)
            label.setObjectName("sectionHeading")
            layout.addWidget(label)
            return label

        ok_count = sum(1 for _, code in self._batch_results if code == 0)
        fail_count = len(self._batch_results) - ok_count
        # One sentence instead of two counts: a preview's "OK" changed nothing.
        if self._batch_dry_run:
            sentence = t("results_preview_sentence").format(count=len(self._batch_results))
        else:
            sentence = t("results_applied_sentence").format(ok=ok_count, failed=fail_count)
        header = QLabel(sentence)
        header.setObjectName("summaryHeader")
        header.setWordWrap(True)
        layout.addWidget(header)
        if self._batch_dry_run:
            note = QLabel(t("dry_run_batch_note"))
            note.setObjectName("summaryDryRunNote")
            layout.addWidget(note)

        # Plain text of what the dialog shows, for "Copy summary" (item 15) -
        # pasted into a ticket or a chat with the client.
        copy_lines = [f"{t('status_ok')}: {ok_count}    {t('status_failed')}: {fail_count}"]
        if self._batch_dry_run:
            copy_lines.append(t("dry_run_batch_note"))
        live_lines = self._live_run_lines() if self._batch_dry_run else []
        if live_lines:
            live_lines.insert(0, t("live_run_asks_title"))
        copy_lines += live_lines

        def add_rows(target: QVBoxLayout, ok: bool) -> None:
            for action_id, exit_code in self._batch_results:
                if (exit_code == 0) != ok:
                    continue
                _, action = self._find_action(action_id)
                status = t("status_ok") if ok else t("status_failed")
                row_text = f"[{status}] {action.label(self.settings.language)}"
                if action_id in self._action_durations:
                    row_text += f" ({_elapsed_text(self._action_durations[action_id])})"
                copy_lines.append(row_text)
                row_label = QLabel(row_text)
                row_label.setObjectName("summaryRow")
                row_label.setProperty("ok", "true" if ok else "false")
                row_label.setWordWrap(True)
                target.addWidget(row_label)
                if not ok:
                    hint = t(self._failure_hints.get(action_id, "failure_hint_generic"))
                    copy_lines.append("    " + hint)
                    hint_label = QLabel(hint)
                    hint_label.setObjectName("summaryHint")
                    hint_label.setWordWrap(True)
                    target.addWidget(hint_label)

        # Failed first: that is what the technician has to act on.
        failed_ids = [aid for aid, code in self._batch_results if code != 0]
        if failed_ids:
            section(t("results_section_failed").format(count=fail_count))
            add_rows(layout, False)
            rerun_row = QHBoxLayout()
            rerun_row.addStretch(1)
            rerun_row.addWidget(self._make_selection_button(
                t("rerun_failed"), lambda: self._select_failed_again(failed_ids, dialog)
            ))
            layout.addLayout(rerun_row)
        if ok_count:
            done_row = QHBoxLayout()
            done_heading = QLabel(t("results_section_done").format(count=ok_count))
            done_heading.setObjectName("sectionHeading")
            done_row.addWidget(done_heading, 1)
            done_toggle = QPushButton(t("results_show_done"))
            done_toggle.setObjectName("selectionBtn")
            done_toggle.setCheckable(True)
            done_toggle.setAccessibleName(f"{t('results_show_done')}: {done_heading.text()}")
            done_row.addWidget(done_toggle)
            layout.addLayout(done_row)
            done_box = QWidget()
            done_layout = QVBoxLayout(done_box)
            done_layout.setContentsMargins(0, 0, 0, 0)
            done_layout.setSpacing(4)
            add_rows(done_layout, True)
            layout.addWidget(done_box)
            # Folded while something failed: the failures must not scroll away.
            done_toggle.setChecked(not failed_ids)
            done_box.setVisible(not failed_ids)
            done_toggle.toggled.connect(done_box.setVisible)

        # Before -> after metrics, same rows (snapshot.compare_snapshots) as
        # the report's "Before / after" table; only metrics known both times.
        if not self._batch_dry_run:
            metrics = self._build_snapshot_metrics_widget()
            if metrics is not None:
                layout.addWidget(metrics)
        if live_lines:
            live_label = QLabel("\n".join(live_lines))
            live_label.setObjectName("summaryLiveRunAsks")
            live_label.setTextFormat(Qt.TextFormat.PlainText)
            live_label.setWordWrap(True)
            layout.addWidget(live_label)

        # Fixes of the problems still open - not the ones this batch just ran.
        succeeded = {aid for aid, code in self._batch_results if code == 0}
        recommended_ids = [aid for aid in self._recommended_ids() if aid not in succeeded]
        if recommended_ids:
            section(t("recommended_fixes_title"))
            rec_checkboxes: dict[str, QCheckBox] = {}
            for action_id in recommended_ids:
                _, rec_action = self._find_action(action_id)
                cb = QCheckBox(rec_action.label(self.settings.language))
                cb.setChecked(True)
                rec_checkboxes[action_id] = cb
                layout.addWidget(cb)
            rec_button_row = QHBoxLayout()
            rec_button_row.addStretch(1)
            # A plain button: the dialog has one primary, "Open report".
            rec_button_row.addWidget(self._make_selection_button(
                t("recommended_fixes_apply_button"),
                lambda: self._add_recommended_selection(
                    [aid for aid, cb in rec_checkboxes.items() if cb.isChecked()], dialog
                ),
            ))
            layout.addLayout(rec_button_row)

        if self.settings.redact_for_client:
            dialog.add_text(t("report_technician_copy_note").format(run_id=self.run_id))
        layout.addStretch(1)

        # Footer (rule R2): one primary, Close, two secondary, the rest in "More".
        dialog.add_buttons(t("open_report"), t("purge_close"))
        open_button = dialog.confirm_button
        # "Open report" opens the report and leaves the results where they are.
        dialog.buttons.accepted.disconnect()
        open_button.clicked.connect(lambda _checked=False: QDesktopServices.openUrl(QUrl.fromLocalFile(str(html_path))))
        if self._undo_steps and self._undo_script_path is not None:
            dialog.add_secondary(t("open_undo_script")).clicked.connect(
                lambda _checked=False: self._show_undo_dialog(self.run_id)
            )
        dialog.add_secondary(t("handoff_button")).clicked.connect(
            lambda _checked=False: self._open_package_dialog(self.run_id, dialog)
        )
        more_button = dialog.add_secondary(t("tool_more"))
        more_menu = QMenu(more_button)
        more_menu.addAction(t("open_report_folder")).triggered.connect(
            lambda _checked=False: QDesktopServices.openUrl(QUrl.fromLocalFile(str(html_path.parent)))
        )
        copy_action = more_menu.addAction(t("summary_copy"))

        def copy_summary() -> None:
            QApplication.clipboard().setText("\n".join(copy_lines))
            copy_action.setText(t("summary_copied"))

        copy_action.triggered.connect(lambda _checked=False: copy_summary())
        more_button.setMenu(more_menu)

        open_button.setDefault(True)
        # Before show() as well: QDialog hands the default to the button
        # that holds the focus when it opens.
        open_button.setFocus()
        dialog.show()
        # A batch often finishes while the technician is elsewhere - bring the
        # (non-modal) results forward and put keyboard focus on its primary
        # button so Enter opens the report and a screen reader lands on it
        # (research-accessibility.md Finding 7).
        dialog.raise_()
        dialog.activateWindow()
        open_button.setFocus()
        self._summary_dialog = dialog

    def _show_undo_dialog(self, run_id: str) -> None:
        """Shows the undo.ps1 of one run and how to run it. Only shows it:
        the script lies on the stick, so PortableFix does not run it with its
        own administrator rights - the technician reads it first."""
        script = undo.read_run_script(self.state_dir, run_id)
        if script is None:
            self.statusBar().showMessage(self._t("undo_script_missing"), 15000)
            return
        text, sha256 = script
        path = undo.undo_script_path(self.state_dir, run_id)
        self._log_system_event("undo_script_opened", 0, f"Undo script of run {run_id} shown, not run.")
        if self._undo_dialog is not None:
            self._undo_dialog.close()
            self._undo_dialog.deleteLater()
        t = self._t
        dialog = DialogShell(
            t("undo_dialog_title").format(run_id=run_id), language=self.settings.language, width=LARGE, parent=self,
        )
        # An outline is offered only for a script known to be the one this
        # app wrote: a changed file could hide a command outside its steps.
        outline = undo.script_outline(text) if sha256 else None
        intro_text = t("undo_view_you_run_it")
        if outline is not None:
            steps, irreversible = outline
            intro_text = t("undo_view_summary").format(
                steps=len(steps), pc=socket.gethostname(), irreversible=len(irreversible),
            ) + "\n" + intro_text
        dialog.add_text(intro_text)
        if not sha256:
            # The state that matters most: said as a notice, not by a missing field.
            notice = dialog.add_text(t("undo_dialog_unverified"), "dialogNotice")
            notice.setProperty("kind", WARNING)

        tabs = QTabWidget()
        what = QListWidget()
        what.setAccessibleName(t("undo_view_tab_what"))
        what.setWordWrap(True)
        if outline is None:
            what.addItem(t("undo_view_no_outline"))
        else:
            what.addItem(t("undo_view_reverted").format(count=len(steps)))
            # Item text is plain text; one line per step, as the script runs them.
            what.addItems([f"  {number}. {' '.join(step.split())[:200]}" for number, step in enumerate(steps, 1)])
            if irreversible:
                what.addItem(t("undo_view_not_reverted").format(count=len(irreversible)))
                what.addItems([f"  {line}" for line in irreversible])
        tabs.addTab(what, t("undo_view_tab_what"))
        script_view = QPlainTextEdit(text)
        script_view.setReadOnly(True)
        script_view.setTabChangesFocus(True)
        script_view.setAccessibleName(dialog.windowTitle())
        script_view.setAccessibleDescription(intro_text if sha256 else f"{intro_text} {t('undo_dialog_unverified')}")
        fit_lines(script_view, 14)
        tabs.addTab(script_view, t("undo_view_tab_script"))
        if outline is None:
            tabs.setCurrentWidget(script_view)
        dialog.body.addWidget(tabs, 1)

        if sha256:
            how = QLabel(t("undo_view_how"))
            how.setObjectName("sectionHeading")
            dialog.body.addWidget(how)
            dialog.add_text("1. " + t("undo_view_step_open"))
            command_label = dialog.add_text("2. " + t("undo_dialog_command"))
            command_row = QHBoxLayout()
            command = QLineEdit(undo.run_command(path.absolute(), sha256))
            command.setCursorPosition(0)
            command.setReadOnly(True)
            command.setAccessibleName(command_label.text())
            command_row.addWidget(command, 1)
            copy_button = self._make_selection_button(
                t("undo_dialog_copy"), lambda: copy_text(copy_button, command.text()))
            command_row.addWidget(copy_button)
            dialog.body.addLayout(command_row)
            dialog.add_text("3. " + t("undo_view_step_read"))
        dialog.add_secondary(t("open_report_folder")).clicked.connect(
            lambda _checked=False: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        )
        close_button = dialog.buttons.addButton(t("purge_close"), QDialogButtonBox.ButtonRole.RejectRole)
        close_button.setDefault(True)
        self._undo_dialog = dialog
        dialog.show()

    def _select_failed_again(self, action_ids: list[str], dialog: QDialog) -> None:
        """Replaces the selection with the failed actions of the batch that
        just ran (DECISIONS D1) - and asks first when the technician has
        ticked something else since, so hand-made work is not lost silently."""
        ticked = [aid for aid, checkbox in self._action_checkboxes.items() if checkbox.isChecked()]
        batch_ids = {aid for aid, _code in self._batch_results}
        if ticked and not set(ticked) <= batch_ids and not confirm_dialog.ask(
            dialog, self._t("rerun_failed"), self._t("rerun_failed_replace").format(count=len(ticked)),
            self._t("rerun_failed_replace_confirm"), language=self.settings.language,
        ):
            return
        # Ticked directly, not through "select all": that sweep skips
        # actions that opt out of it, and a failed one must stay re-runnable.
        self._apply_selection(list(self._action_checkboxes), "none")
        for action_id in action_ids:
            checkbox = self._action_checkboxes.get(action_id)
            if checkbox is not None:
                checkbox.setChecked(True)
        self.statusBar().showMessage(self._t("rerun_failed_done").format(count=len(action_ids)), 15000)
        dialog.close()

    def _apply_recommended_selection(self, action_ids: list[str], dialog: QDialog | None) -> None:
        if not action_ids:
            if dialog is not None:
                dialog.close()
            return
        self._apply_selection(list(self._action_checkboxes), "none")
        self._apply_selection(action_ids, "all")
        self._reveal_actions(action_ids)
        if dialog is not None:
            dialog.close()

    def _add_recommended_selection(self, action_ids: list[str], dialog: QDialog) -> None:
        """The results dialog's button: added to what is ticked, never
        instead of it (DECISIONS D1) - and it says so."""
        if action_ids:
            self._apply_selection(action_ids, "all")
            self._reveal_actions(action_ids)
            self.statusBar().showMessage(self._t("recommended_fixes_added").format(count=len(action_ids)), 15000)
        dialog.close()

    def _open_package_dialog(self, run_id: str, parent: QWidget | None = None) -> Path | None:
        """The client package of one run: where to save it and whether
        Windows diagnostics go in. With diagnostics the zip is built by a
        worker thread and this returns None at once (see _on_handoff_result)."""
        hostname = socket.gethostname()
        default_path = self.state_dir / "Reports" / handoff.default_package_name(
            hostname, run_id, redact=self.settings.redact_for_client,
        )
        dialog = PackageDialog(
            default_path, language=self.settings.language, redact=self.settings.redact_for_client, parent=parent or self,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            dest, include_diagnostics = dialog.destination(), dialog.diagnostics_checkbox.isChecked()
        finally:
            dialog.deleteLater()
        if include_diagnostics and _thread_running(self._handoff_runner):
            confirm_dialog.notify(parent or self, self._t("handoff_button"), self._t("handoff_diag_busy"), language=self.settings.language)
            return None
        return self._write_handoff_package(hostname, run_id, dest, parent, include_diagnostics)

    def _save_handoff_package(
        self, run_id: str, parent: QWidget | None = None, include_diagnostics: bool = False
    ) -> Path | None:
        """Ask where to save the client handoff zip of one run and write it
        (the history rows; the results dialog asks through the package dialog).

        With diagnostics the zip is built by a worker thread and this returns
        None at once - the result arrives in _on_handoff_result."""
        if include_diagnostics and _thread_running(self._handoff_runner):
            confirm_dialog.notify(parent or self, self._t("app_title"), self._t("handoff_diag_busy"), language=self.settings.language)
            return None
        hostname = socket.gethostname()
        default_path = self.state_dir / "Reports" / handoff.default_package_name(hostname, run_id, redact=self.settings.redact_for_client)
        dest, _ = QFileDialog.getSaveFileName(
            parent or self, self._t("handoff_button"), str(default_path), "Zip (*.zip)"
        )
        if not dest:
            return None
        return self._write_handoff_package(hostname, run_id, Path(dest), parent, include_diagnostics)

    def _write_handoff_package(
        self, hostname: str, run_id: str, dest: Path, parent: QWidget | None, include_diagnostics: bool,
    ) -> Path | None:
        if include_diagnostics:
            self._start_handoff_with_diagnostics(hostname, run_id, dest, parent)
            return None
        try:
            saved = handoff.build_handoff_zip(
                self.state_dir, hostname, run_id, dest, redact=self.settings.redact_for_client,
            )
        except ValueError:
            confirm_dialog.notify(parent or self, self._t("app_title"), self._t("handoff_no_files"), language=self.settings.language, warning=True)
            return None
        except OSError as exc:
            self._append_console(self._t("handoff_failed"))
            self._show_error(parent, self._t("handoff_button"), self._t("handoff_failed_dialog"), exc)
            return None
        self._show_handoff_saved(saved)
        return saved

    def _start_handoff_with_diagnostics(self, hostname: str, run_id: str, dest: Path, parent: QWidget | None) -> None:
        # The reports only read the system, so DRY-RUN does not stop them -
        # but the technician is told, and diagnostics/README.txt says so too.
        if self.settings.dry_run:
            self._append_console(self._t("handoff_diag_dry_run_note"))
        self._append_console(self._t("handoff_diag_started"))
        runner = handoff.HandoffRunner(
            self.state_dir, hostname, run_id, dest, dry_run=self.settings.dry_run,
            redact=self.settings.redact_for_client, parent=self,
        )
        runner.progress.connect(self._on_handoff_progress)
        runner.result_ready.connect(
            lambda saved, error, detail: self._on_handoff_result(saved, error, detail, parent)
        )
        self._handoff_runner = runner
        runner.start()

    def _on_handoff_progress(self, index: int, total: int, name: str) -> None:
        if self._closed:
            return
        text = self._t("handoff_diag_progress").format(index=index, total=total, name=name)
        self.statusBar().showMessage(text)
        self._append_console(text)

    def _on_handoff_result(self, saved, error: str, detail, parent: QWidget | None) -> None:
        self._handoff_runner = None
        # Stopped because the window is closing: nothing left to tell.
        if self._closed or error == "cancelled":
            return
        # The summary dialog may have been closed during the minutes the
        # reports took - never parent a message box to a deleted widget.
        if parent is not None:
            try:
                parent.isVisible()
            except RuntimeError:
                parent = None
        self.statusBar().clearMessage()
        if error == "no_files":
            confirm_dialog.notify(parent or self, self._t("app_title"), self._t("handoff_no_files"), language=self.settings.language, warning=True)
            return
        if error:
            self._append_console(self._t("handoff_failed"))
            self._show_error(parent, self._t("handoff_button"), self._t("handoff_failed_dialog"), detail)
            return
        self._append_console(self._t("handoff_saved").format(path=saved))
        self._show_handoff_saved(saved)

    def _show_handoff_saved(self, saved: Path) -> None:
        note = f" {self._t('handoff_saved_redacted_note')}" if self.settings.redact_for_client else ""
        self.statusBar().showMessage(self._t("handoff_saved").format(path=saved) + note, 15000)
        button = getattr(self, "_handoff_folder_button", None)
        if button is None:
            button = QPushButton(self._t("handoff_open_folder"))
            button.setObjectName("selectionBtn")
            button.clicked.connect(self._open_handoff_folder)
            self.statusBar().addPermanentWidget(button)
            self._handoff_folder_button = button
        button.setText(self._t("handoff_open_folder"))
        button.setProperty("folder", str(saved.parent))
        button.setVisible(True)

    def _open_handoff_folder(self) -> None:
        button = self._handoff_folder_button
        QDesktopServices.openUrl(QUrl.fromLocalFile(button.property("folder")))
        button.setVisible(False)

    def _purge_client_data(self) -> None:
        """Reports page / settings (review S8/P1): list the client data on
        the stick - older than N days and/or of this PC (retention.py) - as a
        checklist, and delete the ticked items after the review gate. The
        window's own run is never listed."""
        t = self._t
        title = t("purge_title")
        pc = socket.gethostname()
        stick_root = Path(Path(self.assets_dir).anchor or self.assets_dir)
        dialog = DialogShell(title, language=self.settings.language, width=LARGE, parent=self)
        dialog.add_text(t("purge_intro"))
        if retention.bitlocker_unprotected(self.state_dir):
            warning = dialog.add_text(t("purge_bitlocker_warning"), "dialogNotice")
            warning.setProperty("kind", WARNING)
        filters = QHBoxLayout()
        older_label = QLabel(t("purge_older_label"))
        filters.addWidget(older_label)
        days = QSpinBox()
        days.setAccessibleName(older_label.text())
        days.setRange(0, 3650)
        days.setValue(30)
        # G16: rescan once the number is typed, not on every keystroke.
        days.setKeyboardTracking(False)
        filters.addWidget(days)
        this_pc = QCheckBox(t("purge_this_pc").format(pc=pc))
        filters.addWidget(this_pc)
        filters.addStretch(1)
        dialog.body.addLayout(filters)
        listing = QTreeWidget()
        listing.setAccessibleName(title)
        listing.setRootIsDecorated(False)
        listing.setUniformRowHeights(True)
        listing.setHeaderLabels([t("purge_col_date"), t("purge_col_pc"), t("purge_col_what"), t("tool_col_size")])
        # The path takes the room that is left; its end (the name) stays readable.
        listing.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        listing.header().setStretchLastSection(False)
        listing.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        listing.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        dialog.body.addWidget(listing, 1)
        summary = QLabel()
        summary.setWordWrap(True)
        dialog.body.addWidget(summary)
        # What the deletion did stays here: the console is behind this dialog.
        result = QLabel()
        result.setObjectName("summaryHeader")
        result.setTextFormat(Qt.TextFormat.PlainText)
        result.setWordWrap(True)
        result.setVisible(False)
        dialog.body.addWidget(result)
        # Not red: this button only opens the gate, which is.
        dialog.add_buttons(t("purge_delete_button"), t("purge_close"))
        dialog.buttons.accepted.disconnect()
        delete_button = dialog.confirm_button
        found: list[retention.Artefact] = []

        def chosen() -> list[retention.Artefact]:
            return [
                found[index] for index in range(listing.topLevelItemCount())
                if listing.topLevelItem(index).checkState(0) == Qt.CheckState.Checked
            ]

        def size_of(items: list) -> str:
            return retention.format_size(sum(a.size for a in items))

        def refresh_summary() -> None:
            items = chosen()
            if not found:
                summary.setText(t("purge_nothing").format(days=days.value()))
            else:
                summary.setText(t("purge_ticked").format(ticked=len(items), count=len(found), size=size_of(items)))
            delete_button.setText(t("purge_delete_count").format(count=len(items)) if items else t("purge_delete_button"))
            dialog.set_reason("" if items else t("purge_reason_none"))

        def refresh() -> None:
            found[:] = retention.find_artefacts(
                self.state_dir, stick_root, older_than_days=days.value(),
                pc=pc if this_pc.isChecked() else None, keep_run_id=self.run_id,
            )
            listing.blockSignals(True)
            listing.clear()
            for artefact in found:
                item = QTreeWidgetItem([
                    artefact.when.astimezone().strftime("%Y-%m-%d %H:%M"), artefact.hostname or "?",
                    str(artefact.path), retention.format_size(artefact.size),
                ])
                item.setToolTip(2, plain_tooltip(str(artefact.path)))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Checked)
                listing.addTopLevelItem(item)
            listing.blockSignals(False)
            refresh_summary()

        def delete() -> None:
            items = chosen()
            if not items:
                return
            lines = [retention.describe(a) for a in items]
            listed = self._panel_confirm_list(lines)
            question = t("purge_confirm").format(count=len(items), size=size_of(items)) + "\n\n" + listed
            # The gate of an irreversible deletion (P1): the same rows, the
            # badge, and a tick before the red button works.
            if not confirm_dialog.ask(
                dialog, title, question, t("purge_confirm_button").format(count=len(items), size=size_of(items)),
                language=self.settings.language, risk=RiskLevel.DESTRUCTIVE.value, listed=listed, lines=lines,
                facts=confirm_dialog.facts(self.settings.language, "", "", ""),
                acknowledge=t("purge_ack"), danger=True,
            ):
                return
            deleted, failed = retention.purge(items)
            for path, error in failed:
                self._append_console(f"{path}: {error}")
            done = t("purge_done").format(deleted=len(deleted), failed=len(failed))
            self._append_console(done)
            result.setText("\n".join([done] + [f"{path}: {error}" for path, error in failed]))
            result.setVisible(True)
            # What could not be deleted is found again and stays listed.
            refresh()

        days.valueChanged.connect(lambda _value: refresh())
        this_pc.toggled.connect(lambda _checked: refresh())
        listing.itemChanged.connect(lambda _item, _column: refresh_summary())
        delete_button.clicked.connect(lambda _checked=False: delete())
        refresh()
        dialog.exec()
        dialog.deleteLater()  # G16: one dialog per opening piled up until exit

    def _report_write_failure(self) -> None:
        """An audit/report write failed (USB full or pulled): the client
        record is incomplete. The console line scrolls away, so a red banner
        with the count stays until a retry shows the stick writable again."""
        self._append_console(self._t("disk_write_failed"))
        self._write_failures += 1
        self._refresh_write_banner()

    def _refresh_write_banner(self) -> None:
        self.write_banner.setVisible(self._write_failures > 0)
        self.write_banner_label.setText(self._t("write_banner").format(count=self._write_failures))

    def _on_write_retry(self) -> None:
        probe = self.state_dir / f".write_check_{os.getpid()}"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            self.statusBar().showMessage(self._t("write_retry_failed"))
            return
        if (self._undo_steps or self._irreversible_actions or self._hive_backups) and not self._write_undo_script():
            self.statusBar().showMessage(self._t("write_retry_failed"))
            return
        self._write_failures = 0
        self._refresh_write_banner()
        self.statusBar().showMessage(self._t("write_retry_ok"))

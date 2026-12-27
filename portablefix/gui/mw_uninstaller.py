"""The uninstaller page."""

import threading
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from pathlib import Path

from . import style
from .. import backup_acl, panel_safety, paths, uninstall_plan, uninstaller
from ..models import RiskLevel
from . import confirm_dialog
from .mw_common import _ignore_deleted, set_plain_tooltip
from .tool_page import ToolPage


def _days_since(install_date: str | None) -> int | None:
    """Days since an Add/Remove Programs InstallDate (yyyymmdd; some
    installers write yyyy-mm-dd). None when it is missing or not a date."""
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return (datetime.now() - datetime.strptime((install_date or "").strip(), pattern)).days
        except ValueError:
            continue
    return None


def _date_text(install_date: str | None) -> str:
    """yyyy-mm-dd for the usual yyyymmdd; anything else as it was written."""
    text = (install_date or "").strip()
    return f"{text[:4]}-{text[4:6]}-{text[6:]}" if len(text) == 8 and text.isdigit() else text


def _plain_box(parent, icon, title: str, text: str, buttons=QMessageBox.Ok, default=QMessageBox.NoButton) -> int:
    """QMessageBox.warning/information, but always plain text: the dialogs
    here carry registry text (names, commands) that a client process could
    have written - it must never render as rich text (K2)."""
    box = QMessageBox(icon, title, text, buttons, parent)
    box.setTextFormat(Qt.PlainText)
    box.setDefaultButton(default)
    return box.exec()


class UninstallerPanelMixin:
    """The uninstaller card.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _make_avatar(self, name: str) -> QLabel:
        color, text_color = style.avatar_colors(name)
        words = name.split()
        initials = "".join(w[0] for w in words[:2]).upper() if words else "?"
        avatar = QLabel(initials)
        avatar.setFixedSize(28, 28)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # High Contrast applies no stylesheet (style.stylesheet): an inline
        # colour here would be the one thing that ignores the user's palette.
        if not style.is_high_contrast():
            avatar.setStyleSheet(
                f"background:{color}; color:{text_color}; border-radius:14px; font-weight:bold; font-size:9pt;"
            )
        return avatar

    def _msi_log_dir(self) -> Path:
        # msiexec's verbose log (/l*v) per product, next to the audit log -
        # the first thing to read when an MSI uninstall fails.
        return self.state_dir / "Logs" / f"{self.run_id}_msi"

    def _uninstall_queue_line(self, program: "uninstaller.InstalledProgram", plan: "uninstall_plan.UninstallPlan") -> str:
        if plan.kind in (uninstall_plan.KIND_NONE, uninstall_plan.KIND_UNSAFE):
            return f"{program.name}  [{self._uninstall_no_run_text(plan, program)}]"
        if plan.kind == uninstall_plan.KIND_INTERACTIVE:
            return f"{program.name}  [{self._t('uninstaller_confirm_interactive_marker')}]"
        kind = self._t(f"uninstaller_kind_{plan.kind}")
        return f"{program.name}  [{self._t('uninstaller_confirm_silent_marker')}, {kind}]"

    def _uninstall_no_run_text(self, plan: "uninstall_plan.UninstallPlan", program=None) -> str:
        # Why a plan runs nothing: no command at all, or refused as unsafe.
        if plan.kind == uninstall_plan.KIND_UNSAFE and program is not None and uninstaller.is_user_hive_entry(program):
            return self._t("uninstaller_user_entry_refused")
        if plan.kind == uninstall_plan.KIND_UNSAFE:
            return self._t("uninstaller_unsafe_command")
        return self._t("uninstaller_no_command")

    def _uninstall_queue_summary(self, interactive: list, silent: list) -> list[str]:
        # Which queue each program is in, shown before anything starts.
        lines = []
        if interactive:
            lines.append(self._t("uninstaller_queue_interactive_heading").format(
                count=len(interactive), programs=", ".join(p.name for p in interactive),
            ))
        if silent:
            lines.append(self._t("uninstaller_queue_silent_heading").format(
                count=len(silent), programs=", ".join(p.name for p in silent),
                minutes=uninstaller.UNINSTALL_TIMEOUT_SEC // 60,
            ))
        return lines

    def _build_uninstaller_card(self) -> QFrame:
        t = self._t
        page = ToolPage(
            t("category_uninstaller"),
            [t("tool_col_name"), t("tool_col_version"), t("tool_col_size"), t("tool_col_installed"), t("tool_col_note")],
            language=self.settings.language, search_text=t("uninstaller_search_placeholder"),
            log_name=t("a11y_uninstaller_console"),
        )
        # The window's page header carries the name.
        page.title_label.setVisible(False)
        page.empty_text = t("uninstaller_no_programs")
        console = page.console
        uninstall_button = page.primary_button
        select_all_btn = page.select_shown_button
        select_none_btn = page.clear_button
        note_column = 4

        show_combo = QComboBox()
        show_combo.setAccessibleName(t("uninstaller_show_name"))
        for mode in ("all", "large", "recent", "user"):
            show_combo.addItem(t(f"uninstaller_show_{mode}"), mode)
        page.add_tool(show_combo)
        refresh_button = self._make_selection_button(t("tool_refresh"), lambda: load_programs())
        page.add_tool(refresh_button)

        app_dir = str(paths.get_base_dir())
        # All keyed by uninstall_plan.program_key, not the name: two entries
        # can share a DisplayName (C2-9).
        # key -> PROTECTED_* code (research G01): shown, never uninstallable.
        protected: dict[str, str] = {}
        program_by_key: dict[str, uninstaller.InstalledProgram] = {}
        busy = {"run": False}

        def note_text(program, key: str) -> str:
            notes = []
            if key in protected:
                notes.append(t("uninstaller_protected_marker"))
            if uninstaller.is_user_hive_entry(program):
                notes.append(t("uninstaller_user_entry_marker"))
            return ", ".join(notes)

        def facts_text(program, key: str) -> str:
            # Why it is protected, publisher, location: in the details strip,
            # and as the row's tooltip.
            lines = [t(f"uninstaller_protected_{protected[key]}")] if key in protected else []
            lines += [line for line in (program.publisher, program.install_location) if line]
            return "\n".join(lines)

        def load_programs() -> None:
            page.clear_rows()
            protected.clear()
            program_by_key.clear()
            for program in uninstaller.list_installed_programs(uninstaller.reg_paths_for(self.target_user)):
                key = uninstall_plan.program_key(program)
                reason = panel_safety.protected_reason(program, app_dir)
                if reason is not None:
                    protected[key] = reason
                program_by_key[key] = program
                size_kb = program.estimated_size_kb or 0
                page.add_row(
                    key,
                    [
                        program.name, program.version or "", f"{size_kb / 1024:.1f} MB" if size_kb else "",
                        _date_text(program.install_date), note_text(program, key),
                    ],
                    sort_values={2: size_kb}, checkable=reason is None, tooltip=facts_text(program, key),
                )
            page.status_label.setText(
                t("uninstaller_status").format(count=len(program_by_key), time=datetime.now().strftime("%H:%M"))
            )
            page.apply_filter()

        def row_shown(key: str) -> bool:
            program = program_by_key[key]
            mode = show_combo.currentData()
            if mode == "large":
                return (program.estimated_size_kb or 0) > 100 * 1024
            if mode == "recent":
                age = _days_since(program.install_date)
                return age is not None and age <= 30
            if mode == "user":
                return uninstaller.is_user_hive_entry(program)
            return True

        page.row_filter = row_shown
        show_combo.currentIndexChanged.connect(lambda _index: page.apply_filter())

        def refresh_selection() -> None:
            keys = [key for key in page.checked_keys() if key in program_by_key]
            size_kb = sum(program_by_key[key].estimated_size_kb or 0 for key in keys)
            if size_kb:
                page.count_label.setText(t("tool_selected_size").format(count=len(keys), size=f"{size_kb / 1024:.1f} MB"))
            else:
                page.count_label.setText(t("tool_selected").format(count=len(keys)))
            # The button names the mode: a preview uninstalls nothing.
            primary = "uninstaller_primary_preview" if self.settings.dry_run else "uninstaller_primary_live"
            uninstall_button.setText(t(primary).format(count=len(keys)) if keys else t("uninstaller_uninstall_button"))
            uninstall_button.setEnabled(bool(keys) and not busy["run"])

        def show_details(key) -> None:
            program = program_by_key.get(key)
            if program is None:
                page.set_details("")
                return
            lines = [program.name]
            if key not in protected:
                lines = [self._uninstall_queue_line(program, uninstaller.program_plan(program, self._msi_log_dir()))]
            page.set_details("\n".join(lines + [facts_text(program, key)]).strip())

        page.checked_changed.connect(refresh_selection)
        page.current_changed.connect(show_details)
        # The mode can change while another page is shown.
        page.shown.connect(refresh_selection)
        load_programs()

        cleanup_container = QWidget()
        cleanup_layout = QVBoxLayout(cleanup_container)
        cleanup_layout.setContentsMargins(0, 0, 0, 0)
        cleanup_layout.setSpacing(2)
        cleanup_container.setVisible(False)
        page.layout().addWidget(cleanup_container)

        def set_controls_enabled(enabled: bool) -> None:
            busy["run"] = not enabled
            select_all_btn.setEnabled(enabled)
            select_none_btn.setEnabled(enabled)
            refresh_button.setEnabled(enabled)
            refresh_selection()

        def show_orphan_cleanup() -> None:
            while cleanup_layout.count():
                item = cleanup_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            orphans = uninstaller.find_orphaned_uninstall_entries(uninstaller.reg_paths_for(self.target_user))
            if not orphans:
                cleanup_container.setVisible(False)
                return
            heading = QLabel(self._t("uninstaller_leftovers_heading"))
            heading.setObjectName("sectionHeading")
            cleanup_layout.addWidget(heading)
            cleanup_layout.addWidget(QLabel(self._t("uninstaller_leftovers_count").format(count=len(orphans))))
            # InstalledProgram is a plain (unhashable) dataclass - using it as
            # the key raised TypeError. Where the entry lives is its identity.
            orphan_checkboxes: dict[tuple[int, str], QCheckBox] = {}
            orphan_by_key: dict[tuple[int, str], uninstaller.InstalledProgram] = {}
            for orphan in orphans:
                key = (orphan.registry_hive, orphan.registry_path)
                cb = QCheckBox(orphan.name)
                # Unchecked: every deleted entry is the technician's explicit
                # pick, not a default they would have to notice and untick.
                set_plain_tooltip(cb, f"{orphan.install_location or ''}\n{uninstaller.registry_key_name(*key)}")
                orphan_checkboxes[key] = cb
                orphan_by_key[key] = orphan
                cleanup_layout.addWidget(cb)
            clean_button = QPushButton(self._t("uninstaller_clean_leftovers_button"))
            clean_button.setObjectName("selectionBtn")

            def do_clean() -> None:
                chosen = [orphan_by_key[key] for key, cb in orphan_checkboxes.items() if cb.isChecked()]
                if not chosen:
                    return
                console.setVisible(True)
                self._show_console()
                risk = RiskLevel.DESTRUCTIVE.value

                def delete_command(orphan: uninstaller.InstalledProgram) -> str:
                    key_name = uninstaller.registry_key_name(orphan.registry_hive, orphan.registry_path)
                    return f'reg delete "{key_name}" /f'

                if self.settings.dry_run:
                    console.appendPlainText(self._t("dry_run_batch_note"))
                    for orphan in chosen:
                        command = delete_command(orphan)
                        console.appendPlainText(f"[DRY-RUN] {command}")
                        self._log_panel_action(
                            "_uninstaller", f"orphan_cleanup:{orphan.name}", command, 0, f"[DRY-RUN] {command}",
                            True, risk,
                        )
                    return
                if self._panel_refused_without_admin(console):
                    return
                lines = [
                    f"{o.name} ({uninstaller.registry_key_name(o.registry_hive, o.registry_path)})" for o in chosen
                ]
                listed = self._panel_confirm_list(lines)
                warning_text = self._t("uninstaller_orphan_confirm_text").format(count=len(chosen), entries=listed)
                if not confirm_dialog.ask(
                    self, self._t("uninstaller_leftovers_heading"), warning_text,
                    self._t("confirm_delete_entries").format(count=len(chosen)),
                    language=self.settings.language, risk=risk, listed=listed, lines=lines, live=True,
                    facts=confirm_dialog.facts(
                        self.settings.language, self._t("facts_rp_first"), self._t("facts_undo_backup"), "",
                    ),
                ):
                    for orphan in chosen:
                        self._log_system_event(
                            "risk_declined", None, "Technician declined the leftover registry cleanup - entry not deleted.",
                            risk=risk, warned=True, warning_text=warning_text,
                            subject=f"_uninstaller/orphan_cleanup:{orphan.name}", decision="declined",
                        )
                    return

                def after_restore_point(proceed: bool) -> None:
                    clean_button.setEnabled(True)
                    if not proceed:
                        console.appendPlainText(self._t("panel_cancelled_no_restore_point"))
                        return
                    delete_chosen(chosen, warning_text)

                # The .reg export covers each key; the restore point (G01)
                # covers what a wrongly flagged entry's program still needed.
                clean_button.setEnabled(False)
                if not self._start_panel_restore_point(
                    [f"_uninstaller/orphan_cleanup:{orphan.name}" for orphan in chosen], console, after_restore_point,
                ):
                    clean_button.setEnabled(True)

            def delete_chosen(chosen: list, warning_text: str) -> None:
                risk = RiskLevel.DESTRUCTIVE.value

                def delete_command(orphan: uninstaller.InstalledProgram) -> str:
                    key_name = uninstaller.registry_key_name(orphan.registry_hive, orphan.registry_path)
                    return f'reg delete "{key_name}" /f'

                # Not in the state folder: undo.ps1 imports these as an
                # administrator, and that folder may be writable without one.
                secured = backup_acl.secured_backup_dir()
                backup_dir = (secured or self.state_dir / "Backups") / self.run_id
                removed = 0
                for index, orphan in enumerate(chosen):
                    command = delete_command(orphan)
                    action_id = f"orphan_cleanup:{orphan.name}"
                    backup_path = uninstaller.orphan_backup_path(backup_dir, orphan.name)
                    # No backup, no delete: a wrongly flagged entry (e.g. a
                    # program on a drive that reappears later) must stay
                    # recoverable with "reg import".
                    if secured is None or not uninstaller.backup_registry_key(
                        orphan.registry_hive, orphan.registry_path, backup_path,
                    ):
                        console.appendPlainText(self._t("uninstaller_orphan_backup_failed").format(name=orphan.name))
                        self._log_panel_action(
                            "_uninstaller", action_id, command, 1,
                            f"Registry backup to {backup_path} failed - entry not deleted.",
                            False, risk, True, warning_text,
                        )
                        continue
                    deleted = uninstaller.remove_registry_key(orphan.registry_hive, orphan.registry_path)
                    output = f"Backup: {backup_path}"
                    if deleted:
                        removed += 1
                        # The .reg backup makes this reversible - undo.ps1
                        # re-imports it (ps_str: a ’ in the path ended '...', K8).
                        from ..ops import ps_str
                        self._undo_steps.append(
                            f"reg import {ps_str(str(backup_path))}; "
                            "if ($LASTEXITCODE -ne 0) { throw 'the registry backup could not be imported.' }"
                        )
                    else:
                        output += "\nDeleting the registry entry failed."
                        console.appendPlainText(f"[{self._t('status_failed')}] {orphan.name}")
                    self._log_panel_action(
                        "_uninstaller", action_id, command, 0 if deleted else 1, output,
                        False, risk, True, warning_text,
                    )
                    if deleted and not self._write_undo_script():
                        left = chosen[index + 1:]
                        if left:
                            self._report_skipped_without_undo(
                                [f"_uninstaller/orphan_cleanup:{o.name}" for o in left], [o.name for o in left],
                                console.appendPlainText,
                            )
                        break
                console.appendPlainText(self._t("uninstaller_leftovers_removed").format(count=removed))
                # Rescan: deleted entries drop off the list, anything that
                # failed or was left unticked stays for another try.
                show_orphan_cleanup()

            clean_button.clicked.connect(lambda _checked=False: do_clean())
            cleanup_layout.addWidget(clean_button)
            cleanup_container.setVisible(True)

        def start_uninstall() -> None:
            selected = [program_by_key[key] for key in page.checked_keys() if key in program_by_key]
            if not selected:
                return
            risk = RiskLevel.DESTRUCTIVE.value
            # Protected rows can't be ticked, but a checkbox can still be set
            # programmatically - refuse here too, and say so on record.
            key_of = uninstall_plan.program_key
            refused = [p for p in selected if key_of(p) in protected]
            if refused:
                selected = [p for p in selected if key_of(p) not in protected]
                lines = [f"{p.name} - {self._t('uninstaller_protected_' + protected[key_of(p)])}" for p in refused]
                console.setVisible(True)
                self._show_console()
                for line in lines:
                    console.appendPlainText(f"[{self._t('uninstaller_protected_marker')}] {line}")
                for program in refused:
                    self._log_system_event(
                        "protected_program", None,
                        f"Uninstall refused - protected program ({protected[key_of(program)]}).",
                        risk=risk, subject=f"_uninstaller/{program.name}",
                    )
                if not self.settings.dry_run:
                    _plain_box(
                        self, QMessageBox.Information, self._t("uninstaller_confirm_title"),
                        self._t("uninstaller_protected_refused").format(programs=self._panel_confirm_list(lines)),
                    )
                if not selected:
                    return
            # Built once (research G15): the installer type decides the
            # silent switches and the queue, and the same plan is what the
            # dialog shows, the runner runs and the audit log records.
            plans = {key_of(p): uninstaller.program_plan(p, self._msi_log_dir()) for p in selected}
            interactive_queue, silent_queue = uninstall_plan.split_queues(selected, plans)
            selected = interactive_queue + silent_queue
            if self.settings.dry_run:
                # DRY-RUN never starts an uninstaller - it shows and logs the
                # exact command each one would run, and the rows stay put.
                console.setVisible(True)
                self._show_console()
                console.appendPlainText(self._t("uninstaller_dry_run_notice"))
                for line in self._uninstall_queue_summary(interactive_queue, silent_queue):
                    console.appendPlainText(line)
                for program in selected:
                    command = plans[key_of(program)].command
                    console.appendPlainText(
                        f"[DRY-RUN] {program.name}: {command or self._uninstall_no_run_text(plans[key_of(program)], program)}"
                    )
                    self._log_panel_action(
                        "_uninstaller", program.name, command, 0,
                        f"[DRY-RUN] {command}" if command else "[DRY-RUN] No uninstall command found for this program.",
                        True, risk,
                    )
                # In the page as well: the log may be folded.
                page.set_result(self._t("uninstaller_dry_run_notice"))
                # Same next step as a real run: the leftover scan only reads
                # the registry, and cleaning honours DRY-RUN as well.
                show_orphan_cleanup()
                return
            if self._panel_refused_without_admin(console):
                return
            # A silent uninstall runs with no uninstaller window at all -
            # the only chance to stop it is this dialog, so say so; and say
            # which queue each program is in (research G15).
            lines = [self._uninstall_queue_line(p, plans[key_of(p)]) for p in selected]
            listed = self._panel_confirm_list(lines)
            warning_text = self._t("uninstaller_confirm_text").format(
                count=len(selected), programs=listed,
            ) + "\n\n" + self._t("uninstaller_confirm_queues_note").format(
                minutes=uninstaller.UNINSTALL_TIMEOUT_SEC // 60,
            )
            if not confirm_dialog.ask(
                self, self._t("uninstaller_confirm_title"), warning_text,
                self._t("confirm_uninstall").format(count=len(selected)),
                language=self.settings.language, risk=risk, listed=listed, lines=lines, live=True,
                facts=confirm_dialog.facts(
                    self.settings.language, self._t("facts_rp_first"), "", self._t("facts_restart_maybe"),
                ),
                # P1: an uninstall cannot be undone - one tick before Confirm works.
                acknowledge=self._t("confirm_ack_irreversible"),
            ):
                # Logged like a declined catalog action (_dispatch_action).
                for program in selected:
                    self._log_system_event(
                        "risk_declined", None, "Technician declined the uninstall confirmation - program not uninstalled.",
                        risk=risk, warned=True, warning_text=warning_text,
                        subject=f"_uninstaller/{program.name}", decision="declined",
                    )
                return
            # K2: an entry from the client's hive may be planted by any of
            # their processes and runs elevated - one dialog per entry with
            # the exact command, default No, silent queue included.
            user_entries = [p for p in selected if uninstaller.is_user_hive_entry(p) and plans[key_of(p)].command]
            for index, program in enumerate(user_entries, 1):
                entry_text = self._t("uninstaller_user_entry_confirm").format(
                    name=program.name, user=self.target_user.target_user or self.target_user.target_sid or "?",
                    command=plans[key_of(program)].command,
                ) + "\n\n" + self._t("uninstaller_user_entry_runs_as_technician").format(
                    user=self.target_user.target_user or self.target_user.target_sid or "?",
                )
                if not confirm_dialog.ask(
                    self,
                    self._t("uninstaller_entry_title").format(
                        title=self._t("uninstaller_confirm_title"), index=index, total=len(user_entries),
                    ),
                    entry_text, self._t("confirm_run_command"),
                    language=self.settings.language, risk=risk, command=plans[key_of(program)].command, live=True,
                ):
                    selected.remove(program)
                    self._log_system_event(
                        "risk_declined", None, "Technician declined the per-user uninstall entry - program not uninstalled.",
                        risk=risk, warned=True, warning_text=entry_text,
                        subject=f"_uninstaller/{program.name}", decision="declined",
                    )
            if not selected:
                return
            # A running program's uninstaller fails half-way or leaves files
            # it could not delete (research G01) - ask to close it first.
            if not self._confirm_programs_closed(
                self._t("uninstaller_confirm_title"),
                [(p.name, p, f"_uninstaller/{p.name}") for p in selected],
                [f"_uninstaller/{p.name}" for p in selected], risk,
                "Technician cancelled the uninstall - the program was still running, not uninstalled.",
            ):
                return

            def after_restore_point(proceed: bool) -> None:
                if not proceed:
                    set_controls_enabled(True)
                    console.appendPlainText(self._t("panel_cancelled_no_restore_point"))
                    return
                run_uninstall(selected, plans, warning_text)

            # An uninstall has no undo - the restore point is the way back.
            set_controls_enabled(False)
            if not self._start_panel_restore_point(
                [f"_uninstaller/{program.name}" for program in selected], console, after_restore_point,
            ):
                set_controls_enabled(True)

        def run_uninstall(selected: list, plans: dict, warning_text: str) -> None:
            risk = RiskLevel.DESTRUCTIVE.value
            # Still installed after msiexec 1618 - the row stays for a retry.
            keep_rows: set[str] = set()
            counts = {"ok": 0, "failed": 0}
            # What has not run yet, and whether undo.ps1 was lost on the way.
            waiting = {uninstall_plan.program_key(program): program for program in selected}
            undo_state = {"lost": False, "error": False}
            set_controls_enabled(False)
            page.set_result("")
            for program in selected:
                page.set_text(uninstall_plan.program_key(program), note_column, self._t("tool_state_waiting"))
            console.setVisible(True)
            self._show_console()
            console.appendPlainText(self._t("uninstaller_running"))
            for line in self._uninstall_queue_summary(*uninstall_plan.split_queues(selected, plans)):
                console.appendPlainText(line)
            # On self, not the card: closeEvent and the app update's hand-off
            # guard must both know an uninstall is still running.
            runner = uninstaller.UninstallRunner(selected, parent=self, plans=plans)
            # The next program starts only once this one is in undo.ps1.
            runner.recorded = threading.Semaphore(0)
            self._uninstall_runner = runner

            def on_program_finished(key: str, ok: bool, output: str, outcome: str) -> None:
                try:
                    record_program(key, ok, output, outcome)
                except Exception:
                    # Not on record: the rest must not run.
                    undo_state["error"] = True
                    runner.requestInterruption()
                    raise
                finally:
                    runner.recorded.release()

            def record_program(key: str, ok: bool, output: str, outcome: str) -> None:
                waiting.pop(key, None)
                name = program_by_key[key].name
                # Recorded before any widget is touched, so a console error
                # can never leave a real uninstall out of the log.
                plan = plans.get(key)
                command = plan.command if plan is not None else ""
                self._log_panel_action(
                    "_uninstaller", name, command, 0 if ok else 1, output, False, risk, True, warning_text,
                )
                # An uninstall has no rollback - undo.ps1 lists it under
                # "NOT reversible" (a failed one too: it may have removed
                # part of the program before failing).
                # Not for a program with no uninstall command at all: nothing
                # ran, so there is nothing to call irreversible.
                if command:
                    irreversible = f"[{risk}] {self._t('category_uninstaller')}: {name}"
                    if not ok:
                        irreversible += " - exit 1"
                    self._irreversible_actions.append(irreversible)
                    if not self._write_undo_script():
                        undo_state["lost"] = True
                        runner.requestInterruption()
                if outcome == uninstall_plan.OUTCOME_BUSY_RETRY or not ok:
                    # G19: a failed uninstall is probably still installed -
                    # keep its row for another try.
                    keep_rows.add(key)
                status = self._t("status_ok") if ok else self._t("status_failed")
                console.appendPlainText(f"[{status}] {name}")
                counts["ok" if ok else "failed"] += 1
                state = self._t("tool_state_done" if ok else "tool_state_failed")
                # msiexec's 1605/1641/3010/1618 etc. in the technician's
                # language; the English text for the audit stays in the output.
                if outcome and outcome != uninstall_plan.OUTCOME_OK:
                    console.appendPlainText(self._t(f"uninstaller_outcome_{outcome}"))
                    state += ": " + self._t(f"uninstaller_outcome_{outcome}")
                # The row says how it ended; a failed one stays, so marked.
                page.set_text(key, note_column, state)
                if output:
                    console.appendPlainText(output)

            def on_all_finished() -> None:
                if any(undo_state.values()) and waiting:
                    names = [program.name for program in waiting.values()]
                    self._report_rest_not_run(
                        undo_state["lost"], [f"_uninstaller/{name}" for name in names], names, console.appendPlainText,
                    )
                    for key in waiting:
                        keep_rows.add(key)
                        page.set_text(key, note_column, "")
                elif waiting and self._close_after_restore_point:
                    for program in waiting.values():
                        self._log_system_event(
                            "not_run_closing", None, "PortableFix was closing - uninstall not started.",
                            subject=f"_uninstaller/{program.name}", decision="skip",
                        )
                    keep_rows.update(waiting)
                for program in selected:
                    key = uninstall_plan.program_key(program)
                    if key in keep_rows:
                        continue
                    program_by_key.pop(key, None)
                    page.remove_row(key)
                set_controls_enabled(True)
                page.set_result(self._t("uninstaller_result").format(ok=counts["ok"], failed=counts["failed"]))
                show_orphan_cleanup()
                self._refresh_report()

            runner.program_finished.connect(_ignore_deleted(on_program_finished))
            runner.all_finished.connect(_ignore_deleted(on_all_finished))
            runner.start()

        uninstall_button.clicked.connect(lambda _checked=False: start_uninstall())
        refresh_selection()
        page.select_first()
        return page

"""The program updates (winget) page."""

import threading
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QToolButton,
    QWidget,
)
from pathlib import Path

from .. import uninstaller, winget_updates
from ..models import RiskLevel
from . import confirm_dialog
from .mw_common import _ignore_deleted, _thread_running
from .tool_page import ToolPage


class WingetPanelMixin:
    """The winget updates panel.

    Methods moved verbatim out of MainWindow, which inherits them."""

    def _build_winget_updates_panel(self) -> QWidget:
        t = self._t
        # The category card around this page already carries the heading.
        page = ToolPage(
            t("category_winget"),
            [
                t("winget_col_program"), t("winget_col_installed"), t("winget_col_available"),
                t("winget_col_source"), t("tool_col_state"),
            ],
            language=self.settings.language, search_text=t("winget_search_placeholder"),
            search_name=t("a11y_winget_search"), list_name=t("a11y_winget_list"),
            log_name=t("a11y_winget_console"), framed=False,
        )
        panel = page
        console = page.console
        state_column = 4
        updates_tab, standard_tab, ignored_tab = 0, 1, 2
        for key in ("winget_tab_updates", "winget_tab_standard", "winget_tab_ignored"):
            page.tabs.addTab(t(key))
        page.tabs.setVisible(True)
        page.set_notice(t("winget_scanning"), "ok")

        def set_status(text: str, state: str, detail: str = "") -> None:
            # winget's own (localized) words on a failed scan - shown as-is
            # under the notice, never parsed; cleared by every other status.
            page.set_notice(text, state, detail)
            self._winget_status_line.setText(text)

        # Refresh must stay reachable even when the scan finds nothing to
        # update (or hasn't run yet): it lives in the toolbar, never with
        # the rows.
        refresh_btn = QPushButton(t("winget_refresh_button"))
        refresh_btn.setObjectName("selectionBtn")
        page.add_tool(refresh_btn)
        more_btn = QToolButton()
        more_btn.setObjectName("selectionBtn")
        more_btn.setText(t("tool_more"))
        more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(more_btn)
        export_action = more_menu.addAction(t("winget_export_button"))
        import_action = more_menu.addAction(t("winget_import_button"))
        more_btn.setMenu(more_menu)
        page.add_tool(more_btn)

        # shortcut: the automatic check stays on the page until the Settings
        # dialog (package C) has its "Updates" section; then it moves there.
        auto_check_row = QHBoxLayout()
        auto_check_row.setContentsMargins(0, 0, 0, 0)
        auto_check_checkbox = QCheckBox(t("winget_auto_check_label"))
        self.winget_auto_check_checkbox = auto_check_checkbox
        auto_check_row.addWidget(auto_check_checkbox)
        auto_check_interval = QComboBox()
        auto_check_interval.setAccessibleName(t("a11y_winget_interval"))
        _AUTO_CHECK_MINUTES = [15, 30, 60, 120]
        for minutes in _AUTO_CHECK_MINUTES:
            auto_check_interval.addItem(t("winget_interval_minutes").format(minutes=minutes), minutes)
        auto_check_row.addWidget(auto_check_interval)
        auto_check_row.addStretch(1)
        auto_check_row_widget = QWidget()
        auto_check_row_widget.setLayout(auto_check_row)
        page.layout().addWidget(auto_check_row_widget)

        select_all_btn = page.select_shown_button
        select_none_btn = page.clear_button
        update_btn = page.primary_button
        update_btn.setEnabled(False)
        # Only shown while an update run (restore point included) is going.
        cancel_btn = page.stop_button
        cancel_btn.setText(t("winget_cancel_button"))

        package_by_id: dict[str, object] = {}
        known_packages: dict[str, object] = {}
        # package id -> ok of its last update attempt. Survives the rescan
        # that follows a run, which rebuilds every row: without it a finished
        # run left the same list, nothing checked and no trace of what failed.
        last_results: dict[str, bool] = {}
        # The last update scan, so coming back from another tab needs no scan.
        last_scan: dict[str, list | None] = {"packages": None}
        # True while the list holds the standard set (P-11) instead of the
        # outdated packages: the run button then installs.
        mode = {"install": False}
        run_state = {"busy": False}
        # One scan at a time (G5): Refresh during a scan used to start a
        # second and third one, and closeEvent waits for only one. Cleared
        # when the result arrives - the thread may still be winding down.
        scan_state = {"busy": False}
        # True while the update confirmation (or the running-programs prompt,
        # or the restore point before the update) is pending: the nested event
        # loops still fire auto_check_timer, and a scan then would rebuild the
        # rows under the pending answer.
        confirm_state = {"open": False}

        def checked_ids() -> list[str]:
            return [pid for pid in page.checked_keys() if page.is_checkable(pid) and pid in package_by_id]

        def update_button_state() -> None:
            count = len(checked_ids())
            page.count_label.setText(t("tool_selected").format(count=count))
            # The button names what it does and the mode: a preview installs nothing.
            key = "winget_primary_install" if mode["install"] else "winget_primary_update"
            if self.settings.dry_run:
                key += "_preview"
            idle = "winget_std_install_button" if mode["install"] else "winget_update_selected_button"
            update_btn.setText(t(key).format(count=count) if count else t(idle))
            update_btn.setEnabled(bool(count) and not run_state["busy"] and not scan_state["busy"])

        def refresh_tab_texts() -> None:
            shown_count = len(shown(last_scan["packages"] or []))
            page.tabs.setTabText(updates_tab, f"{t('winget_tab_updates')} ({shown_count})")
            page.tabs.setTabText(ignored_tab, f"{t('winget_tab_ignored')} ({len(self.settings.winget_ignored_ids)})")

        def show_tab(index: int) -> None:
            page.tabs.blockSignals(True)
            page.tabs.setCurrentIndex(index)
            page.tabs.blockSignals(False)

        def show_details(_key=None) -> None:
            # What a tooltip and per-row buttons said: the focused row's id
            # and what can be done with it, readable without a mouse.
            page.clear_detail_buttons()
            key = page.current_key()
            if key is None:
                page.set_details("")
                return
            package = package_by_id.get(key) or known_packages.get(key)
            name = package.name if package is not None else key
            page.set_details(f"{name} · {key}")
            if page.tabs.currentIndex() == ignored_tab:
                page.add_detail_button(
                    t("winget_unignore_button"), lambda: unignore_package(key),
                    t("a11y_winget_unignore").format(name=name),
                )
            elif page.tabs.currentIndex() == updates_tab and package is not None:
                page.add_detail_button(
                    t("winget_ignore_button"), lambda: ignore_package(key), t("a11y_winget_ignore").format(name=name),
                ).setEnabled(not run_state["busy"])
                if last_results.get(key) is False:
                    def open_app() -> None:
                        found = uninstaller.find_program_by_name(name)
                        if found is not None:
                            uninstaller.launch_program(found)

                    page.add_detail_button(
                        t("winget_manual_update_button"), open_app, t("a11y_winget_manual_update").format(name=name),
                    )

        def remove_row(package_id: str) -> None:
            package_by_id.pop(package_id, None)
            page.remove_row(package_id)
            update_button_state()

        def ignore_package(package_id: str) -> None:
            if package_id not in self.settings.winget_ignored_ids:
                self.settings.winget_ignored_ids.append(package_id)
                self._persist_settings()
            remove_row(package_id)
            refresh_tab_texts()

        def unignore_package(package_id: str) -> None:
            if package_id in self.settings.winget_ignored_ids:
                self.settings.winget_ignored_ids.remove(package_id)
                self._persist_settings()
            refresh_tab_texts()
            # No scan: the last one already listed the package, and a scan
            # would rebuild the rows under a pending confirmation or a run.
            if page.tabs.currentIndex() == ignored_tab:
                show_ignored()

        def show_ignored() -> None:
            clear_rows(False)
            page.set_checkable(False)
            page.empty_text = t("winget_ignored_empty")
            for pid in self.settings.winget_ignored_ids:
                package = known_packages.get(pid)
                page.add_row(pid, [package.name if package is not None else pid, "", "", "", ""], checkable=False, tooltip=pid)
            set_status(t("winget_ignored_heading"), "ok")
            page.apply_filter()
            page.select_first()
            show_details()

        def shown(packages: list) -> list:
            return winget_updates.visible_packages(
                packages, set(self.settings.winget_ignored_ids), self.settings.winget_updated_unknown,
            )

        def clear_rows(install: bool) -> None:
            page.clear_rows()
            package_by_id.clear()
            page.empty_text = ""
            page.set_checkable(True)
            mode["install"] = install
            update_button_state()

        def add_row(package, texts: list[str], checkable: bool = True) -> None:
            package_by_id[package.id] = package
            page.add_row(package.id, texts, checkable=checkable, tooltip=package.id)

        def populate_standard(apps: list, installed_ids) -> None:
            # installed_ids None: the check failed, so every app is ticked.
            clear_rows(True)
            installed = installed_ids or set()
            missing = winget_updates.apps_to_install(apps, installed)
            for app in apps:
                state = ""
                if not app.supported:
                    # Never installed (P-11 review): winget would search every source.
                    state = t("winget_std_unsupported_suffix")
                elif app not in missing:
                    state = t("winget_std_installed_suffix")
                add_row(app, [app.id, "", "", app.source, state], checkable=app.supported)
                page.set_checked(app.id, app.supported and app in missing)
            if installed_ids is None:
                set_status(t("winget_std_check_failed"), "warn")
            else:
                set_status(
                    t("winget_std_listed").format(count=len(apps), installed=len(apps) - len(missing)), "ok",
                )
            page.apply_filter()
            page.select_first()
            update_button_state()
            show_details()

        def populate(packages: list) -> None:
            show_tab(updates_tab)
            clear_rows(False)
            last_scan["packages"] = list(packages)
            page.status_label.setText(t("winget_checked_at").format(time=datetime.now().strftime("%H:%M")))
            for package in packages:
                known_packages[package.id] = package
            visible_packages = shown(packages)
            refresh_tab_texts()
            if not visible_packages:
                set_status(t("winget_no_updates"), "ok")
                show_details()
                return
            set_status(t("winget_updates_found").format(count=len(visible_packages)), "warn")
            for package in visible_packages:
                state = ""
                attempted_ok = last_results.get(package.id)
                if attempted_ok is not None:
                    # Still offered after its installer reported success:
                    # either an "Unknown" installed version winget can never
                    # compare, or the installer exited 0 and left the old one.
                    if not attempted_ok:
                        state = t("winget_row_failed")
                    elif winget_updates.has_unknown_installed_version(package):
                        state = t("winget_row_still_listed")
                    else:
                        state = t("winget_row_still_old")
                add_row(package, [
                    package.name, package.installed_version, package.available_version,
                    getattr(package, "source", "") or "", state,
                ])
            page.apply_filter()
            page.select_first()
            update_button_state()
            show_details()

        def describe_scan_error(error) -> str:
            code = ""
            if error.exit_code is not None:
                code = self._t("winget_exit_code_suffix").format(code=error.exit_code_hex)
            if error.kind == "unavailable":
                key = {
                    "not_found": "winget_unavailable_not_found", "unsafe": "winget_unavailable_unsafe",
                }.get(error.reason, "winget_unavailable_cannot_start")
                return self._t(key).format(code=code)
            if error.reason == "timeout":
                return self._t("winget_scan_timeout").format(seconds=winget_updates._SCAN_TIMEOUT_SEC)
            if error.reason == "unparsed":
                return self._t("winget_scan_unparsed_rows" if error.packages else "winget_scan_unparsed")
            text = self._t("winget_scan_failed").format(code=code)
            hint = {"sources": "winget_scan_hint_sources", "outdated": "winget_scan_hint_outdated"}.get(error.reason)
            if hint:
                text += " " + self._t(hint)
            return text

        def on_scan_failed(error) -> None:
            # An empty list here used to read as "no updates" - a false
            # all-clear on a PC where winget is missing or the scan broke.
            # Rows winget still listed before failing are real updates, so
            # they stay; the banner says the list may be incomplete.
            packages = list(error.packages)
            populate(packages)
            text = describe_scan_error(error)
            # Only when a list is actually shown - populate hides it when
            # every partial row is on the ignore list.
            if shown(packages):
                text += " " + self._t("winget_scan_partial")
            set_status(text, "warn", error.detail)

        def start_scan_runner(on_finished, on_failed, scan=None) -> bool:
            if scan_state["busy"]:
                return False
            scan_state["busy"] = True
            # Not offered while it is being read again.
            page.tree.setVisible(False)
            refresh_btn.setEnabled(False)
            page.tabs.setEnabled(False)
            update_button_state()

            def done(handler):
                def wrapped(result) -> None:
                    scan_state["busy"] = False
                    # Not the update thread: it can outlive its last signal, and
                    # a rescan that failed at once then left Refresh off for good.
                    if not run_state["busy"]:
                        refresh_btn.setEnabled(True)
                        page.tabs.setEnabled(True)
                    handler(result)
                    update_button_state()
                return wrapped

            runner = winget_updates.WingetScanRunner(parent=self, **({"scan": scan} if scan else {}))
            self._winget_scan_runner = runner
            runner.scan_finished.connect(_ignore_deleted(done(on_finished)))
            runner.scan_failed.connect(_ignore_deleted(done(on_failed)))
            runner.start()
            return True

        def start_scan() -> None:
            if not scan_state["busy"]:
                set_status(self._t("winget_scanning"), "ok")
            start_scan_runner(populate, on_scan_failed)

        def open_standard_set() -> None:
            clear_rows(True)
            path = winget_updates.standard_apps_path(self.state_dir)
            if not path.is_file():
                set_status(self._t("winget_std_missing").format(path=path), "warn")
                return
            try:
                apps = winget_updates.load_standard_apps(path)
            except (OSError, ValueError) as exc:
                set_status(self._t("winget_std_invalid").format(path=path), "warn", str(exc))
                return
            if not apps:
                set_status(self._t("winget_std_empty").format(path=path), "warn")
                return
            if start_scan_runner(
                lambda ids: populate_standard(apps, {str(i).lower() for i in ids}),
                lambda _error: populate_standard(apps, None),
                scan=winget_updates.list_installed_ids,
            ):
                set_status(self._t("winget_std_checking"), "ok")

        def export_list() -> None:
            packages = list(package_by_id.values())
            if not packages:
                return
            path_str, _ = QFileDialog.getSaveFileName(
                panel, self._t("winget_export_button"), "winget_packages.json", "JSON (*.json)"
            )
            if not path_str:
                return
            try:
                winget_updates.export_package_list(packages, Path(path_str))
            except OSError as exc:
                set_status(self._t("winget_export_failed"), "warn", str(exc))
                return
            set_status(self._tn("winget_export_success", len(packages), "package"), "ok")

        def import_list() -> None:
            path_str, _ = QFileDialog.getOpenFileName(
                panel, self._t("winget_import_button"), "", "JSON (*.json)"
            )
            if not path_str:
                return
            try:
                imported_ids = winget_updates.import_package_ids(Path(path_str))
            except (OSError, ValueError):
                set_status(self._t("winget_import_failed"), "warn")
                return
            checked = 0
            for pid in page.keys():
                if pid in imported_ids and page.is_checkable(pid):
                    page.set_checked(pid, True)
                    checked += 1
            set_status(self._tn("winget_import_success", checked, "package"), "ok")

        def apply_auto_check_setting() -> None:
            minutes = auto_check_interval.currentData() if auto_check_checkbox.isChecked() else 0
            self.settings.winget_auto_check_minutes = minutes
            auto_check_interval.setEnabled(auto_check_checkbox.isChecked())
            # Quiet mode keeps the saved interval but never scans on its
            # own - winget refreshes its sources over the network. A
            # minimized window doesn't scan either, like the sysinfo polling.
            if minutes and not self.settings.quiet_mode and not self._window_minimized:
                # Every window state change re-applies this; restarting an
                # unchanged running timer would push the next scan back.
                if not auto_check_timer.isActive() or auto_check_timer.interval() != minutes * 60_000:
                    auto_check_timer.start(minutes * 60_000)
            else:
                auto_check_timer.stop()

        def auto_check_tick() -> None:
            # A scan mid-batch would clear the rows out from under the update
            # in progress (populate() rebuilds them from scratch), visibly
            # resetting the panel. Nor while the standard set or the ignored
            # list is shown: the result would switch the tab under the technician.
            if confirm_state["open"] or page.tabs.currentIndex() != updates_tab:
                return
            # A scan started now would be a long task the update hand-off
            # has to refuse, or one the closing app has to wait for.
            if self._update_in_progress or self._closing_for_update:
                return
            # _thread_running, not isRunning(): the update runner deletes
            # itself when done, and the dead wrapper raised on every tick -
            # the periodic scan silently never ran again.
            if not _thread_running(self._winget_update_runner):
                start_scan()

        auto_check_timer = QTimer(panel)
        auto_check_timer.timeout.connect(auto_check_tick)
        saved_minutes = self.settings.winget_auto_check_minutes
        if saved_minutes in _AUTO_CHECK_MINUTES:
            auto_check_checkbox.setChecked(True)
            auto_check_interval.setCurrentIndex(_AUTO_CHECK_MINUTES.index(saved_minutes))
        else:
            auto_check_interval.setEnabled(False)
        apply_auto_check_setting()
        def on_auto_check_changed(*_args) -> None:
            apply_auto_check_setting()
            self._persist_settings()

        auto_check_checkbox.toggled.connect(on_auto_check_changed)
        auto_check_interval.currentIndexChanged.connect(on_auto_check_changed)

        def on_quiet_mode_changed() -> None:
            # The timer itself follows _apply_polling_state, which the
            # toggle already ran. Leaving quiet mode brings back the scan it skipped at start -
            # otherwise the panel keeps saying "click Refresh" in loud mode.
            if not self.settings.quiet_mode and page.notice_label.text() == self._t("winget_quiet_mode"):
                auto_check_tick()

        self._winget_apply_auto_check = apply_auto_check_setting
        self._winget_on_quiet_mode_changed = on_quiet_mode_changed

        def winget_upgrade_command(package_id: str) -> str:
            # Same argv as winget_updates._run_winget_upgrade; its
            # "--location" and as-the-user retries show up in the output.
            return (
                f"winget upgrade --id {package_id} --silent --include-unknown "
                "--accept-package-agreements --accept-source-agreements --disable-interactivity"
            )

        def winget_command(package, install: bool) -> str:
            # From the package object, not package_by_id: a rescan clears that.
            # The per-user retry (no machine installer) shows up in the output.
            if install:
                return " ".join(["winget", *winget_updates.install_argv(package)])
            return winget_upgrade_command(package.id)

        # The Cancel button's state for the current run: "cancelled" is also
        # what lets the restore point's callback tell a click from a failure.
        cancel_state = {"cancelled": False}

        def cancel_update() -> None:
            cancel_state["cancelled"] = True
            cancel_btn.setEnabled(False)
            console.appendPlainText(self._t("winget_cancelling"))
            runner = self._winget_update_runner
            if _thread_running(runner):
                runner.request_cancel()
                return
            # Still making the restore point: kill its PowerShell; its
            # result comes back as cancelled and after_restore_point stops.
            restore_runner = self._pending_panel_restore_point_runner
            if _thread_running(restore_runner):
                restore_runner.request_cancel()

        def set_controls_enabled(enabled: bool) -> None:
            run_state["busy"] = not enabled
            select_all_btn.setEnabled(enabled)
            select_none_btn.setEnabled(enabled)
            refresh_btn.setEnabled(enabled)
            page.tabs.setEnabled(enabled)
            update_button_state()
            show_details()

        def start_update() -> None:
            selected_packages = [package_by_id[pid] for pid in checked_ids()]
            if not selected_packages:
                return
            # The app update's hand-off checked for long tasks right before
            # its handshake; one begun during it would hold up the exit the
            # updater is waiting for.
            if self._update_phase == "launch" or self._closing_for_update:
                self.statusBar().showMessage(self._t("winget_update_blocked_by_app_update"))
                return
            # Installs a newer version with no way back - a MODERATE change
            # by the catalog's own yardstick, confirmed like one. So does
            # installing the standard set.
            risk = RiskLevel.MODERATE.value
            install = mode["install"]
            verb = "install" if install else "update"
            not_done = "installed" if install else "updated"

            if self.settings.dry_run:
                # Nothing is started: DRY-RUN must never install anything,
                # so this only shows (and logs) what would have run.
                console.setVisible(True)
                self._show_console()
                console.appendPlainText(self._t("winget_std_dry_run_notice" if install else "winget_update_dry_run_notice"))
                for package in selected_packages:
                    command = winget_command(package, install)
                    console.appendPlainText(f"[DRY-RUN] {command}")
                    self._log_panel_action("_winget", package.id, command, 0, f"[DRY-RUN] {command}", True, risk)
                return
            if self._panel_refused_without_admin(console):
                return
            if install:
                lines = [f"{p.id} ({p.source})" for p in selected_packages]
            else:
                lines = [f"{p.name}  {p.installed_version} → {p.available_version}" for p in selected_packages]
            listed = self._panel_confirm_list(lines)
            warning_text = self._t("winget_std_confirm_text" if install else "winget_update_confirm_text").format(
                count=len(selected_packages), packages=listed,
            )
            confirm_state["open"] = True
            try:
                confirmed = confirm_dialog.ask(
                    self, self._t("category_winget"), warning_text,
                    self._t("confirm_install" if install else "confirm_update").format(count=len(selected_packages)),
                    language=self.settings.language, risk=risk, listed=listed, lines=lines, live=True,
                    # winget cannot bring the old version back; a new install has none.
                    facts=confirm_dialog.facts(
                        self.settings.language, self._t("facts_rp_first"),
                        "" if install else self._t("facts_undo_old_version"), self._t("facts_restart_maybe"),
                    ),
                )
            finally:
                confirm_state["open"] = False
            if not confirmed:
                # Logged like a declined catalog action (_dispatch_action).
                for package in selected_packages:
                    self._log_system_event(
                        "risk_declined", None, f"Technician declined the winget {verb} confirmation - package not {not_done}.",
                        risk=risk, warned=True, warning_text=warning_text,
                        subject=f"_winget/{package.id}", decision="declined",
                    )
                return
            # An installer replacing files of a running program fails, asks
            # for a reboot or kills it with unsaved work (research G01).
            # A new install replaces nothing.
            confirm_state["open"] = True
            try:
                closed = install or self._confirm_programs_closed(
                    self._t("category_winget"), self._winget_running_targets(selected_packages),
                    [f"_winget/{p.id}" for p in selected_packages], risk,
                    "Technician cancelled the winget update - the program was still running, package not updated.",
                )
            finally:
                confirm_state["open"] = False
            if not closed:
                return

            def after_restore_point(proceed: bool) -> None:
                confirm_state["open"] = False
                if cancel_state["cancelled"]:
                    # Cancel was clicked while the restore point was made (or
                    # during the "continue anyway?" gap): nothing is started.
                    cancel_btn.setVisible(False)
                    set_controls_enabled(True)
                    console.appendPlainText(self._t("winget_cancelled_before_start"))
                    self.statusBar().showMessage(self._t("winget_cancelled_before_start"))
                    return
                if proceed and (self._update_phase == "launch" or self._closing_for_update):
                    # The app update's hand-off began while the restore point
                    # ran - same refusal as a click at that moment.
                    self.statusBar().showMessage(self._t("winget_update_blocked_by_app_update"))
                    proceed = False
                if not proceed:
                    cancel_btn.setVisible(False)
                    set_controls_enabled(True)
                    console.appendPlainText(self._t("panel_cancelled_no_restore_point"))
                    return
                run_update(selected_packages, warning_text, install)

            # Same safety net as a batch (G01): winget has no way back to the
            # previous version, a restore point does.
            set_controls_enabled(False)
            cancel_state["cancelled"] = False
            cancel_btn.setEnabled(True)
            cancel_btn.setVisible(True)
            confirm_state["open"] = True
            if not self._start_panel_restore_point(
                [f"_winget/{package.id}" for package in selected_packages], console, after_restore_point,
            ):
                confirm_state["open"] = False
                cancel_btn.setVisible(False)
                set_controls_enabled(True)

        def run_update(selected_packages: list, warning_text: str, install: bool) -> None:
            risk = RiskLevel.MODERATE.value
            # The run's own packages: a rescan mid-run clears package_by_id.
            run_packages = {package.id: package for package in selected_packages}

            def upgrade_command(package_id: str) -> str:
                return winget_command(run_packages[package_id], install)

            set_controls_enabled(False)
            page.set_result("")
            for package_id in run_packages:
                page.set_text(package_id, state_column, self._t("tool_state_waiting"))
            console.setVisible(True)
            self._show_console()
            console.appendPlainText(self._t("winget_std_installing" if install else "winget_updating"))
            runner = winget_updates.WingetUpdateRunner(
                selected_packages, parent=self, install=install, user_note=self._t("winget_user_retry_note"),
            )
            # The next package starts only once this one is in undo.ps1.
            runner.recorded = threading.Semaphore(0)
            self._winget_update_runner = runner
            # What has not run yet, and whether undo.ps1 was lost on the way.
            waiting = dict(run_packages)
            undo_state = {"lost": False, "error": False}

            # A single winget call can legitimately take minutes with only a
            # busy/indeterminate bar to show for it - a ticking elapsed-time
            # counter is concrete evidence it's still alive, not frozen.
            elapsed_timer = QTimer(panel)
            elapsed_state = {"package_id": None, "seconds": 0}
            counts = {"ok": 0, "failed": 0, "hidden": 0, "cancelled": 0}

            def tick_elapsed() -> None:
                pid = elapsed_state["package_id"]
                if pid is None:
                    return
                elapsed_state["seconds"] += 1
                page.set_text(pid, state_column, self._t("winget_elapsed_seconds").format(seconds=elapsed_state["seconds"]))

            elapsed_timer.timeout.connect(tick_elapsed)

            def on_package_started(package_id: str) -> None:
                package = run_packages.get(package_id)
                name = package.name if package is not None else package_id
                # Without this, a slow (or hung) winget call left the panel
                # showing nothing at all until it finished or timed out -
                # easy to mistake for the app having frozen.
                console.appendPlainText(self._t("winget_std_installing_one" if install else "winget_updating_one").format(name=name))
                page.set_text(package_id, state_column, self._t("winget_elapsed_seconds").format(seconds=0))
                elapsed_state["package_id"] = package_id
                elapsed_state["seconds"] = 0
                elapsed_timer.start(1000)

            def on_package_finished(package_id: str, ok: bool, output: str, code=None) -> None:
                try:
                    record_package(package_id, ok, output, code)
                except Exception:
                    # Not on record: the rest must not run.
                    undo_state["error"] = True
                    runner.request_stop()
                    raise
                finally:
                    runner.recorded.release()

            def record_package(package_id: str, ok: bool, output: str, code) -> None:
                waiting.pop(package_id, None)
                package = run_packages.get(package_id)
                name = package.name if package is not None else package_id
                # Recorded before any widget is touched, so a console error
                # can never leave a real update out of the log.
                self._log_panel_action(
                    "_winget", package_id, upgrade_command(package_id),
                    code if isinstance(code, int) else (0 if ok else 1), output,
                    False, risk, True, warning_text,
                )
                # winget has no rollback to the previous version - undo.ps1
                # says so rather than implying the update can be undone. A
                # failed update is listed too: the installer may have run.
                irreversible = f"[{risk}] {self._t('category_winget')}: {name} ({package_id})"
                if not ok:
                    irreversible += " - exit 1"
                self._irreversible_actions.append(irreversible)
                if not self._write_undo_script():
                    undo_state["lost"] = True
                    runner.request_stop()
                elapsed_timer.stop()
                elapsed_state["package_id"] = None
                status = self._t("status_ok") if ok else self._t("status_failed")
                console.appendPlainText(f"[{status}] {name}")
                if output:
                    console.appendPlainText(output)
                last_results[package_id] = ok
                counts["ok" if ok else "failed"] += 1
                if not ok:
                    # winget's own last line is often just "exit code: 1".
                    reason = winget_updates.update_failure_reason(code)
                    text = self._t(f"winget_fail_{reason}") if reason else ""
                    if isinstance(code, int):
                        text += self._t("winget_exit_code_suffix").format(code=winget_updates.format_exit_code(code))
                    if text:
                        console.appendPlainText(f"  → {text.strip()}")
                if ok and not install and package is not None and winget_updates.has_unknown_installed_version(package):
                    # winget cannot read this package's installed version, so
                    # it will offer the same update again on every scan.
                    self.settings.winget_updated_unknown[package_id] = package.available_version
                    self._persist_settings()
                    counts["hidden"] += 1
                if ok:
                    # Successfully updated - it's no longer outdated, so drop
                    # it from the list right away instead of waiting for the
                    # post-batch rescan to quietly remove it later.
                    remove_row(package_id)
                else:
                    # The row stays, marked; its details offer the manual way.
                    page.set_text(package_id, state_column, self._t("winget_row_failed"))
                    show_details()

            def on_package_cancelled(package_id: str, output: str, started: bool) -> None:
                waiting.pop(package_id, None)
                package = run_packages.get(package_id)
                name = package.name if package is not None else package_id
                counts["cancelled"] += 1
                if started:
                    # The installer may have run part-way: recorded like any
                    # attempt, and listed as irreversible in undo.ps1 too.
                    self._log_panel_action(
                        "_winget", package_id, upgrade_command(package_id), 1,
                        "Cancelled by the technician." + (f"\n{output}" if output else ""),
                        False, risk, True, warning_text,
                    )
                    self._irreversible_actions.append(
                        f"[{risk}] {self._t('category_winget')}: {name} ({package_id}) - cancelled"
                    )
                    self._write_undo_script()
                    elapsed_timer.stop()
                    elapsed_state["package_id"] = None
                else:
                    self._log_system_event(
                        "risk_declined", None,
                        "Technician cancelled the winget install run - package not installed." if install
                        else "Technician cancelled the winget update run - package not updated.",
                        risk=risk, warned=True, warning_text=warning_text,
                        subject=f"_winget/{package_id}", decision="declined",
                    )
                console.appendPlainText(f"[{self._t('winget_status_cancelled')}] {name}")
                page.set_text(package_id, state_column, self._t("winget_status_cancelled"))
                if started and output:
                    console.appendPlainText(output)

            def on_all_finished() -> None:
                if any(undo_state.values()) and waiting:
                    self._report_rest_not_run(
                        undo_state["lost"],
                        [f"_winget/{package_id}" for package_id in waiting], [p.name for p in waiting.values()],
                        console.appendPlainText,
                    )
                elif waiting:
                    # Stopped because the window is closing: what never
                    # started goes on record, not silently away.
                    for package_id in waiting:
                        self._log_system_event(
                            "not_run_closing", None,
                            "PortableFix was closing - winget package not started.",
                            subject=f"_winget/{package_id}", decision="skip",
                        )
                cancel_btn.setVisible(False)
                cancel_state["cancelled"] = False
                set_controls_enabled(True)
                # The run used to end on the last package's output with no
                # word that it was over - it read as a queue that had stopped.
                summary_key = "winget_std_summary" if install else "winget_update_summary"
                summary = self._t(summary_key).format(ok=counts["ok"], failed=counts["failed"])
                if counts["cancelled"]:
                    summary += " " + self._t("winget_update_summary_cancelled").format(cancelled=counts["cancelled"])
                if counts["failed"] and not install:
                    summary += " " + self._t("winget_update_summary_failed_hint")
                if counts["hidden"]:
                    summary += " " + self._t("winget_unknown_hidden").format(count=counts["hidden"])
                console.appendPlainText(summary)
                self.statusBar().showMessage(summary)
                # Stays in the page until the next check the technician starts.
                page.set_result(summary)
                # The report of an earlier batch would not show this run.
                self._refresh_report()
                if not self._close_after_restore_point:
                    start_scan()

            runner.package_started.connect(_ignore_deleted(on_package_started))
            runner.package_finished.connect(_ignore_deleted(on_package_finished))
            runner.package_cancelled.connect(_ignore_deleted(on_package_cancelled))
            runner.all_finished.connect(_ignore_deleted(on_all_finished))
            runner.start()

        def on_tab_changed(index: int) -> None:
            if index == standard_tab:
                open_standard_set()
            elif index == ignored_tab:
                show_ignored()
            elif last_scan["packages"] is not None:
                populate(last_scan["packages"])
            else:
                start_scan()

        def refresh_clicked() -> None:
            page.set_result("")
            # What the shown tab lists; a scan would switch to the updates.
            if page.tabs.currentIndex() == updates_tab:
                start_scan()
            else:
                on_tab_changed(page.tabs.currentIndex())

        page.tabs.currentChanged.connect(on_tab_changed)
        page.checked_changed.connect(update_button_state)
        page.current_changed.connect(show_details)
        # The mode can change while another page is shown.
        page.shown.connect(update_button_state)
        refresh_btn.clicked.connect(lambda _checked=False: refresh_clicked())
        update_btn.clicked.connect(lambda _checked=False: start_update())
        cancel_btn.clicked.connect(lambda _checked=False: cancel_update())
        export_action.triggered.connect(lambda _checked=False: export_list())
        import_action.triggered.connect(lambda _checked=False: import_list())
        refresh_tab_texts()
        update_button_state()

        if self.settings.quiet_mode:
            # No automatic scan in quiet mode; Refresh still scans on click.
            set_status(self._t("winget_quiet_mode"), "ok")
        else:
            start_scan()
        return panel

    def _winget_running_targets(self, packages: list) -> list[tuple[str, object, str]]:
        # winget's package name is the program's Add/Remove Programs
        # DisplayName, which is where the install folder/exe are recorded.
        try:
            by_name = {p.name.strip().lower(): p for p in uninstaller.list_installed_programs()}
        except OSError:
            return []
        targets = []
        for package in packages:
            program = by_name.get(str(package.name).strip().lower())
            if program is not None:
                targets.append((package.name, program, f"_winget/{package.id}"))
        return targets

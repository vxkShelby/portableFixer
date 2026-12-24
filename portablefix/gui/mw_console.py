"""Output panel (appending, open/closed, full window, own window) and the
run bar's selection summary."""

import html

from PySide6.QtWidgets import QDialog, QVBoxLayout

from . import style
from ..models import RiskLevel
from .mw_common import _console_severity


class ConsoleMixin:
    """Output panel and the run bar's selection summary."""

    def _selection_summary(self, selected: list[str]) -> str:
        """"Selected: 3 · highest risk ▲ Changes settings · 1 without an undo
        script · 1 need a restart" - the last two only when not zero."""
        if not selected:
            return self._t("shell_sel_none")
        risk_order = [RiskLevel.DESTRUCTIVE, RiskLevel.REQUIRES_REBOOT, RiskLevel.MODERATE, RiskLevel.SAFE]
        actions = [self._find_action(aid)[1] for aid in selected]
        highest = min((action.risk for action in actions), key=risk_order.index)
        no_undo = sum(action.risk != RiskLevel.SAFE and not action.has_undo for action in actions)
        reboot = sum(action.risk == RiskLevel.REQUIRES_REBOOT for action in actions)
        parts = [
            # What a preset, a health fix or a symptom just did (D1), until
            # the technician changes the selection by hand.
            self._selection_note or self._t("shell_sel_count").format(count=len(selected)),
            self._t("shell_sel_risk").format(risk=self._risk_text(highest)),
        ]
        if no_undo:
            parts.append(self._t("shell_sel_no_undo").format(count=no_undo))
        if reboot:
            parts.append(self._t("shell_sel_reboot").format(count=reboot))
        return " · ".join(parts)

    def _update_status_bar(self) -> None:
        """Everything that shows the selection: the run bar's summary and Run
        button, the counts in the navigation, the page header and the group
        headers. (Named for the status bar message this once was; a message
        there is replaced by the next one and is silent for screen readers.)"""
        selected = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
        summary = self._selection_summary(selected)
        self.selection_summary_button.setText(summary)
        self.selection_summary_button.setToolTip(f"{summary}\n{self._t('shell_sel_show_tip')}" if selected else "")
        self.selection_summary_button.setAccessibleName(summary)
        self.selection_summary_button.setAccessibleDescription(self._t("shell_sel_show_tip") if selected else "")
        self.selection_summary_button.setEnabled(bool(selected))
        self._apply_run_button_dry_run_tint()
        self._refresh_module_groups()
        self._refresh_nav_counts()
        self._refresh_page_header()
        for control in (
            self.global_select_none_button, self.save_preset_button, self.save_preset_action, self.show_selected_action,
        ):
            control.setEnabled(bool(selected))
        if selected and self._run_done_text:
            # W5: the last batch's line stays until the selection changes.
            self._run_done_text = ""
        self._sync_run_bar()

    def _sync_run_bar(self) -> None:
        """One state at a time in the run bar: the selection summary, the
        line about the batch that just ended, or the batch that runs now.
        Run and Cancel never show together."""
        busy = self._batch_active or self._preview_runner is not None
        done = bool(self._run_done_text) and not busy
        self.cancel_button.setVisible(busy)
        self.run_button.setVisible(not busy)
        self.progress_label.setVisible(busy)
        self.selection_summary_button.setVisible(not busy and not done)
        self.run_done_label.setText(self._run_done_text)
        self.run_done_label.setVisible(done)
        self.run_summary_button.setVisible(done)
        self.run_report_button.setVisible(done and self._last_report_path is not None)
        self.run_select_failed_button.setVisible(done and any(code != 0 for _, code in self._batch_results))

    def _append_console(self, line: str) -> None:
        """One line into the console, tinted by severity (research-design-
        additions item 7). Escaped - PowerShell tables are full of < and &;
        white-space:pre keeps their column padding."""
        color = self._console_colors.get(_console_severity(line))
        if color is None:
            self.console.appendPlainText(line)
        else:
            self.console.appendHtml(f'<span style="color:{color}; white-space:pre">{html.escape(line)}</span>')
        if self._console_collapsed and not self._console_unread:
            self._console_unread = True
            self._refresh_output_button()

    def _refresh_output_button(self) -> None:
        """The run bar's "Output" button says whether the panel is open and
        carries a dot while it is closed and has lines nobody has seen."""
        is_open = not self._console_collapsed
        text = f"{self._t('shell_output')} {'▾' if is_open else '▴'}"
        self.console_collapse_button.setText(text + (" •" if self._console_unread else ""))
        tip = self._t("console_collapse" if is_open else "console_expand")
        self.console_collapse_button.setToolTip(tip)
        self.console_collapse_button.setAccessibleName(
            f"{tip}, {self._t('shell_output_unread')}" if self._console_unread else tip
        )

    def _on_console_collapse_toggled(self) -> None:
        """Close the output panel, or bring it back - closed it takes no
        height at all, the splitter hands the space to the page."""
        if self._console_window is not None:
            # In its own window: bring that to the front instead.
            self._on_console_popout_clicked()
            return
        if self._console_fullscreen:
            self._on_console_fullscreen_toggled()
        self._set_console_collapsed(not self._console_collapsed)

    def _set_console_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._console_collapsed:
            return
        self._console_collapsed = collapsed
        if collapsed:
            self._console_expanded_sizes = self._main_splitter.sizes()
            self._console_panel.setVisible(False)
        else:
            self._console_unread = False
            self._console_panel.setVisible(True)
            sizes = self._console_expanded_sizes
            if not sizes or not sizes[1] or sum(sizes) <= 0:
                # Never seen open (it starts closed) or measured before the
                # window had a size: the 3:1 split of the stretch factors.
                total = sum(self._main_splitter.sizes()) or 4
                sizes = [total * 3 // 4, total - total * 3 // 4]
            self._main_splitter.setSizes(sizes)
        self.console.setHidden(collapsed)
        self._refresh_output_button()

    def _show_console(self) -> None:
        """Opens a closed output panel (a batch or a row preview is about to
        write into it); one in its own window is already visible."""
        if self._console_window is None and self._console_collapsed:
            self._on_console_collapse_toggled()

    def _refill_console(self, text: str) -> None:
        """Puts saved console text back line by line, so every line gets its
        severity colour of the current theme again (G21: a plain-text copy
        dropped the colours; a theme switch kept the old theme's)."""
        unread = self._console_unread
        self.console.clear()
        for line in text.splitlines():
            self._append_console(line)
        bar = self.console.verticalScrollBar()
        bar.setValue(bar.maximum())
        # Lines put back are not new lines.
        self._console_unread = unread
        self._refresh_output_button()

    def _on_console_fullscreen_toggled(self) -> None:
        if self._console_window is not None:
            # G9: in its own window, the main window has no console to
            # enlarge - going full window would only hide the page.
            self.console_fullscreen_button.setChecked(False)
            return
        self._show_console()
        if self._console_fullscreen:
            sizes = self._console_splitter_sizes or [3, 1]
            self._main_splitter.setSizes(sizes)
        else:
            self._console_splitter_sizes = self._main_splitter.sizes()
            total = sum(self._console_splitter_sizes) or 1
            self._main_splitter.setSizes([0, total])
        self._console_fullscreen = not self._console_fullscreen
        self.console_fullscreen_button.setChecked(self._console_fullscreen)

    def _console_window_title(self) -> str:
        title = self._t("console_popout_title")
        # Live mode is said wherever output of a live run can be read.
        return title if self.settings.dry_run else f"{title} - {self._t('shell_live_tag')}"

    def _on_console_popout_clicked(self) -> None:
        if self._console_window is not None:
            self._console_window.raise_()
            self._console_window.activateWindow()
            return
        self._show_console()
        if self._console_fullscreen:
            self._on_console_fullscreen_toggled()
        window = QDialog(self)
        window.setWindowTitle(self._console_window_title())
        window.setStyleSheet(style.stylesheet())
        window.resize(700, 400)
        window.setModal(False)
        layout = QVBoxLayout(window)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.addWidget(self.console)
        window.finished.connect(lambda _result=0: self._reattach_console())
        self._console_window = window
        # G9: nothing is left in the panel - it gives its height to the page.
        self._console_popout_sizes = self._main_splitter.sizes()
        self._console_panel.setVisible(False)
        self.console_fullscreen_button.setEnabled(False)
        window.show()

    def _reattach_console(self) -> None:
        if self._console_window is None:
            return
        self._console_container_layout.addWidget(self.console)
        self._console_window.deleteLater()  # G2-11: one hidden dialog per pop-out otherwise
        self._console_window = None
        self._console_panel.setVisible(True)
        self._main_splitter.setSizes(self._console_popout_sizes)
        self.console_fullscreen_button.setEnabled(True)

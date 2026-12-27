import dataclasses
import html
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics, QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QLabel,
    QWidget,
)

from . import confirm_dialog, job_forms, style
from .batch_review import BatchReview, BatchReviewDialog, ReviewDecision, build_review
from .flow_layout import FlowLayout
from .items_dialog import ItemsDialog
from .mw_common import (
    CONSOLE_MAX_LINES,
    CUSTOM_PRESET_PREFIX,
    DASHBOARD_SYMPTOM_CHIPS,
    HISTORY_MAX_ROWS,
    _CONSOLE_ERROR_RE,
    _CONSOLE_NO_ERROR_RE,
    _CONSOLE_SUCCESS_RE,
    _CONSOLE_WARNING_RE,
    _UPDATE_PHASE_KEYS,
    _console_severity,
    _RowToolButton,
    _elapsed_text,
    _ignore_deleted,
    _thread_running,
    fit_lines,
    plain_tooltip,
)
from .mw_console import ConsoleMixin
from .mw_layout import TOOL_CATEGORIES, LayoutMixin
from .mw_settings import SettingsMixin
from .mw_reports import ReportsMixin
from .mw_winget import WingetPanelMixin
from .mw_uninstaller import UninstallerPanelMixin
from .mw_dashboard import DashboardMixin
from .mw_updates import UpdatesMixin
from .mw_sysinfo import SysinfoMixin
from .. import action_service, batch_resume, diagnostics, disk_health, elevation, handoff, health, hive_backup, history, i18n, intake, ops, panel_safety, paths, pfjson, preflight, report, restore_point, rust_engine, session_end, snapshot, symptoms, sysinfo, target_user, undo, uninstall_plan, uninstaller, update_swap, updater, winget_updates
from .. import items as items_mod
from ..audit_log import append_entry, make_entry
from ..executor import CANCELLED_EXIT_CODE, POWERSHELL_NOT_FOUND_EXIT_CODE, TIMEOUT_EXIT_CODE, ActionRunner
from ..models import ActionDef, ModuleCategory, ModuleDef, RiskLevel
from ..integrity import format_mismatches
from ..module_engine import load_catalog
from ..settings import (
    MAX_CUSTOM_PRESETS,
    MAX_PRESET_NAME_LENGTH,
    MAX_TECHNICIAN_NAME_LENGTH,
    PRESETS,
    Settings,
    save_settings,
)
from ..version import APP_VERSION

# Lines of a card's preview output shown in its result box (the console
# keeps all of them).
PREVIEW_MAX_LINES = 30

# The codes are there for Windows in other languages than English.
_OUTPUT_HINTS = (
    ("failure_hint_denied", ("access is denied",)),
    ("failure_hint_in_use", ("being used by another process", "0x80070020")),
    ("failure_hint_network", (
        "remote name could not be resolved", "no such host is known", "unable to connect to the remote server",
        "0x80072ee7", "0x80072ee2", "0x80072efd",
    )),
)


def _failure_hint(exit_code: int, output_lines: list[str]) -> str:
    """i18n key of the next step for a failed action (batch summary)."""
    if exit_code == TIMEOUT_EXIT_CODE:
        return "failure_hint_timeout"
    if exit_code == CANCELLED_EXIT_CODE:
        return "failure_hint_cancelled"
    if exit_code == POWERSHELL_NOT_FOUND_EXIT_CODE:
        return "failure_hint_powershell"
    if exit_code in (3010, 1641):  # ERROR_SUCCESS_REBOOT_REQUIRED / _INITIATED
        return "failure_hint_reboot"
    output = "\n".join(output_lines).lower()
    for key, markers in _OUTPUT_HINTS:
        if any(marker in output for marker in markers):
            return key
    return "failure_hint_generic"


try:
    # Qt 6.8+ (requirements.txt pins 6.8.3). Older Qt has neither name:
    # announcements are then a silent no-op - the status bar text stays readable.
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
except ImportError:  # pragma: no cover - depends on the installed PySide6
    QAccessible = QAccessibleAnnouncementEvent = None


def _announce_to_screen_reader(widget: QWidget, text: str) -> None:
    # QStatusBar.showMessage() is silent for Narrator/NVDA - batch progress
    # and the final outcome would only reach sighted users otherwise
    # (research-accessibility.md Finding 4).
    if QAccessibleAnnouncementEvent is None or not text:
        return
    QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


# Waits closeEvent gives the quick one-shot runners: PowerShell-backed
# sysinfo checks run subprocess.run(timeout=10) plus process start, the
# update check's urlopen(timeout=5) does not cover DNS, and the speed test
# is two 20 s socket timeouts plus a ping.
QUICK_RUNNER_WAIT_MS = 5_000
SUBPROCESS_RUNNER_WAIT_MS = 15_000
SPEED_TEST_WAIT_MS = 45_000

# Runners a closing window could not wait out: re-parented away from it so
# its destruction cannot take a live QThread down with it (qFatal), and
# referenced here until they finish.
_ORPHANED_RUNNERS: list = []
# Held from the hidden close until the process exits (G2-9): a new start
# that finds the single-instance lock taken waits instead of "already running".
CLOSING_MUTEX_NAME = "Global\\PortableFix_Closing_Mutex"


def _orphan_if_running(runner) -> None:
    if not _thread_running(runner):
        return
    runner.setParent(None)
    _ORPHANED_RUNNERS.append(runner)
    runner.finished.connect(lambda r=runner: r in _ORPHANED_RUNNERS and _ORPHANED_RUNNERS.remove(r))


class _DiskHealthProbeRunner(QThread):
    """The G13 disk health probe off the GUI thread: it launches PowerShell
    and may take up to disk_health.PROBE_TIMEOUT_SEC on a dying disk.

    The verdicts go into a plain list owned by the caller rather than a
    signal argument or an attribute: the caller reads them after the thread
    has finished, when this object may already be deleteLater'd."""

    def __init__(self, probe, results: list, parent=None):
        super().__init__(parent)
        self._probe = probe
        self._results = results
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        try:
            verdicts = self._probe()
        except Exception:  # noqa: BLE001 - any probe failure means "unknown"
            verdicts = None
        self._results.append(verdicts)


class _CheckRunner(QThread):
    """Research G09: the state checks of one category, one after another,
    off the GUI thread. stop() kills the PowerShell running now."""

    state_ready = Signal(str, str)

    def __init__(self, jobs: list, target, parent=None):
        super().__init__(parent)
        self._jobs = jobs
        self._target = target
        self._holder: list = []
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        for action_id, action in self._jobs:
            if self.isInterruptionRequested():
                break
            self._holder = []
            try:
                state = action_service.check_state(action, self._target, self._holder)
            except Exception:  # noqa: BLE001 - a failed check just means "unknown"
                state = "UNKNOWN"
            if self.isInterruptionRequested():
                break
            self.state_ready.emit(action_id, state)

    def stop(self) -> None:
        self.requestInterruption()
        for run in list(self._holder):
            run.cancel()


class MainWindow(
    ConsoleMixin,
    LayoutMixin,
    SettingsMixin,
    ReportsMixin,
    WingetPanelMixin,
    UninstallerPanelMixin,
    DashboardMixin,
    UpdatesMixin,
    SysinfoMixin,
    QMainWindow,
):
    # Emitted from diagnostics' excepthook (main.py wires it): a signal is
    # queued to the GUI thread whichever thread the exception came from.
    internal_error = Signal()
    # "This PC" starts closed on a screen narrower than this (S9).
    NARROW_SCREEN_WIDTH = 1440

    def __init__(
        self,
        assets_dir: Path,
        state_dir: Path,
        settings: Settings,
        is_admin: bool,
        run_id: str,
        parent=None,
        target: "target_user.TargetUser | None" = None,
    ):
        super().__init__(parent)
        self.assets_dir = assets_dir
        self.state_dir = state_dir
        # main.py sets it when the background integrity check is done.
        self.integrity_mismatches: list | None = None
        self.internal_error.connect(self._on_internal_error)
        self._open_log_button: QPushButton | None = None
        self._internal_error_shown = False
        self.settings = settings
        self.is_admin = is_admin
        self.run_id = run_id
        # Whose hive per-user settings go to (research G25) - detected once:
        # who is signed in does not change under a running batch, and a
        # sign-out is caught by the commands themselves (hive not loaded).
        self.target_user = target if target is not None else target_user.detect()
        # main.py hands over the raw USB dir as assets_dir and the writable
        # dir as state_dir - they only differ when resolve_writable_base_dir
        # fell back to %TEMP% on the client machine, which the report must
        # then say (research-reporting.md F4).
        self._storage_fallback = Path(state_dir) != Path(assets_dir)
        self.modules, module_load_errors = load_catalog(assets_dir, settings.allow_modified_modules)
        self._action_index: dict[str, tuple[ModuleDef, ActionDef]] = {}
        self._bulk_selecting = False
        # One group for the window's life: a language toggle rebuilds its
        # buttons (Qt drops the deleted ones), not the group.
        self._preset_button_group = QButtonGroup(self)
        self._preset_button_group.setExclusive(True)
        # Research G27: client complaint -> the symptoms to suggest. A broken
        # entry is skipped and reported with the module errors.
        self._symptoms, symptom_errors = symptoms.load(
            Path(assets_dir) / "Modules" / symptoms.SYMPTOMS_FILE,
            {a.id: a for m in self.modules for a in m.actions},
        )
        module_load_errors = module_load_errors + symptom_errors
        if module_load_errors or not self.modules:
            # The boxes below inherit the window's sheet, which _build_ui
            # only sets later (no app-wide sheet since review G10).
            style.set_theme(self.settings.theme)
            self.setStyleSheet(style.stylesheet())
        if module_load_errors:
            confirm_dialog.notify(
                self,
                self._t("app_title"),
                # Capped: a fully blocked catalog (research G32) also breaks
                # every symptom entry - one line each outgrew the screen.
                self._t("module_load_warning") + "\n"
                + format_mismatches(module_load_errors, self._t("load_errors_more")),
                language=self.settings.language, warning=True,
            )
        elif not self.modules:
            confirm_dialog.notify(self, self._t("app_title"), self._t("no_modules_warning"), language=self.settings.language, warning=True)
        self._action_checkboxes: dict[str, QCheckBox] = {}
        self._action_rows: dict[str, QWidget] = {}
        # Module groups the technician (or a recommended fix) opened: kept
        # across the window rebuild of a language switch.
        self._expanded_modules: set[str] = set()
        self._module_groups: dict = {}
        self._action_status_labels: dict[str, QLabel] = {}
        self._action_detail_toggles: dict[str, QToolButton] = {}
        self._action_detail_panels: dict[str, QWidget] = {}
        self._action_start_times: dict[str, float] = {}
        # action_id -> seconds it took in the current batch (summary rows).
        self._action_durations: dict[str, float] = {}
        # Ticks the "RUNNING (12s)" text of the action running now - created
        # here, not in _build_ui, so a language toggle doesn't stack timers.
        self._action_tick_timer = QTimer(self)
        self._action_tick_timer.setInterval(1000)
        self._action_tick_timer.timeout.connect(self._on_action_tick)
        # A card's one-shot Preview run (research-design-additions item 6).
        self._preview_runner: ActionRunner | None = None
        self._preview_buttons: dict[str, QPushButton] = {}
        self._preview_box: confirm_dialog.NoticeDialog | None = None
        self._queue_total = 0
        self._queue: list[str] = []
        self._runner: ActionRunner | None = None
        self._restore_point_attempted = False
        self._pending_restore_point_runner: restore_point.RestorePointRunner | None = None
        # A panel's own restore point (uninstaller, leftover cleanup, winget -
        # G01) is kept apart from the batch's: overwriting one attribute
        # with the other lost track of a running Checkpoint-Computer, so
        # close waited for the wrong thread.
        self._pending_panel_restore_point_runner: restore_point.RestorePointRunner | None = None
        # Full registry hive backup (research G24): asked for on the review
        # screen, made once per batch right before its first DESTRUCTIVE
        # action; every folder made this session is named in undo.ps1.
        self._hive_backup_requested = False
        self._hive_backup_attempted = False
        # What became of each in this batch, for pfx.exe: "declined" (not made),
        # "done", or "declined_confirmed" - it failed, and the technician
        # confirmed going on without it.
        self._backup_states = {"restore_point": "declined", "hive_backup": "declined"}
        self._pending_hive_backup_runner: hive_backup.HiveBackupRunner | None = None
        # Disk health probes (G13) still running - a cancelled one is left to
        # finish on its own (PowerShell times out), and closeEvent waits for it.
        self._disk_health_runners: list[_DiskHealthProbeRunner] = []
        self._hive_backups: list[Path] = []
        self._report_runner: report.ReportRunner | None = None
        # A batch-end report of this run was written by this window - the
        # forms and the timer, changed afterwards, rewrite it (G20).
        self._report_written = False
        # Such a change came while a report was being written: that report
        # may have read the audit log before it, so one more rewrite follows.
        self._report_refresh_pending = False
        self._batch_active = False
        # DRY-RUN as it was when the running batch started: the mode switch is
        # locked for the batch, and every batch-engine decision reads this.
        self._batch_dry_run = settings.dry_run
        self._snapshot_before: dict = {}
        self._snapshot_after: dict = {}
        self._undo_steps: list[str] = []
        # action_id -> the state file its running `ops:` command (research
        # G10) captures the previous state into; undo is generated from it.
        self._ops_state_paths: dict[str, Path] = {}
        # action_id -> the item ids the technician picked for a per-item
        # action (research G05) in the running batch.
        self._selected_items: dict[str, list[str]] = {}
        # Research G09: action_id -> APPLIED / NOT_APPLIED / UNKNOWN from the
        # last state check this session, the chips showing them, and the
        # background checks still to run.
        self._check_results: dict[str, str] = {}
        self._action_check_chips: dict[str, QLabel] = {}
        self._check_pending: set[str] = set()
        self._check_queue: list[str] = []
        self._check_runner: "_CheckRunner | None" = None
        # Non-SAFE changes that ran for real but have no undo_command -
        # listed in undo.ps1 so it never implies everything was reversible.
        self._irreversible_actions: list[str] = []
        self._batch_results: list[tuple[str, int]] = []
        self._failure_hints: dict[str, str] = {}
        # action_id -> the warning text the technician accepted for it on
        # the batch review screen (research G12); _dispatch_action asks
        # nothing more for these and quotes the text in the audit entry.
        self._reviewed_warnings: dict[str, str] = {}
        # Research G02: finding id -> the latest finding this session (a
        # later "ok" replaces an earlier problem); the dashboard's health
        # areas and the recommended fixes come from these.
        self._findings: dict[str, dict] = {}
        # Actions that ran for real and succeeded since a check last named
        # them as a fix: the Overview then asks for a new analysis.
        self._fixes_run: set[str] = set()
        self._summary_dialog: QDialog | None = None
        self._undo_dialog: QDialog | None = None
        self._closed = False
        # Per-run job details for the report header. Kept on self (not in a
        # widget) so a language toggle's full UI rebuild doesn't lose them;
        # the technician name lives in settings since it rarely changes.
        self._job_client = ""
        self._job_note = ""
        # When the running batch (or its part since a restart report)
        # started - its duration is logged at the end for the report's work
        # time (research G20).
        self._batch_started_at: float | None = None
        # action_id -> typical seconds from past reports (progress ETA).
        self._eta_history: dict[str, float] = {}
        # How many audit/report writes failed (USB full or pulled) - the
        # persistent banner counts them.
        self._write_failures = 0
        self._tray_icon: QSystemTrayIcon | None = None
        self._cancel_requested = False
        # The batch's action shown beside the progress bar.
        self._current_action_id = ""
        self._close_after_restore_point = False
        self._close_waiting_for = None  # the runner whose finished retries close()
        self._pending_update_info = None
        self._update_check_runner = None
        self._update_download_runner = None
        self._update_download_dir: Path | None = None
        self._update_stage_runner = None
        self._update_launch_runner = None
        # Handoff package with Windows diagnostics (G19) - minutes of
        # msinfo32/dxdiag, so it runs off the GUI thread; one at a time.
        self._handoff_runner: handoff.HandoffRunner | None = None
        # True from the download until the updater's handshake has ended;
        # _update_phase says which step runs (the banner text after a
        # language toggle) and _update_progress what the bar last showed.
        self._update_in_progress = False
        self._update_phase: str | None = None
        self._update_progress = (0, 0)
        # Verified and still on disk - a retry after a refusal or a failed
        # hand-off installs it without downloading again.
        self._staged_update = None
        # The updater has proven it is running and is waiting for this
        # process to exit: the close must neither ask nor linger.
        self._closing_for_update = False
        self._cpu_load_sampler = sysinfo.CpuLoadSampler()
        self._static_info_runner = None
        self._ping_runner = None
        self._vpn_runner = None
        self._speed_test_runner = None
        self._hw_sensor_runner = None
        self._winget_scan_runner = None
        self._winget_update_runner = None
        self._uninstall_runner = None
        self._ping_busy = False
        self._vpn_busy = False
        self._speed_test_busy = False
        self._hw_sensor_busy = False
        self._sysinfo_timer = None
        self._hw_sensor_timer = None
        self._ping_timer = None
        self._vpn_timer = None
        # Quiet mode (G33) and the minimized window both stop polling; see
        # _apply_polling_state. The status-bar indicator lives on the
        # QMainWindow's status bar, which survives _build_ui rebuilds, so it
        # is created once and only retranslated afterwards.
        self._window_minimized = False
        self._manual_update_check = False
        self._quiet_status_label: QLabel | None = None
        # The winget panel's hooks, rebound on every _build_ui: the first
        # re-applies its auto-check timer (quiet mode and a minimized window
        # both stop it), the second runs after a quiet-mode toggle.
        self._winget_apply_auto_check = None
        self._winget_on_quiet_mode_changed = None
        # Set when quiet mode skipped the update check at start, so leaving
        # quiet mode runs it - loud mode has no button for it.
        self._startup_update_check_skipped = False
        self._undo_script_path: Path | None = None
        # False once a step came from a file nothing vouches for (the resume
        # file, the state file of an ops action).
        self._undo_steps_verified = True
        # (len(_undo_steps), len(_irreversible_actions), len(_hive_backups))
        # last written to undo.ps1 - the lists only ever grow, so the lengths
        # identify it.
        self._undo_written_state: tuple[int, int, int] | None = None
        # undo.ps1 could not be written in this batch - from then on nothing
        # more in it may change the system.
        self._undo_lost = False
        # Batches across a restart (research G03). The PC stays awake while a
        # batch runs; tests swap in a recording KeepAwake.
        self._keep_awake = batch_resume.KeepAwake()
        # restarts_pc actions of this batch whose report + undo.ps1 were
        # already written before they run.
        self._pre_restart_prepared: set[str] = set()
        # The action the resume file was saved for in this batch ("" = none).
        self._resume_saved_for = ""
        # The batch stopped for a restart_before_next action: after the
        # report, tell the technician to restart and start PortableFix again.
        self._restart_needed_after = ""
        # A restarts_pc action succeeded - Windows is going down, so the
        # report written just before it is the final one (a rewrite now could
        # be cut off half-way and leave no report at all).
        self._restart_report_path: Path | None = None
        self._restarting = False
        # The saved batch being continued (resume_batch), until it starts.
        self._resuming: batch_resume.PendingBatch | None = None
        # i18n key of the review note when resume_batch switched DRY-RUN.
        self._resume_mode_note = ""
        # What a preset, a health fix or a symptom just did to the selection
        # (the run bar says it until the selection changes by hand), and the
        # selection a lit preset made (D1: replacing anything else asks first).
        self._selection_note = ""
        self._lit_preset_selection: frozenset | None = None
        # W5: the run bar's line about the batch that just ended, and its report.
        self._run_done_text = ""
        self._last_report_path: Path | None = None
        # The Overview header's "host · Windows · RAM", once sysinfo has it.
        self._pc_facts = ""
        self._preview_label = ""
        self._build_ui()
        # Sized from the screen once, here - not in _build_ui, which a
        # language toggle reruns (it re-sized a maximised window). On the
        # 1366 x 768 / 125 %-scaled laptops this tool is run on, main.py
        # shows the window maximised instead.
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        if available is not None and available.width() > 0:
            self.resize(min(1200, int(available.width() * 0.95)), min(760, int(available.height() * 0.92)))
            self.prefer_maximized = available.width() < 1400 or available.height() < 850
            if available.width() < self.NARROW_SCREEN_WIDTH:
                # "This PC" starts closed where the page needs the width; the
                # technician's own choice (a click) is still remembered.
                self._set_sysinfo_open(False)
        else:
            self.resize(1200, 760)
            self.prefer_maximized = False
        # Quiet mode: no GitHub request at start; the sysinfo panel has a
        # button for an explicit check instead.
        if self.settings.quiet_mode:
            self._startup_update_check_skipped = True
        else:
            self._start_update_check()
        self._start_sysinfo_polling()
        # Bound to self (the window), not any widget rebuilt by _build_ui -
        # created once here rather than inside _build_ui, which reruns on
        # every language toggle and would otherwise stack up a fresh
        # duplicate QShortcut (each one firing) on every toggle.
        self._select_all_shortcut = QShortcut(QKeySequence("Ctrl+A"), self)
        self._select_all_shortcut.activated.connect(self._on_select_all_shortcut)
        self._run_shortcut = QShortcut(QKeySequence("F5"), self)
        self._run_shortcut.activated.connect(self._on_run_shortcut)
        self._extra_shortcuts = []
        for keys, handler in (
            ("Ctrl+F", self._on_search_shortcut),
            ("Ctrl+S", self._on_save_preset_clicked),
            ("Ctrl+J", self._open_job_dialog),
            # G17: the language button is disabled mid-batch; so is this.
            ("Ctrl+L", lambda: None if self._batch_active else self._on_toggle_language()),
            ("F1", self._show_shortcuts_help),
            ("F6", lambda: self._focus_next_region(1)),
            ("Shift+F6", lambda: self._focus_next_region(-1)),
        ):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(handler)
            self._extra_shortcuts.append(shortcut)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is getattr(self, "search_box", None)
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and self.search_box.text()
        ):
            # Back to the page the search was started from (_on_search_changed).
            self.search_box.clear()
            return True
        if watched is getattr(self, "_nav_viewport", None) and event.type() == QEvent.Type.Resize:
            self._fit_navigation()
        return super().eventFilter(watched, event)

    def _on_search_shortcut(self) -> None:
        self.search_box.setFocus()
        self.search_box.selectAll()

    def _focus_next_region(self, step: int) -> None:
        """F6 / Shift+F6: navigation (find box first), page, run bar, This
        PC, output. A region with nothing to focus (closed) is skipped."""
        scroll = self._action_scroll
        regions = (
            (self.search_box.parentWidget(),),
            (scroll.widget(), scroll),
            (self.run_bar,),
            (self._sysinfo_panel,),
            (self.console, self._console_panel),
        )
        focused = self.focusWidget()
        current = -1 if step > 0 else 0  # nothing focused: start at the first (or last) region
        for index, region in enumerate(regions):
            if focused is not None and any(w is focused or w.isAncestorOf(focused) for w in region):
                current = index
        for offset in range(1, len(regions) + 1):
            for root in regions[(current + step * offset) % len(regions)]:
                for widget in (root, *root.findChildren(QWidget)):
                    if (
                        widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget.isEnabled()
                        and widget.isVisibleTo(self) and widget.window() is self
                    ):
                        widget.setFocus(Qt.FocusReason.TabFocusReason)
                        if scroll.widget().isAncestorOf(widget):
                            scroll.ensureWidgetVisible(widget)
                        return

    def _show_shortcuts_help(self) -> None:
        # The list lives in Settings > Help; F1 opens it there.
        self._open_settings_dialog("help")

    def _on_select_all_shortcut(self) -> None:
        # Qt.WindowShortcut fires regardless of which child widget has focus,
        # so without this guard, Ctrl+A while typing in the search box (or
        # any text field) would select every action instead of the text.
        focused = QApplication.focusWidget()
        if isinstance(focused, (QLineEdit, QPlainTextEdit)):
            return
        # G17: only from the navigation or an action row - with focus in, say,
        # the uninstaller's program list it ticked every DESTRUCTIVE action.
        rows = self._action_rows.values()
        if focused not in (None, self, self.category_list) and not any(row.isAncestorOf(focused) for row in rows):
            self.statusBar().showMessage(self._t("select_all_shortcut_refused"), 5000)  # G2-6: not silent
            return
        # D4: the page in view only. On "All actions" that is the whole
        # catalog, irreversible actions included, so there it needs a search
        # or a risk filter to narrow it first.
        if self._current_category() == ModuleCategory.ALL and not self._filtering():
            text = self._t("shell_select_all_refused")
            self.statusBar().showMessage(text, 8000)
            _announce_to_screen_reader(self, text)
            return
        self._select_shown("all")

    def _on_run_shortcut(self) -> None:
        # run_button.setEnabled(False) during a batch stops a stray mouse
        # click from re-entering run_selected_actions, but a keyboard
        # shortcut bypasses disabled-widget protection entirely - guard here.
        if self._batch_active or self._update_in_progress:
            return
        self.run_selected_actions()

    def _confirm_close_during_batch(self) -> bool:
        return confirm_dialog.ask(
            self, self._t("app_title"), self._t("confirm_close_during_batch"), self._t("confirm_close_verb"),
            # Not "Cancel" - next to a running batch that reads as stopping it.
            cancel_text=self._t("confirm_close_keep_running"), language=self.settings.language,
        )

    def nativeEvent(self, event_type, message):
        if session_end.is_restart_manager_query(event_type, message) and (
            self._batch_active or any(map(_thread_running, (
                self._winget_update_runner, self._uninstall_runner, self._pending_panel_restore_point_runner,
            )))
        ):
            # Closing now would drop the rest of the run: refuse.
            return True, 0
        return False, 0

    def closeEvent(self, event) -> None:
        queued = sum(
            getattr(runner, "queued", 0) for runner in (self._winget_update_runner, self._uninstall_runner)
            if _thread_running(runner)
        )
        if queued and not (self._close_after_restore_point or self._closing_for_update) and not confirm_dialog.ask(
            self, self._t("app_title"), self._t("confirm_close_skips_queued").format(count=queued),
            self._t("confirm_close_verb"), cancel_text=self._t("confirm_close_keep_running"),
            language=self.settings.language,
        ):
            event.ignore()
            return
        rp_runner = self._pending_restore_point_runner
        waiting_key = "closing_waiting_restore_point"
        if not _thread_running(rp_runner) and _thread_running(self._pending_panel_restore_point_runner):
            rp_runner = self._pending_panel_restore_point_runner
        if not _thread_running(rp_runner) and _thread_running(self._pending_hive_backup_runner):
            # `reg save` of two hives can't be interrupted either and can take
            # minutes on a slow stick - same non-blocking close.
            rp_runner = self._pending_hive_backup_runner
            waiting_key = "closing_waiting_hive_backup"
        if not _thread_running(rp_runner) and _thread_running(self._winget_update_runner):
            # A winget call can run for minutes (its timeout is 5 min); the
            # uninstaller waits for the technician's clicks with no timeout
            # at all - a blocking wait here froze the window for that long.
            rp_runner = self._winget_update_runner
            waiting_key = "closing_waiting_winget"
            rp_runner.request_stop()
        if not _thread_running(rp_runner) and _thread_running(self._uninstall_runner):
            rp_runner = self._uninstall_runner
            waiting_key = "closing_waiting_uninstall"
            rp_runner.requestInterruption()
        if rp_runner is not None and _thread_running(rp_runner):
            # Checkpoint-Computer can take minutes and can't be interrupted.
            # Blocking in closeEvent froze the window ("Not Responding" -
            # an invitation to kill it from Task Manager before the throttle
            # registry value is restored), and the restore point's result
            # then dispatched the action it was guarding with no window
            # left. Instead: cancel the batch, show why we're still here,
            # and close for real once the restore point has finished.
            if not self._close_after_restore_point:
                if self._batch_active and not self._closing_for_update:
                    if not self._confirm_close_during_batch():
                        event.ignore()
                        return
                self._close_after_restore_point = True
                self._cancel_requested = True
                self._queue = []
                self.cancel_button.setEnabled(False)
                self.run_button.setEnabled(False)
                if rp_runner is self._pending_restore_point_runner:
                    # G7: the batch's checkpoint is killable - don't wait up to 120 s.
                    rp_runner.request_cancel()
            if rp_runner is not self._close_waiting_for:
                # G18: a second pass may wait on another runner (a winget
                # update after the restore point) - its finish must retry too.
                self._close_waiting_for = rp_runner
                rp_runner.finished.connect(self.close)
                self.statusBar().showMessage(self._t(waiting_key))
            event.ignore()
            return
        if self._batch_active and not self._close_after_restore_point and not self._closing_for_update:
            if not self._confirm_close_during_batch():
                event.ignore()
                return
        # ponytail: plain-Python flag (safe even if a delayed cross-thread
        # callback fires after the C++ widgets are gone) so async batch-completion
        # handlers know not to touch self.run_button once the window is closing.
        self._closed = True
        # G6: the waits below can block for a minute (a winget scan) - gone
        # from the screen now beats a frozen "Not responding" window.
        self.hide()
        if sys.platform == "win32":
            # Never closed: the OS frees it when this process exits.
            self._closing_mutex = update_swap.create_mutex(CLOSING_MUTEX_NAME)[0]
        # Anything still finishing asynchronously (a restore point result, a
        # runner's final signal) must not start new work once we're closing.
        self._cancel_requested = True
        if self._console_window is not None:
            self._console_window.close()
        if self._sysinfo_timer is not None:
            self._sysinfo_timer.stop()
        if self._hw_sensor_timer is not None:
            self._hw_sensor_timer.stop()
        if self._ping_timer is not None:
            self._ping_timer.stop()
        if self._vpn_timer is not None:
            self._vpn_timer.stop()
        self._action_tick_timer.stop()
        # Ask anything still actively running to stop before we wait on it -
        # otherwise the wait below just burns its whole timeout doing nothing.
        self._queue = []
        if self._runner is not None:
            self._runner.cancel()
        if self._preview_runner is not None:
            try:
                self._preview_runner.cancel()
            except RuntimeError:
                pass
        if self._preview_box is not None:
            self._preview_box.close()
        self._check_queue = []
        if self._check_runner is not None:
            try:
                self._check_runner.stop()
            except RuntimeError:
                pass
        if self._winget_update_runner is not None:
            self._winget_update_runner.request_stop()
        # A read-only scan is simply ended (G6), not waited out.
        if _thread_running(self._winget_scan_runner):
            self._winget_scan_runner.request_cancel()
        if self._uninstall_runner is not None:
            try:
                self._uninstall_runner.requestInterruption()
            except RuntimeError:
                pass
        update_runners = [
            runner for runner in (
                self._update_download_runner, self._update_stage_runner, self._update_launch_runner,
                self._handoff_runner,
                # Stops between programs once interrupted, but the uninstaller
                # already running cannot be cut short - and an interactive one
                # has no timeout (research G15): it waits for the technician's
                # clicks, so a capped wait could destroy the live QThread.
                self._uninstall_runner,
            )
            if runner is not None
        ]
        for runner in update_runners:
            try:
                runner.requestInterruption()
            except RuntimeError:
                pass
        # Destroying self while a runner's native thread is still mid-flight
        # is a use-after-free risk - wait for each to actually finish first.
        # A one-shot runner may already be auto-deleted by Qt once its thread
        # ended; that RuntimeError just means there's nothing left to wait for.
        # The speed test can't be cancelled mid-flight (one blocking,
        # uninterruptible network call), so its wait must cover its real
        # worst-case duration - a short timeout here would let closeEvent
        # proceed while that QThread is still alive, which is the exact crash
        # this loop exists to prevent.
        quick_runners = (
            (self._static_info_runner, SUBPROCESS_RUNNER_WAIT_MS),
            (self._hw_sensor_runner, QUICK_RUNNER_WAIT_MS),
            (self._ping_runner, QUICK_RUNNER_WAIT_MS),
            (self._vpn_runner, SUBPROCESS_RUNNER_WAIT_MS),
            (self._runner, QUICK_RUNNER_WAIT_MS),
            (self._preview_runner, QUICK_RUNNER_WAIT_MS),
            (self._update_check_runner, SUBPROCESS_RUNNER_WAIT_MS),
        )
        slow_runners = (
            (self._speed_test_runner, SPEED_TEST_WAIT_MS),
            # A state check (G09) was just killed; its pipe drains at once.
            (self._check_runner, 15_000),
            # Checkpoint-Computer can legitimately run for minutes (VSS on a
            # slow disk); a 5s wait let closeEvent destroy the still-running
            # QThread, aborting the process before create_restore_point could
            # put the 24h throttle registry value back.
            (self._pending_restore_point_runner, restore_point.RESTORE_POINT_TIMEOUT_SEC * 1000 + 5_000),
            (self._pending_panel_restore_point_runner, restore_point.RESTORE_POINT_TIMEOUT_SEC * 1000 + 5_000),
            (self._pending_hive_backup_runner, hive_backup.HIVE_SAVE_TIMEOUT_SEC * len(hive_backup.HIVES) * 1000 + 5_000),
            # PowerShell is killed at its timeout, its pipes drained for a
            # few seconds more - a live QThread must never be destroyed.
            *(
                (runner, (disk_health.PROBE_TIMEOUT_SEC + disk_health.KILL_DRAIN_TIMEOUT_SEC) * 1000 + 5_000)
                for runner in self._disk_health_runners
            ),
            # Can't be interrupted mid-write, and it re-reads the whole
            # session's audit log - allow for a slow USB stick.
            (self._report_runner, 30_000),
            # These two were previously stored on the winget panel QWidget,
            # not self - closeEvent had no way to know about them, so a scan
            # or update still in flight left this process alive indefinitely.
            # That in turn made the in-app "restart to install update" flow
            # silently fail: the swap script waits ~15s for this PID to
            # exit, gives up, and relaunches the still-old exe.
            (self._winget_scan_runner, 65_000),
            # Capped (K4): a package may now run up to an hour; past this the
            # runner is orphaned below, never destroyed while running.
            (self._winget_update_runner, 310_000),
        )
        for runner, timeout_ms in quick_runners + slow_runners:
            if runner is None:
                continue
            try:
                runner.wait(timeout_ms)
            except RuntimeError:
                pass
            # Still running past its wait (a DNS lookup that hangs, a
            # stalled VSS): it must not be destroyed with this window.
            _orphan_if_running(runner)
        # No cap: all of them stop within a chunk or a poll once interrupted
        # (the handoff kills the report it is waiting on),
        # and a capped wait that ran out would destroy a live QThread (the
        # per-read socket timeout alone can exceed any sensible cap).
        for runner in update_runners:
            try:
                runner.wait()
            except RuntimeError:
                pass
        # What it still runs is ended, cleaned up and recorded by the engine itself.
        rust_engine.stop()
        self._discard_update_download()
        # Normally released with the batch's report; a close mid-batch must
        # not leave this process holding the PC awake while it winds down.
        self._keep_awake.release()
        super().closeEvent(event)

    def _t(self, key: str) -> str:
        return i18n.translate(key, self.settings.language)

    def _risk_text(self, risk: RiskLevel, glyph: bool = True) -> str:
        return i18n.risk_text(risk.value, self.settings.language, glyph)

    def _tn(self, key: str, count: int, noun: str, **fields) -> str:
        """A string with a counted noun ("1 akcia", "3 akcie", "5 akcií")."""
        noun_text = i18n.count_noun(noun, int(count), self.settings.language)
        return self._t(key).format(count=count, noun=noun_text, **fields)

    def _current_category(self) -> ModuleCategory | None:
        row = self.category_list.currentRow()
        return self._categories_order[row] if 0 <= row < len(self._categories_order) else None

    def _category_page_ids(self, category: ModuleCategory | None) -> list[str]:
        """The actions a page lists: the whole catalog on "All actions"."""
        if category == ModuleCategory.ALL:
            return list(self._action_checkboxes)
        return self._category_action_ids.get(category, [])

    def _page_action_ids(self) -> list[str]:
        return self._category_page_ids(self._current_category())

    def _on_category_changed(self, row: int) -> None:
        category = self._current_category()
        if category is None:
            return
        # Going to a page leaves the risk filter and "selected only", or the
        # page could show nothing. A search lives on "All actions" only (it
        # moves there itself), so leaving that page ends it (S7).
        self._selected_only = False
        self.risk_filter.blockSignals(True)
        self.risk_filter.setCurrentIndex(0)
        self.risk_filter.blockSignals(False)
        if category != ModuleCategory.ALL and self.search_box.text():
            self._page_before_search = None
            self.search_box.blockSignals(True)
            self.search_box.clear()
            self.search_box.blockSignals(False)
        self._refresh_page()
        if category != ModuleCategory.ALL:
            # Not for the whole catalog at once: each check starts PowerShell.
            self._start_checks(self._page_action_ids())

    def _on_navigation_clicked(self) -> None:
        """A click on an entry, the current one too: a search or filter must
        never leave a click with nothing to show for it."""
        if self.search_box.text() or self._filtering():
            self._page_before_search = None
            self.search_box.blockSignals(True)
            self.search_box.clear()
            self.search_box.blockSignals(False)
            self._on_category_changed(self.category_list.currentRow())

    def _show_selected_only(self, on: bool) -> None:
        """"All actions" narrowed to the ticked rows. In Preview mode no
        review dialog follows, so this is the list of what will run."""
        self._goto(ModuleCategory.ALL)
        self._on_navigation_clicked()
        self._selected_only = on
        self._refresh_page()

    def _refresh_page(self) -> None:
        """Shows the current page: its card (every catalog card on "All
        actions") and, of its rows, the ones the search text, the risk filter
        and "selected only" leave."""
        category = self._current_category()
        on_all = category == ModuleCategory.ALL
        needle = self.search_box.text().strip().lower()
        risk = self.risk_filter.currentData()
        selected_only = self._selected_only and on_all
        filtering = self._filtering()
        scope = set(self._page_action_ids())
        matched: set[str] = set()
        for action_id, row_widget in self._action_rows.items():
            shown = action_id in scope
            if shown and filtering:
                _, action = self._find_action(action_id)
                shown = (
                    (not risk or action.risk.value == risk)
                    and needle in self._action_search_haystack(action)
                    and (not selected_only or self._action_checkboxes[action_id].isChecked())
                )
            # Rows of other pages are hidden too: "shown" then means what the
            # technician can see, which is all a bulk selection may tick.
            row_widget.setHidden(not shown)
            if shown:
                matched.add(action_id)
        for group in self._module_groups.values():
            group.setHidden(not matched.intersection(group.action_ids))
        for other, card in self._category_groups.items():
            ids = self._category_action_ids.get(other, ())
            if on_all:
                # Only cards with a row to show: the tools would bury them.
                card.setHidden(not matched.intersection(ids))
            else:
                card.setHidden(other != category)
            heading = self._category_headings.get(other)
            if heading is not None:
                heading.setVisible(on_all)
        # The live panel belongs to its own page, not to a list of results; a
        # risk filter there narrows the catalog's rows, not the panel.
        self._winget_panel.setHidden(on_all)
        self._page_shown_count = len(matched)
        self._refresh_module_groups()
        self._refresh_page_header()
        empty = bool(scope) and filtering and not matched
        if empty:
            query = " · ".join(part for part in (self.search_box.text().strip(), self.risk_filter.currentText() if risk else "") if part)
            self._search_empty_label.setText(
                self._t("shell_search_none").format(query=query) if query else self._t("shell_sel_none"))
            self.search_clear_button.setVisible(bool(needle))
            self.risk_clear_button.setVisible(bool(risk))
            self.show_all_button.setVisible(selected_only)
        self._search_empty_label.setHidden(not empty)
        self._search_empty_box.setHidden(not empty)

    def _refresh_page_header(self) -> None:
        category = self._current_category()
        if category is None:
            return
        ids = self._page_action_ids()
        title = self._category_label(category)
        info = ""
        if ids:
            selected = sum(self._action_checkboxes[aid].isChecked() for aid in ids)
            query = self.search_box.text().strip()
            if self._selected_only and category == ModuleCategory.ALL:
                title = self._t("shell_selected_header").format(count=selected)
            elif query:
                info = self._tn("shell_search_info", self._page_shown_count, "action", query=query)
            else:
                info = self._tn("shell_page_count", len(ids), "action", selected=selected)
        elif category == ModuleCategory.DASHBOARD:
            info = self._pc_facts
        self.page_title.setText(title)
        self.page_info.setText(info)
        self.page_info.setToolTip(info)
        self.page_description.setText(self._t(f"page_desc_{category.value}"))
        self._preset_row.setVisible(bool(ids) and category not in TOOL_CATEGORIES)
        # Tools for lists of actions show only where there is one (S1).
        self.risk_filter.setVisible(bool(ids) and self._risk_filter_useful)
        self.page_select_button.setVisible(bool(ids))
        notice = getattr(self, "home_mode_notice", None) if self.settings.home_mode else None
        if notice is not None:
            notice.setVisible(bool(ids))

    # --- module groups inside a category card ----------------------------------

    def _toggle_module_group(self, module_id: str) -> None:
        self._expanded_modules ^= {module_id}
        self._refresh_module_groups()

    def _toggle_group_selection(self, group) -> None:
        if any(self._action_checkboxes[aid].isChecked() for aid in group.action_ids):
            self._apply_selection(group.action_ids, "none")
        else:
            # The header names the group and its count, so this works folded too.
            self._apply_selection([aid for aid in group.action_ids if not self._action_rows[aid].isHidden()], "all")

    def _refresh_module_groups(self) -> None:
        # A search or risk filter opens every group with a hit; the folded
        # state comes back when the filter is cleared.
        filtering = self._filtering()
        for module_id, group in self._module_groups.items():
            expanded = filtering or module_id in self._expanded_modules
            selected = sum(self._action_checkboxes[aid].isChecked() for aid in group.action_ids)
            count = self._t("module_group_count").format(selected=selected, total=len(group.action_ids))
            group.body.setHidden(not expanded)
            group.toggle.setEnabled(not filtering)
            group.toggle.setText(f"{'▾' if expanded else '▸'} {group.title}")
            state = self._t("module_group_expanded" if expanded else "module_group_collapsed")
            group.toggle.setAccessibleName(f"{group.title}, {group.risk_summary}, {count}, {state}")
            group.count_label.setText(count)
            select_text = self._t("module_group_clear" if selected else "module_group_select")
            group.select_button.setText(select_text)
            group.select_button.setAccessibleName(f"{select_text}: {group.title}")
            group.select_button.setEnabled(bool(selected) or group.selectable)

    def _shown_ids(self, action_ids: list[str]) -> list[str]:
        """Without the rows the page, a search, a filter or a folded group
        hides: "Select all" must not tick an action the technician cannot see."""
        folded = {aid for group in self._module_groups.values() if group.body.isHidden() for aid in group.action_ids}
        return [aid for aid in action_ids if aid not in folded and not self._action_rows[aid].isHidden()]

    def _select_shown(self, mode: str) -> None:
        shown = self._shown_ids(self._page_action_ids())
        if shown:
            self._apply_selection(shown, mode)
            return
        text = self._t("shell_select_none_shown")
        self.statusBar().showMessage(text, 8000)
        _announce_to_screen_reader(self, text)

    def _reveal_actions(self, action_ids: list[str]) -> None:
        """Opens the page of the first category holding one of the actions,
        and every module group holding one."""
        wanted = set(action_ids)
        self._expanded_modules.update(
            module_id for module_id, group in self._module_groups.items() if wanted.intersection(group.action_ids)
        )
        for category in self._categories_order:
            if category is not None and wanted.intersection(self._category_action_ids.get(category, [])):
                self._goto(category)
                # Already there: leave what narrowed the page all the same.
                self._on_navigation_clicked()
                break
        self._refresh_module_groups()

    # --- "already applied?" status chips (research G09) ----------------------

    def _start_checks(self, action_ids: list[str]) -> None:
        """Runs the state checks of the shown category's actions in the
        background, once per session (a batch that changes an action clears
        its answer); each answer lands on the action's chip."""
        jobs = []
        for action_id in action_ids:
            try:
                _, action = self._find_action(action_id)
            except KeyError:
                continue
            if action.check_command and action_id not in self._check_results and action_id not in self._check_pending:
                jobs.append(action_id)
        self._check_pending.update(jobs)
        self._check_queue.extend(jobs)
        self._pump_checks()

    def _pump_checks(self) -> None:
        if self._closed or _thread_running(self._check_runner) or not self._check_queue:
            return
        jobs, self._check_queue = self._check_queue, []
        runner = _CheckRunner([(aid, self._find_action(aid)[1]) for aid in jobs], self.target_user, parent=self)
        runner.state_ready.connect(self._on_check_state)
        runner.finished.connect(self._pump_checks)
        self._check_runner = runner
        runner.start()

    def _on_check_state(self, action_id: str, state: str) -> None:
        self._check_pending.discard(action_id)
        if self._closed:
            return
        self._check_results[action_id] = state
        self._set_check_chip(action_id, state)

    def _set_check_chip(self, action_id: str, state: str | None) -> None:
        chip = self._action_check_chips.get(action_id)
        if chip is None:
            return
        key = {"APPLIED": "check_applied", "NOT_APPLIED": "check_not_applied", "UNKNOWN": "check_unknown"}.get(state or "")
        chip.setText(self._t(key) if key else "")
        chip.setToolTip(self._t("check_tooltip") if key else "")
        chip.setProperty("state", {"APPLIED": "ok", "NOT_APPLIED": "running"}.get(state or "", ""))
        chip.style().unpolish(chip)
        chip.style().polish(chip)

    def _action_search_haystack(self, action) -> str:
        # Label alone misses power-user searches like "sfc" or "dism" - those
        # tool names live in the id/command (e.g. id "sfc_scannow", command
        # "sfc /scannow"), not in the human-friendly label ("System File
        # Checker (repair)"). Description is included too since it sometimes
        # names the underlying tool where the label doesn't.
        return " ".join((
            action.id,
            action.label(self.settings.language),
            action.description(self.settings.language),
            self._action_command_text(action),
        )).lower()

    @staticmethod
    def _action_command_text(action) -> str:
        # An `ops:` action's command is kilobytes of generated engine code
        # naming every op kind (ScheduledTask, sc.exe ...) - searching or
        # reading it would say nothing about what this action changes.
        return ops.describe(action.ops) if action.ops else action.command

    def _filtering(self) -> bool:
        return bool(self.search_box.text().strip() or self.risk_filter.currentData() or self._selected_only)

    def _on_search_changed(self, text: str) -> None:
        """The find box searches the whole catalog, so its results have one
        named place: "All actions". Clearing it goes back to the page the
        technician came from."""
        on_all = self._current_category() == ModuleCategory.ALL
        if text.strip():
            if not on_all:
                self._page_before_search = self._current_category()
                self._goto(ModuleCategory.ALL)  # refreshes the page
                on_all = self._current_category() == ModuleCategory.ALL
            if on_all:
                self._refresh_page()
                count = self._page_shown_count
                query = text.strip()
                message = (
                    self._t("search_matches_count").format(count=count) if count
                    else self._t("search_no_matches").format(query=query)
                )
                self.statusBar().showMessage(message)
                _announce_to_screen_reader(self, message)
            return
        self.statusBar().clearMessage()  # "no matches for ..." is about a search that is over
        back, self._page_before_search = self._page_before_search, None
        if back is not None and on_all:
            self._goto(back)
        else:
            self._refresh_page()

    # --- symptom suggestions (research G27) ------------------------------------

    def _on_symptom_changed(self, text: str) -> None:
        layout = self._symptom_results_layout
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()
        if not text.strip():
            self._symptom_results.setVisible(False)
            return
        language = self.settings.language
        matches = symptoms.suggest(self._symptoms, text)
        tiles = []
        if not matches:
            label = QLabel(self._t("symptom_no_matches").format(query=text.strip()))
            label.setObjectName("selectionScope")
            label.setWordWrap(True)
            tiles.append(label)
        for match in matches:
            symptom = match.symptom
            diagnostics = [a for a in symptom.diagnostics if a in self._action_checkboxes]
            fixes = [a for a in symptom.fixes if a in self._action_checkboxes]
            tile = QFrame()
            tile.setObjectName("actionCard")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(10, 8, 10, 8)
            tile_layout.setSpacing(2)
            title_label = QLabel(symptom.title(language))
            title_label.setObjectName("cardHeading")
            title_label.setWordWrap(True)
            why_label = QLabel(symptom.why(language))
            why_label.setObjectName("selectionScope")
            why_label.setWordWrap(True)
            matched_label = QLabel(self._t("symptom_matched").format(words=", ".join(match.matched_words)))
            matched_label.setObjectName("selectionScope")
            matched_label.setWordWrap(True)
            for widget in (title_label, why_label, matched_label):
                tile_layout.addWidget(widget)
            button_row = FlowLayout()
            diag_button = self._make_selection_button(
                self._t("symptom_select_diagnostics"),
                lambda s=symptom, ids=diagnostics: self._select_symptom(s, ids),
            )
            diag_button.setEnabled(bool(diagnostics))
            # WP-E: the buttons repeat on every tile - name the symptom.
            diag_button.setAccessibleName(f"{diag_button.text()} - {symptom.title(language)}")
            button_row.addWidget(diag_button)
            if fixes:
                fixes_button = self._make_selection_button(
                    self._t("symptom_select_with_fixes"),
                    lambda s=symptom, ids=diagnostics + fixes: self._select_symptom(s, ids),
                )
                fixes_button.setAccessibleName(f"{fixes_button.text()} - {symptom.title(language)}")
                button_row.addWidget(fixes_button)
            tile_layout.addLayout(button_row)
            tile_layout.addStretch(1)
            tile.setAccessibleName(f"{symptom.title(language)}. {symptom.why(language)}")
            tiles.append(tile)
        self._regrid(layout, tiles)
        self._symptom_results.setVisible(True)

    def _select_symptom(self, symptom, action_ids: list[str]) -> None:
        """Selects - never runs - a suggestion's actions; the batch review
        approves anything that is not SAFE, as for every other selection.
        Ticks exclude_from_select_all actions too (AdwCleaner, the external
        backup, the RAM test): that flag keeps them out of bulk sweeps, and
        a suggestion that names them is a deliberate pick, like their box."""
        self._add_to_selection(action_ids, symptom.title(self.settings.language))
        self.statusBar().showMessage(self._t("symptom_selected").format(
            title=symptom.title(self.settings.language), count=len(action_ids)))

    def _log_batch_duration(self) -> None:
        # The report sums these into the run's work time (G20). Reset, so a
        # batch split by a restart report is counted once in two parts.
        if self._batch_started_at is None:
            return
        seconds = time.monotonic() - self._batch_started_at
        self._batch_started_at = time.monotonic()
        entry = make_entry(
            "_system", intake.BATCH_DURATION_EVENT, "", 0, intake.batch_duration_output(seconds),
            self._batch_dry_run, self.run_id, elevated=self.is_admin,
        )
        try:
            append_entry(self.state_dir, self.run_id, entry)
        except OSError:
            # Bookkeeping only: the batch's own entries already said the
            # disk write failed - one more "failed" line would be noise.
            pass

    def _make_action_detail_toggle(self, action: ActionDef) -> tuple[QToolButton, QWidget]:
        # The tooltip only shows the description on hover and disappears on
        # any focus change - this toggle makes the same info (plus the raw
        # command, which the tooltip never showed) stay on screen so a
        # cautious/technical user can read it before ever checking the box.
        # Collapsed by default so the row density doesn't change for anyone
        # who doesn't click it.
        toggle = _RowToolButton()
        toggle.setObjectName("actionDetailToggle")
        toggle.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # Right arrow, see _RowKeys
        toggle.setCheckable(True)
        toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        toggle.setToolTip(self._t("show_action_details"))
        # The row's name too: 330 buttons that all read "Show details".
        toggle.setAccessibleName(f"{self._t('show_action_details')}: {action.label(self.settings.language)}")
        toggle.setText("i")
        icon = self._icon("Info")
        if not icon.isNull():
            toggle.setProperty("iconName", "Info")
            toggle.setIcon(icon)
            toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        # An empty placeholder until the first expand: ~540 of these panels,
        # each with 1-2 QPlainTextEdits polished against the stylesheet,
        # were ~60 % of the 10 s start-up build.
        panel = QWidget()
        panel.setObjectName("actionDetailPanel")
        panel.setHidden(True)

        def _on_toggled(checked: bool) -> None:
            if checked and panel.layout() is None:
                self._fill_action_detail_panel(panel, action)
            panel.setHidden(not checked)
            toggle.setToolTip(self._t("hide_action_details") if checked else self._t("show_action_details"))

        toggle.toggled.connect(_on_toggled)
        return toggle, panel

    def _fill_action_detail_panel(self, panel: QWidget, action: ActionDef) -> None:
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 8, 10, 8)
        panel_layout.setSpacing(4)

        description_label = QLabel(action.description(self.settings.language))
        description_label.setObjectName("actionDetailDescription")
        description_label.setWordWrap(True)
        panel_layout.addWidget(description_label)

        command_box = QPlainTextEdit(self._action_command_text(action))
        command_box.setObjectName("actionDetailCommand")
        command_box.setReadOnly(True)
        label = action.label(self.settings.language)
        command_box.setAccessibleName(f"{self._t('a11y_action_command')}: {label}")
        fit_lines(command_box, 3)
        panel_layout.addWidget(command_box)

        if action.has_undo:
            undo_label = QLabel(self._t("action_detail_undo_label"))
            undo_label.setObjectName("actionDetailLabel")
            panel_layout.addWidget(undo_label)
            # An ops action's undo only exists after it ran (it is made from
            # the captured state) - say how it will restore instead.
            undo_box = QPlainTextEdit(action.undo_command or self._t("action_detail_ops_undo"))
            undo_box.setObjectName("actionDetailCommand")
            undo_box.setReadOnly(True)
            undo_box.setAccessibleName(f"{undo_label.text()} {label}")
            fit_lines(undo_box, 2)
            panel_layout.addWidget(undo_box)

    @staticmethod
    def _wrap_row_with_detail_panel(row_widget: QWidget, detail_panel: QWidget) -> QWidget:
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(4)
        container_layout.addWidget(row_widget)
        container_layout.addWidget(detail_panel)
        return container

    def _on_checkbox_state_changed(self, _state: int = 0) -> None:
        if not self._bulk_selecting:
            # By hand: what a preset or a fix said it did no longer holds.
            self._selection_note = ""
            self._update_status_bar()

    def _apply_selection(self, action_ids: list[str], mode: str) -> None:
        # mode is "all", "none", or a RiskLevel value (e.g. "SAFE") meaning
        # "check only actions at exactly this risk level".
        # Any bulk selection change invalidates a lit preset button - without
        # this, "Clear selection" (or any select-by-risk button) left the
        # preset lit although the selection no longer matches it.
        # _apply_preset() re-lights the right button itself right after
        # calling this, so clearing here doesn't affect preset switching.
        self._clear_lit_preset()
        self._selection_note = ""
        # One recount for the whole sweep, not one per checkbox.
        self._bulk_selecting = True
        try:
            self._set_checks(action_ids, mode)
        finally:
            self._bulk_selecting = False
        self._update_status_bar()

    def _say_selection(self, note: str) -> None:
        """Whatever ticks actions for the technician says in the run bar
        what it did, and to a screen reader."""
        self._selection_note = note
        self._update_status_bar()
        _announce_to_screen_reader(self, self.selection_summary_button.text())

    def _add_to_selection(self, action_ids: list[str], name: str) -> None:
        """D1: a health fix, "all recommended" and a symptom add to what is
        ticked - they never clear work done by hand. Selects, never runs."""
        boxes = [self._action_checkboxes[aid] for aid in action_ids if aid in self._action_checkboxes]
        added = sum(not box.isChecked() for box in boxes)
        self._clear_lit_preset()
        self._bulk_selecting = True
        try:
            for box in boxes:
                box.setChecked(True)
        finally:
            self._bulk_selecting = False
        # In view once the technician opens their page or the run bar's list.
        wanted = set(action_ids)
        self._expanded_modules.update(
            module_id for module_id, group in self._module_groups.items() if wanted.intersection(group.action_ids)
        )
        total = sum(cb.isChecked() for cb in self._action_checkboxes.values())
        self._say_selection(self._t("shell_did_added").format(name=name, added=added, count=total))

    def _on_select_failed_clicked(self) -> None:
        """The run bar's "Select failed" after a batch. D1: it replaces the
        selection, and asks first when one was made since the batch ended."""
        failed = [aid for aid, code in self._batch_results if code != 0 and aid in self._action_checkboxes]
        if not failed or not self._confirm_replace_selection(self._t("shell_run_select_failed")):
            return
        self._apply_selection(list(self._action_checkboxes), "none")
        self._bulk_selecting = True
        try:
            # Ticked directly, not through "select all": that sweep skips
            # actions that opt out of it, and a failed one must stay re-runnable.
            for action_id in failed:
                self._action_checkboxes[action_id].setChecked(True)
        finally:
            self._bulk_selecting = False
        self._say_selection(self._t("shell_did_failed").format(count=len(failed)))

    def _reopen_batch_summary(self) -> None:
        if self._last_report_path is not None:
            self._show_batch_summary(self._last_report_path)

    def _open_last_report(self) -> None:
        if self._last_report_path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_report_path)))

    def _reveal_running_action(self) -> None:
        if self._current_action_id in self._action_rows:
            self._reveal_actions([self._current_action_id])
            self._action_scroll.ensureWidgetVisible(self._action_rows[self._current_action_id])

    def _set_checks(self, action_ids: list[str], mode: str) -> None:
        for action_id in action_ids:
            if action_id not in self._action_checkboxes:
                continue  # not listed (Home mode lists SAFE actions only)
            if mode == "none":
                checked = False
            else:
                # Recovery/restore-style actions (e.g. drv_restore_backup,
                # hard_disable_rdp) opt out of every bulk sweep - "select
                # all" and the select-by-risk buttons alike. They must be
                # checked deliberately via their own checkbox; "MODERATE
                # only" used to sweep four of them in as a side effect.
                _, action = self._find_action(action_id)
                checked = not action.exclude_from_select_all and (mode == "all" or action.risk.value == mode)
            self._action_checkboxes[action_id].setChecked(checked)

    def _log_panel_action(
        self, module_id: str, action_id: str, command: str, exit_code: int | None, output: str,
        dry_run: bool, risk: str, warned: bool = False, warning_text: str = "",
    ) -> None:
        # The uninstaller and winget panels change the system outside the
        # batch queue (_dispatch_action / _on_action_finished), so they write
        # their own entries - same log, same fields, same report.
        entry = make_entry(
            module_id, action_id, command, exit_code, output, dry_run, self.run_id,
            risk=risk, warned=warned, elevated=self.is_admin, warning_text=warning_text,
            **self.target_user.audit_fields(),
        )
        try:
            append_entry(self.state_dir, self.run_id, entry)
        except OSError:
            if not self._closed:
                self._report_write_failure()

    def _panel_refused_without_admin(self, console: QPlainTextEdit) -> bool:
        """True (and shown) when a panel's real run needs admin rights it
        does not have. The winget/uninstaller/leftover-cleanup panels run
        outside the batch queue, so they never went through preflight's
        "no_admin" blocker - uninstalling a program, installing a winget
        upgrade or deleting an HKLM leftover key all need an elevated
        process, and so does the restore point this same run makes right
        after (Enable-ComputerRestore/Checkpoint-Computer fail without
        admin, previously surfacing only as a generic "continue anyway?"
        prompt with no explanation of why it failed)."""
        if self.is_admin:
            return False
        console.setVisible(True)
        self._show_console()
        console.appendPlainText(self._t("panel_needs_admin"))
        return True

    def _watch_restore_point_elapsed(self, runner, append_console) -> None:
        """Checkpoint-Computer prints nothing for up to its whole timeout:
        tick the elapsed seconds into the status bar every second (and a
        console line every 30 s) so the wait does not look like a freeze."""
        started = time.monotonic()
        timer = QTimer(self)

        def tick() -> None:
            if self._closed or not _thread_running(runner):
                timer.stop()
                return
            seconds = int(time.monotonic() - started)
            text = self._t("restore_point_elapsed").format(
                seconds=seconds, limit=restore_point.RESTORE_POINT_TIMEOUT_SEC,
            )
            self.statusBar().showMessage(text)
            if seconds and seconds % 30 == 0:
                append_console(text)

        timer.timeout.connect(tick)
        runner.finished.connect(timer.stop)
        runner.finished.connect(timer.deleteLater)
        timer.start(1000)

    def _restore_point_failed_text(self) -> str:
        """The "continue anyway?" question with the plain reasons first."""
        return self._t("restore_point_failed_hint") + "\n\n" + self._t("restore_point_failed_confirm")

    def _start_panel_restore_point(self, subjects: list[str], console: QPlainTextEdit, on_done) -> bool:
        """The panels' real runs get the batch's safety net (research G01):
        one restore point before the change, through the same runner, logged
        the same way, with the same "continue without it?" question when it
        fails. on_done(proceed) is called once it is settled - never after
        the window started closing. False when it could not be started (a
        restore point is already being made, or undo.ps1 cannot be written);
        the caller then does nothing.
        subjects: every program/package this one point guards - all of them
        are logged, so the report does not read as if only the first had
        a way back."""
        if self.settings.dry_run:
            # Callers never get here in DRY-RUN; a DRY-RUN must never create
            # a restore point even if one did.
            return False
        if self._batch_active:
            # The batch may reach its own restore point (or change the same
            # programs) while this one runs - two Checkpoint-Computer calls
            # at once each save and restore the 24h throttle value, and the
            # second one can put back the first one's temporary 0 for good.
            self.statusBar().showMessage(self._t("panel_blocked_by_batch"))
            return False
        if (
            _thread_running(self._pending_restore_point_runner)
            or _thread_running(self._pending_panel_restore_point_runner)
            or _thread_running(self._pending_hive_backup_runner)
        ):
            # Windows makes one checkpoint at a time - a second one started
            # now would fail and look like "System Restore is broken".
            self.statusBar().showMessage(self._t("panel_restore_point_busy"))
            return False
        console.setVisible(True)
        self._show_console()
        if not self._write_undo_script(force=True):
            self._report_skipped_without_undo(
                subjects, [s.split("/", 1)[-1].removeprefix("orphan_cleanup:") for s in subjects], console.appendPlainText,
            )
            return False
        console.appendPlainText(self._t("panel_restore_point_running"))
        runner = restore_point.RestorePointRunner(f"PortableFix {self.run_id}", parent=self)
        runner.result_ready.connect(
            lambda success, detail, info, s=list(subjects), cb=on_done, c=console: self._on_panel_restore_point_checked(
                success, detail, info, s, cb, c,
            )
        )
        self._pending_panel_restore_point_runner = runner
        self._watch_restore_point_elapsed(runner, console.appendPlainText)
        runner.start()
        return True

    def _on_panel_restore_point_checked(
        self, success: bool, detail: str, info: dict | None, subjects: list[str], on_done, console: QPlainTextEdit,
    ) -> None:
        # The first subject keys the record (the "continue anyway?" answer
        # pairs with it); the rest ride along for the report.
        subject = subjects[0] if subjects else ""
        self._log_restore_point_result(success, detail, info, subject, subjects if len(subjects) > 1 else None)
        if self._closed or self._close_after_restore_point:
            # The window is closing and only waited for this checkpoint -
            # the uninstall/update it guarded must never start now.
            return
        proceed = True
        if not success and (info or {}).get("cancelled"):
            # The technician's own Cancel - not a failure to ask about.
            self._log_system_event(
                "restore_point_decision", 0,
                "Technician cancelled while the restore point was being made - nothing was changed.",
                subject=subject, decision="skip",
            )
            proceed = False
        elif not success:
            # Checkpoint-Computer can take its whole timeout to fail; by then the
            # technician is in another window and the run just sits waiting.
            QApplication.alert(self)
            console.appendPlainText(self._t("restore_point_failed_hint"))
            proceed = confirm_dialog.ask(
                self, self._t("facts_restore_point"), self._restore_point_failed_text(),
                self._t("confirm_without_restore_point"), cancel_text=self._t("confirm_stop_change_nothing"),
                language=self.settings.language, live=True,
            )
            # Same record as the batch's answer (research-reporting.md F3).
            self._log_system_event(
                "restore_point_decision", 0,
                "Technician chose to continue without a restore point." if proceed
                else "Technician declined to continue without a restore point - nothing was changed.",
                warned=True, warning_text=self._t("restore_point_failed_confirm"),
                subject=subject, decision="proceed" if proceed else "skip",
            )
        if proceed and self.settings.dry_run:
            self.statusBar().showMessage(self._t("panel_cancelled_dry_run"))
            # DRY-RUN was switched on during the minutes Checkpoint-Computer
            # took - the batch re-checks it per action, so must the panel:
            # the real uninstall/update it was about to start is dropped.
            self._log_system_event(
                "risk_declined", None,
                "DRY-RUN was switched on while the restore point was being made - nothing was changed.",
                subject=subject, decision="declined",
            )
            proceed = False
        try:
            on_done(proceed)
        except RuntimeError:
            # The panel's widgets were deleted meanwhile (C++ object gone) -
            # nothing ran, and there is no panel left to show it in.
            pass

    def _confirm_programs_closed(
        self, title: str, targets: list[tuple[str, object, str]], all_subjects: list[str], risk: str,
        declined_output: str,
    ) -> bool:
        """Warn when a program about to be uninstalled/updated is running
        (matched by process image path - research G01) and ask to close it
        first. Retry checks again, Ignore continues (logged), Cancel stops
        the whole run (every selected item logged as declined). True = go on."""
        if not targets:
            return True
        while True:
            processes = panel_safety.list_processes()
            running: list[tuple[str, str, list]] = []
            for label, program, subject in targets:
                matches = panel_safety.running_matches(program, processes)
                if matches:
                    running.append((label, subject, matches))
            if not running:
                return True
            lines = []
            for label, _subject, matches in running:
                names = sorted({f"{m.exe_name} (PID {m.pid})" for m in matches})
                shown = ", ".join(names[:3]) + (" …" if len(names) > 3 else "")
                lines.append(f"{label}: {shown}")
            text = self._t("panel_running_programs_text").format(programs=self._panel_confirm_list(lines))
            answer = confirm_dialog.choose(
                self, title, text, self._t("confirm_continue_anyway"), self._t("confirm_check_again"),
                language=self.settings.language,
            )
            if answer == confirm_dialog.SECONDARY:
                continue
            if answer == confirm_dialog.CONFIRM:
                for _label, subject, _matches in running:
                    self._log_system_event(
                        "running_programs_decision", 0,
                        "Technician chose to continue while the program was still running.",
                        risk=risk, warned=True, warning_text=text, subject=subject, decision="proceed",
                    )
                return True
            for subject in all_subjects:
                self._log_system_event(
                    "risk_declined", None, declined_output,
                    risk=risk, warned=True, warning_text=text, subject=subject, decision="declined",
                )
            return False

    def _panel_confirm_list(self, lines: list[str], limit: int = 20) -> str:
        # Capped: a confirmation listing 150 programs grows taller than the
        # screen and pushes its own Yes/No buttons out of reach.
        shown = [f"• {line}" for line in lines[:limit]]
        if len(lines) > limit:
            shown.append(self._t("uninstaller_and_more").format(count=len(lines) - limit))
        return "\n".join(shown)

    def _show_error(self, parent: QWidget | None, title: str, text: str, error: OSError) -> None:
        """What failed (title), what happened and what to do next; the raw
        exception is only under 'Show Details'. crash.log goes with the stick
        to the next client, so it gets no message text (paths, names)."""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok, parent or self)
        log_button = None
        box.setDetailedText(str(error))
        code = f"errno={error.errno} winerror={getattr(error, 'winerror', None)}"
        diagnostics.write_crash_log(self.state_dir, OSError(f"{title}: {type(error).__name__} {code}"))
        if diagnostics.crash_log_path(self.state_dir).is_file():
            log_button = box.addButton(self._t("open_log"), QMessageBox.ButtonRole.ActionRole)
            box.setDefaultButton(QMessageBox.StandardButton.Ok)
            box.setEscapeButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if log_button is not None and box.clickedButton() is log_button:
            self._open_crash_log()

    def _open_crash_log(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(diagnostics.crash_log_path(self.state_dir))))

    def _on_internal_error(self) -> None:
        # A notice row until dismissed, not a status message that is gone in
        # 15 s; no box, these can repeat.
        self._internal_error_shown = True
        self.internal_error_banner.setVisible(True)
        _announce_to_screen_reader(self, self._t("internal_error_see_log"))

    def _load_eta_history(self) -> dict[str, float]:
        # A preview takes no real time, so it gets no estimate.
        if self._batch_dry_run:
            return {}
        try:
            return history.typical_durations(self.state_dir / "Reports", socket.gethostname())
        except Exception:  # noqa: BLE001 - an ETA is never worth failing a batch for
            return {}

    def _update_progress_eta(self, remaining_ids: list[str]) -> None:
        """'3 / 12' plus 'about 6 min left' from past runs of the same
        actions. Actions with no history add nothing, so the estimate can only
        be low; under half a minute is not worth showing."""
        seconds = sum(self._eta_history.get(action_id, 0.0) for action_id in remaining_ids)
        text = "%v / %m"
        if seconds >= 30:
            text += " · " + self._t("progress_eta").format(minutes=max(1, round(seconds / 60)))
        self.progress_bar.setFormat(text)

    def _find_action(self, action_id: str) -> tuple[ModuleDef, ActionDef]:
        hit = self._action_index.get(action_id)
        if hit is None:
            # Built on first use and again on a miss: self.modules is public
            # and can be extended after construction.
            self._action_index = {}
            for module in self.modules:
                for action in module.actions:
                    self._action_index.setdefault(action.id, (module, action))
            hit = self._action_index.get(action_id)
            if hit is None:
                raise KeyError(action_id)
        return hit

    def _skip_high_risk_actions_in_queue(self) -> None:
        def _is_high_risk(action_id: str) -> bool:
            return preflight.needs_restore_point(*self._find_action(action_id))

        self._queue = [aid for aid in self._queue if not _is_high_risk(aid)]

    @staticmethod
    def _needs_undo_script(module: ModuleDef, action: ActionDef) -> bool:
        return preflight.needs_restore_point(module, action) or action.restarts_pc

    def _skip_without_undo(self, module: ModuleDef, action: ActionDef) -> None:
        """Without undo.ps1 nothing more in this batch may change the system
        or restart it: skips `action` and every such one still queued."""
        queued = [(aid, *self._find_action(aid)) for aid in self._queue]
        skipped = [(module, action)] + [(m, a) for _, m, a in queued if self._needs_undo_script(m, a)]
        self._queue = [aid for aid, m, a in queued if not self._needs_undo_script(m, a)]
        self._report_skipped_without_undo(
            [f"{m.module_id}/{a.id}" for m, a in skipped], [a.label(self.settings.language) for _, a in skipped],
            self._append_console,
        )
        self._run_next()

    def _report_skipped_without_undo(self, subjects: list[str], names: list[str], append_console) -> None:
        self._report_skipped(
            "undo_decision", "undo.ps1 could not be written, so the remaining actions that change the system were skipped",
            "undo_lost_skipped", subjects, names, append_console,
        )

    def _report_rest_not_run(self, undo_lost: bool, subjects: list[str], names: list[str], append_console) -> None:
        """The rest of a panel's list did not run: undo.ps1 was lost, or a
        finished item could not be put on record for some other reason."""
        if undo_lost:
            self._report_skipped_without_undo(subjects, names, append_console)
            return
        self._report_skipped(
            "record_decision", "An unexpected error stopped the recording of a finished item, so the rest was skipped",
            "record_failed_skipped", subjects, names, append_console,
        )

    def _skip_restart_without_record(self, module: ModuleDef, action: ActionDef) -> None:
        """Without the report and the audit record nothing restarts Windows:
        skips `action` and every such one still queued."""
        if self._resume_saved_for == action.id:
            # No restart comes, so there is nothing to continue after it.
            batch_resume.discard_pending(self.state_dir)
            self._resume_saved_for = ""
        queued = [(aid, *self._find_action(aid)) for aid in self._queue]
        skipped = [(module, action)] + [(m, a) for _, m, a in queued if a.restarts_pc]
        self._queue = [aid for aid, _, a in queued if not a.restarts_pc]
        self._report_skipped(
            "restart_decision",
            "The report or the audit record could not be written, so the actions that restart Windows were skipped",
            "restart_record_lost_skipped", [f"{m.module_id}/{a.id}" for m, a in skipped],
            [a.label(self.settings.language) for _, a in skipped], self._append_console,
        )
        self._run_next()

    def _report_skipped(
        self, kind: str, why: str, text_key: str, subjects: list[str], names: list[str], append_console,
    ) -> None:
        self._log_system_event(
            kind, 0, f"{why}: {', '.join(subjects)}.",
            subject=subjects[0], subjects=subjects if len(subjects) > 1 else None, decision="skip",
        )
        if self._closed:
            return
        text = self._t(text_key).format(actions=", ".join(names))
        append_console(text)
        confirm_dialog.notify(self, self._t("app_title"), text, language=self.settings.language, warning=True)

    def _take_snapshot(self) -> dict:
        # GUI thread, at batch start and end - snapshot.py keeps it bounded
        # (time-budgeted folder walks, no process spawns) and never raises.
        # The state checks known so far ride along (G09): the report compares
        # them with the last visit to show what Windows turned back.
        return snapshot.take_snapshot(disk_usage=shutil.disk_usage, checks=self._check_results)

    def _on_cancel_clicked(self) -> None:
        self._cancel_requested = True
        self._queue = []
        self.cancel_button.setEnabled(False)
        if self._batch_active:
            # A running PowerShell step can take a while to stop.
            text = self._t("batch_cancelling")
            self._append_console(text)
            self.statusBar().showMessage(text)
            _announce_to_screen_reader(self, text)
            self._refresh_progress_label()
        if self._runner is not None:
            self._runner.cancel()
        # G7: the batch's restore point can take its whole 120 s timeout;
        # _on_restore_point_checked then ends the batch (_cancel_requested).
        if _thread_running(self._pending_restore_point_runner):
            self._pending_restore_point_runner.request_cancel()
        # G21: a card's Preview holds Run off - Cancel stops it too.
        if self._preview_runner is not None:
            self._preview_runner.cancel()

    def _refresh_progress_label(self) -> None:
        """The run bar while a batch runs: which action, and for how long."""
        if self._cancel_requested:
            text = self._t("batch_cancelling")
        else:
            text = self._find_action(self._current_action_id)[1].label(self.settings.language)
            started = self._action_start_times.get(self._current_action_id)
            if started is not None:
                text += f" · {_elapsed_text(time.monotonic() - started)}"
        self.progress_label.setText(text)
        self.progress_label.setToolTip(text)
        self.progress_label.setVisible(True)

    def _undo_text(self, action: ActionDef) -> str:
        return self._t("undo_chip_yes" if action.has_undo else "undo_chip_no")

    def _action_accessible_name(self, action: ActionDef, status_text: str = "") -> str:
        # "riziko"/"risk" translated - Narrator reads the whole name in the
        # UI language, and a lone English word mid-sentence is jarring.
        name = f"{action.label(self.settings.language)} — {self._t('a11y_risk')}: {self._risk_text(action.risk, glyph=False)}"
        if action.risk != RiskLevel.SAFE:
            name += f", {self._undo_text(action)}"
        if status_text:
            name += f", {status_text}"
        return name

    def _set_action_status(self, action_id: str, state: str, text: str) -> None:
        label = self._action_status_labels.get(action_id)
        if label is not None:
            label.setText(text)
            label.setProperty("state", state)
            label.style().unpolish(label)
            label.style().polish(label)
        checkbox = self._action_checkboxes.get(action_id)
        if checkbox is not None:
            _, action = self._find_action(action_id)
            checkbox.setAccessibleName(self._action_accessible_name(action, text))

    def _on_action_tick(self) -> None:
        # "RUNNING (12.0s)" on the card of the action running now (item 2) -
        # tells "still working" from "stuck" on a minutes-long DISM/SFC.
        if self._closed:
            self._action_tick_timer.stop()
            return
        # The label only: re-setting the checkbox's accessible name every
        # second would make a screen reader re-announce the row.
        now = time.monotonic()
        for action_id, started in self._action_start_times.items():
            label = self._action_status_labels.get(action_id)
            text = f"{self._t('status_running')} ({_elapsed_text(now - started)})"
            if label is None:
                continue
            if label.property("state") != "running":
                # A language toggle rebuilt the card mid-action.
                self._set_action_status(action_id, "running", text)
            else:
                label.setText(text)
        if self._batch_active and self._current_action_id:
            self._refresh_progress_label()

    def _batch_start_blocked(self) -> bool:
        # A batch is running, the previous batch's report is still being
        # written (see _run_next) or an update is downloading.
        # A card's Preview (item 6) also holds a batch off - both would write
        # into the one console at once.
        return (
            self._batch_active or self._update_in_progress or self._report_runner is not None
            or self._preview_runner is not None
        )

    def run_selected_actions(self, *, force_real: bool = False) -> None:
        # force_real (keyword-only, so clicked(bool) can't set it): the
        # dashboard's Analyze runs its all-SAFE checks for real in DRY-RUN
        # mode too (G1) - a dry run of a read-only check finds nothing.
        # Mid-batch re-entry (the dashboard's Analyze button, a direct call)
        # would overwrite _queue, reset _cancel_requested - un-cancelling a
        # batch whose Cancel was clicked during its restore point - and start
        # a second ActionRunner alongside the running one.
        if self._batch_start_blocked():
            return
        resuming, self._resuming = self._resuming, None
        self._batch_dry_run = bool(self.settings.dry_run) and not force_real
        queue = [aid for aid, cb in self._action_checkboxes.items() if cb.isChecked()]
        # Research G03: an action that restarts Windows at once runs last, so
        # it cuts nothing off - and only after the report and undo.ps1 exist.
        queue = batch_resume.order_restarting_last(queue, lambda aid: self._find_action(aid)[1].restarts_pc)
        # Research G05: per-item actions ask which items first - the review
        # screen then shows what was picked. A continued batch (G03) keeps
        # the picks made before the restart.
        queue = self._choose_items(queue, picked=resuming.items if resuming is not None else None)
        if queue is None:
            return
        self._reviewed_warnings = {}
        # Per batch, like the restore point: set only by this batch's review.
        self._hive_backup_requested = False
        self._hive_backup_attempted = False
        self._backup_states = {"restore_point": "declined", "hive_backup": "declined"}
        if queue and (not self._batch_dry_run or resuming is not None):
            # A DRY-RUN changes nothing, so it gets neither the pre-flight
            # nor a confirmation - only a real batch is reviewed, once. A
            # continued batch is always confirmed again: nothing runs by
            # itself after a restart.
            queue = self._review_batch(queue, resuming=resuming)
            if queue is None:
                return
        self._pre_restart_prepared = set()
        self._resume_saved_for = ""
        self._restart_needed_after = ""
        self._restart_report_path = None
        self._restarting = False
        if resuming is not None and queue:
            # Consumed once the continued batch starts; declining it on the
            # review screen leaves it for another try until it goes stale.
            batch_resume.discard_pending(self.state_dir)
            self._log_system_event(
                "resumed_after_reboot", 0,
                f"Continuing the batch after a restart ({len(queue)} action(s): {', '.join(queue)}).",
                subject=self._restart_subject(resuming.restart_after), dry_run=self._batch_dry_run,
            )
        self._queue = queue
        self._queue_total = len(self._queue)
        self._restore_point_attempted = False
        self._undo_lost = False
        self._batch_results = []
        self._failure_hints = {}
        self._action_durations = {}
        self._eta_history = self._load_eta_history()
        self._summary_dialog = None
        self._cancel_requested = False
        self._run_done_text = ""
        self._last_report_path = None
        for action_id in self._queue:
            self._set_action_status(action_id, "", "")
        if self._queue:
            self._batch_active = True
            self._batch_started_at = time.monotonic()
            self._keep_awake.acquire()
            # A continued batch compares against the PC as it was before its
            # first half - one report for the whole job.
            if resuming is not None and resuming.snapshot_before:
                self._snapshot_before = resuming.snapshot_before
            else:
                self._snapshot_before = self._take_snapshot()
            self._show_console()
            if force_real and self.settings.dry_run:
                self._append_console(self._t("dashboard_analyze_real_note"))
            self.run_button.setEnabled(False)
            self.dashboard_analyze_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.mode_switch.setEnabled(False)
            self.restart_admin_button.setEnabled(False)
            self.progress_bar.setMaximum(self._queue_total)
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(True)
            self._sync_run_bar()
        self._run_next()

    def resume_batch(self, pending: batch_resume.PendingBatch) -> None:
        """Continues a batch saved before a restart (research G03). main.py
        asked the technician first; this selects what was left and opens the
        review screen - the batch starts only when it is confirmed there."""
        job = pending.job
        self._set_job(job.get("technician") or self.settings.technician_name, job.get("client", ""), job.get("note", ""))
        # Same run_id: undo.ps1 is rewritten for it, so it must keep the
        # first half's steps (and the hive backups it points to) - also when
        # nothing is continued below and another batch runs in this window.
        if not undo.saved_steps_verified(self.state_dir, self.run_id, list(reversed(pending.undo_steps))):
            self._undo_steps_verified = False
        self._undo_steps = list(pending.undo_steps) + self._undo_steps
        self._irreversible_actions = list(pending.irreversible) + self._irreversible_actions
        # Saved relative to the state dir, so a new USB drive letter after
        # the restart is followed; one that is still missing is said aloud -
        # undo.ps1 would point at a backup that is not there.
        hive_backups = batch_resume.hive_paths_on_load(self.state_dir, pending.hive_backups)
        missing_hives = [str(path) for path in hive_backups if not path.exists()]
        if missing_hives:
            self._log_system_event(
                "resume_hive_backup_missing", None,
                f"Registry hive backup of the first half not found: {', '.join(missing_hives)}.",
            )
            self._append_console(self._t("resume_hive_backup_missing").format(paths=", ".join(missing_hives)))
        self._hive_backups = hive_backups + self._hive_backups
        if self._batch_start_blocked():
            return
        known = [aid for aid in pending.action_ids if aid in self._action_checkboxes]
        missing = [aid for aid in pending.action_ids if aid not in self._action_checkboxes]
        if missing:
            # An update between the halves dropped or renamed an action.
            self._log_system_event(
                "resume_skipped", None,
                f"Not in this version's catalog, not continued: {', '.join(missing)}.",
            )
        if not known:
            batch_resume.discard_pending(self.state_dir)
            return
        self._resume_mode_note = ""
        if self.settings.dry_run != pending.dry_run:
            # The continued batch runs in the mode of its first half - but
            # never silently: the review screen says the mode was switched.
            self._on_dry_run_toggled(pending.dry_run)
            self._resume_mode_note = "review_note_resumed_dry_run" if pending.dry_run else "review_note_resumed_real_run"
            self._append_console(self._t(self._resume_mode_note))
        self._apply_selection(list(self._action_checkboxes), "none")
        for action_id in known:
            self._action_checkboxes[action_id].setChecked(True)
        self._resuming = pending
        self.run_selected_actions()
        # A review that was cancelled (or never shown) leaves the selection
        # in place for the technician, but never a stale "resuming" flag.
        self._resuming = None
        self._resume_mode_note = ""

    def _preflight_busy_tasks(self) -> list[str]:
        # System-changing jobs of this window that would run side by side
        # with the batch (two package/servicing operations at once fail in
        # confusing ways), and an update replacing the install right now.
        tasks = []
        if _thread_running(self._winget_update_runner):
            tasks.append(self._t("update_busy_winget_update"))
        if _thread_running(self._uninstall_runner):
            tasks.append(self._t("update_busy_uninstall"))
        if _thread_running(self._pending_panel_restore_point_runner):
            # A panel's restore point (G01): the batch's own would collide
            # with it - Windows makes one checkpoint at a time.
            tasks.append(self._t("update_busy_restore_point"))
        if update_swap.update_mutex_present():
            tasks.append(self._t("preflight_busy_update"))
        return tasks

    def _preflight_probes(self) -> preflight.Probes:
        return preflight.system_probes(is_admin=lambda: self.is_admin, busy_tasks=self._preflight_busy_tasks)

    def _ask_batch_review(self, review: BatchReview) -> ReviewDecision:
        # Its own method so a test can replace the whole screen; the dialog
        # itself is driven through BatchReviewDialog.exec in the GUI tests.
        return BatchReviewDialog(review, parent=self).ask()

    def _probe_disk_health(self, probe) -> tuple[list | None, bool]:
        """Runs the disk health probe on a worker thread behind a busy
        dialog with Cancel; returns (verdicts, cancelled). The GUI stays
        responsive meanwhile - the probe can take up to
        disk_health.PROBE_TIMEOUT_SEC when the storage stack hangs, which
        a dying disk's often does. Tests inject `probe` via Probes.disk_health."""
        return self._run_in_background(
            probe, self._t("preflight_disk_probe_running").format(seconds=disk_health.PROBE_TIMEOUT_SEC),
            self._t("preflight_disk_probe_cancel"),
        )

    def _run_in_background(self, func, text: str, cancel_text: str, on_cancel=None) -> tuple[object, bool]:
        """func() on a worker thread behind a busy dialog with Cancel;
        returns (result, cancelled). The GUI stays responsive meanwhile.
        on_cancel runs when the technician cancels (e.g. kills the process
        func is waiting on); the thread itself is left to finish."""
        self._disk_health_runners = [r for r in self._disk_health_runners if _thread_running(r)]
        results: list = []
        loop = QEventLoop()
        runner = _DiskHealthProbeRunner(func, results, parent=self)
        # Queued on purpose: a probe that finishes before loop.exec() starts
        # must still quit the loop (a direct quit() before exec() is lost).
        runner.finished.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
        dialog = QProgressDialog(text, cancel_text, 0, 0, self)
        dialog.setWindowTitle(self._t("app_title"))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        # The Cancel button emits canceled; Esc / the title bar's close
        # reject the dialog instead - both mean the same "not now".
        cancel_asked: list[bool] = []
        for signal in (dialog.canceled, dialog.rejected):
            signal.connect(lambda: cancel_asked.append(True))
            signal.connect(loop.quit)
        self._disk_health_runners.append(runner)
        runner.start()
        dialog.show()
        loop.exec()
        # A verdict that arrived together with the click still counts.
        cancelled = bool(cancel_asked) and not results
        dialog.close()
        dialog.deleteLater()
        if cancelled:
            if on_cancel is not None:
                on_cancel()
            return None, True
        return (results[0] if results else None), False

    def _list_items(self, action: ActionDef) -> tuple[list | None, bool]:
        """(items or None when the listing failed, cancelled) - research G05."""
        holder: list = []

        def cancel() -> None:
            for run in holder:
                run.cancel()

        return self._run_in_background(
            lambda: action_service.list_items(action, self.target_user, holder),
            self._t("items_listing").format(action=action.label(self.settings.language)),
            self._t("preflight_disk_probe_cancel"), on_cancel=cancel,
        )

    def _ask_items(self, action: ActionDef, listed: list) -> list[str] | None:
        # Its own method so a test can answer it; the dialog itself is
        # driven through ItemsDialog in the GUI tests.
        label = action.label(self.settings.language)
        dialog = ItemsDialog(
            self._t("items_dialog_title").format(action=label), self._t("items_dialog_intro"), listed,
            {
                "select_all": self._t("items_select_all"), "select_none": self._t("items_select_none"),
                "ok": self._t("dialog_ok"), "cancel": self._t("dialog_cancel"),
            }, language=self.settings.language, parent=self,
        )
        try:
            return dialog.ask()
        finally:
            dialog.deleteLater()

    def _choose_items(self, queue: list[str], picked: dict[str, list[str]] | None = None) -> list[str] | None:
        """Research G05: lists the items of every per-item action in the
        queue and asks which of them to use. Returns the queue without the
        actions that got nothing to work on, or None when the technician
        cancelled the batch. `picked`: ids chosen before a restart (G03) -
        such an action is not asked again, it keeps the ones still listed."""
        picked = picked or {}
        self._selected_items = {}
        result: list[str] = []
        for action_id in queue:
            module, action = self._find_action(action_id)
            if not action.items_command:
                result.append(action_id)
                continue
            label = action.label(self.settings.language)
            listed, cancelled = self._list_items(action)
            if cancelled or self._closed:
                return None
            if listed is None:
                self._append_console(self._t("items_list_failed").format(action=label))
                continue
            if not listed:
                self._append_console(self._t("items_none_found").format(action=label))
                continue
            present = {item.id for item in listed}
            if picked.get(action_id):
                # The restart may have removed some (a disabled entry that
                # is gone now) - the rest keep the earlier answer.
                chosen = [i for i in picked[action_id] if i in present]
            else:
                chosen = self._ask_items(action, listed)
                if chosen is None or self._closed:
                    return None
            try:
                chosen = items_mod.check_ids(chosen, allowed=present)
            except items_mod.ItemsError:
                chosen = []
            if not chosen:
                self._append_console(self._t("items_none_chosen").format(action=label))
                continue
            self._selected_items[action_id] = chosen
            result.append(action_id)
        return result

    def _items_notes(self, queue: list[str]) -> tuple[str, ...]:
        """What the review screen says about the items picked (G05)."""
        notes = []
        for action_id in queue:
            chosen = self._selected_items.get(action_id)
            if chosen:
                notes.append(self._t("review_note_items").format(
                    action=self._action_label(action_id), count=len(chosen), items=", ".join(chosen),
                ))
        return tuple(notes)

    def _restart_subject(self, action_id: str) -> str:
        try:
            module, _ = self._find_action(action_id)
        except KeyError:
            return action_id
        return f"{module.module_id}/{action_id}"

    def _action_label(self, action_id: str) -> str:
        return self._find_action(action_id)[1].label(self.settings.language)

    def _restart_notes(self, queue: list[str], resuming: batch_resume.PendingBatch | None) -> tuple[str, ...]:
        """What the review screen says about restarts in this batch (G03)."""
        notes = []
        if resuming is not None:
            notes.append(self._t("review_note_resumed").format(count=len(queue)))
            if self._resume_mode_note:
                notes.append(self._t(self._resume_mode_note))
        restarting = [aid for aid in queue if self._find_action(aid)[1].restarts_pc]
        if restarting:
            notes.append(self._t("review_note_restarts_last").format(
                actions=", ".join(self._action_label(aid) for aid in restarting),
            ))
        split = batch_resume.plan_restart_split(
            queue,
            lambda aid: self._find_action(aid)[1].restarts_pc,
            lambda aid: self._find_action(aid)[1].restart_before_next,
        )
        if split.waiting_ids:
            notes.append(self._t("review_note_waits_for_restart").format(
                action=self._action_label(split.restart_action_id),
                actions=", ".join(self._action_label(aid) for aid in split.waiting_ids),
                hours=int(batch_resume.MAX_RESUME_AGE.total_seconds() // 3600),
            ))
        return tuple(notes)

    def _review_batch(self, queue: list[str], resuming: batch_resume.PendingBatch | None = None) -> list[str] | None:
        """Pre-flight + the one review screen (research G11/G12). Returns
        the queue to run - without the declined actions - or None when the
        technician cancelled the batch."""
        items = [self._find_action(aid) for aid in queue]
        profile = preflight.profile_for(items)
        probes = self._preflight_probes()
        if profile.stresses_disk:
            verdicts, cancelled = self._probe_disk_health(probes.disk_health)
            if cancelled or self._closed:
                # Cancel on the busy dialog = "not now": the batch does not
                # start (skipping the probe would silently skip the G13 gate).
                outcome = (
                    "Technician cancelled the batch before the review screen." if cancelled
                    else "The window was closed before the review screen."
                )
                self._log_system_event(
                    "batch_review", None, f"Pre-flight: disk health check cancelled. {outcome}", decision="cancelled",
                    dry_run=self._batch_dry_run,
                )
                return None
            probes = dataclasses.replace(probes, disk_health=lambda: verdicts)
        result = preflight.run_preflight(profile, probes)
        review = build_review(
            items, result, self.settings.language,
            hive_backup_bytes=hive_backup.estimate_bytes() if any(a.risk == RiskLevel.DESTRUCTIVE for _, a in items) else None,
            notes=self._restart_notes(queue, resuming) + self._items_notes(queue),
            estimate_seconds=sum(self._load_eta_history().get(aid, 0.0) for aid in queue),
            info=(self._target_user_sentence()[1],) if self.target_user.differs else (),
        )
        if not review.needs_confirmation:
            return queue
        decision = self._ask_batch_review(review)
        if self._closed and decision.confirmed:
            # The window went away behind the modal screen - a batch must
            # never start now (it would run unlogged and outlive the app).
            decision = ReviewDecision(confirmed=False, declined=[i for i in review.items if i.warning_text])
        issues_text = "\n".join(issue.text(self.settings.language) for issue in result.issues)
        if not decision.confirmed:
            outcome, decision_value = "Technician cancelled the batch on the review screen.", "cancelled"
        elif decision.overrode_blockers:
            outcome, decision_value = "Technician confirmed the batch and overrode the pre-flight blockers.", "override"
        else:
            outcome, decision_value = "Technician confirmed the batch on the review screen.", "confirmed"
        if decision.confirmed and decision.hive_backup:
            outcome += " Full registry hive backup requested before the first DESTRUCTIVE action."
        # The pre-flight result and the answer go on record either way - an
        # override is exactly what a later dispute is about.
        self._log_system_event(
            "batch_review", 0 if decision.confirmed else None, f"{result.summary()} {outcome}",
            warned=bool(result.issues), warning_text=issues_text, decision=decision_value,
            dry_run=self._batch_dry_run,
        )
        for item in decision.declined:
            # Same record as a "No" in the old per-action box (research-reporting.md F2).
            self._log_system_event(
                "risk_declined", None, "Technician declined the risk confirmation - action not run.",
                risk=item.risk.value, warned=True, warning_text=item.warning_text,
                subject=item.subject, decision="declined", dry_run=self._batch_dry_run,
            )
        if not decision.confirmed:
            return None
        declined_ids = {item.action_id for item in decision.declined}
        self._hive_backup_requested = decision.hive_backup
        # SAFE actions were reviewed too (with no text to quote).
        self._reviewed_warnings = {
            item.action_id: item.warning_text for item in review.items if item.action_id not in declined_ids
        }
        return [aid for aid in queue if aid not in declined_ids]

    def _on_report_ready(self, html_path: Path | None, write_failed: bool) -> None:
        self._report_runner = None
        if html_path is not None:
            self._report_written = True
        # The batch is over (report written or not): sleep is allowed again.
        self._keep_awake.release()
        if not self._closed:
            self._apply_run_button_dry_run_tint()
            self.dashboard_analyze_button.setEnabled(True)
            self.mode_switch.setEnabled(True)
            self.restart_admin_button.setEnabled(True)
            if write_failed:
                self._report_write_failure()
        self._refresh_dashboard()
        if not self._closed:
            self._notify_batch_finished()
        if html_path is not None and not self._closed:
            # batch_done_message says "the report is ready" - only
            # true on this branch.
            ok_count = sum(1 for _, code in self._batch_results if code == 0)
            _announce_to_screen_reader(self, self._t("batch_done_message").format(
                ok=ok_count, failed=len(self._batch_results) - ok_count,
            ))
            # W5: the summary dialog is no longer the one chance to reach the
            # report and the failed actions - the run bar keeps them.
            self._last_report_path = html_path
            self._run_done_text = self._t("shell_run_done").format(
                ok=ok_count, failed=len(self._batch_results) - ok_count)
            self._sync_run_bar()
            self._show_batch_summary(html_path)
        if self._restart_needed_after and not self._closed:
            self._notify_restart_needed()
        self._run_pending_report_refresh()

    def _notify_restart_needed(self) -> None:
        # Own method so a test can see it without a real modal box.
        pending = batch_resume.load_pending(self.state_dir)
        count = len(pending.action_ids) if pending is not None else 0
        text = self._t("restart_needed_to_continue").format(
            action=self._action_label(self._restart_needed_after), count=count,
        )
        self._append_console(text)
        confirm_dialog.notify(self, self._t("app_title"), text, language=self.settings.language)

    def _app_dir_intact(self) -> bool:
        # Cheap existence check, not a deep scan - Modules/ is the canary
        # because it's the one directory every action's own catalog lives
        # in, so its disappearance is as clear a sign as any that the app's
        # install folder was wiped out from under the running process.
        app_dir = paths.get_base_dir()
        return app_dir.exists() and (app_dir / "Modules").exists()

    def _run_next(self) -> None:
        if not self._queue:
            if self._batch_active:
                self._batch_active = False
                self._log_batch_duration()
                self._batch_started_at = None
                # A confirmation covers this batch only, never a later run.
                self._reviewed_warnings = {}
                if not self._closed:
                    # run/language stay disabled until the report is written
                    # (_on_report_ready): a second batch now would append to
                    # the audit log the report thread is reading and race it
                    # for the same report files.
                    self.cancel_button.setEnabled(False)
                    self.progress_bar.setValue(self._queue_total)
                    self.progress_bar.setVisible(False)
                    self.progress_label.setVisible(False)
                    self._apply_selection(list(self._action_checkboxes), "none")
                    self._update_status_bar()
                if self._restarting and self._restart_report_path is not None:
                    # Windows is restarting (a restarts_pc action succeeded):
                    # the report written right before it stays the final one
                    # - rewriting it now could be cut off half-way. The
                    # action's own result is in the audit log, and a
                    # continued batch writes the full report under the same
                    # run_id.
                    self._on_report_ready(self._restart_report_path, False)
                    return
                snapshot_after = self._take_snapshot()
                self._snapshot_after = snapshot_after
                report_args = (
                    self.state_dir,
                    self.run_id,
                    self.modules,
                    self.settings.language,
                    self._snapshot_before,
                    snapshot_after,
                )
                report_kwargs = {
                    "job": self._job_info(), "storage_fallback": self._storage_fallback,
                    "redact": self.settings.redact_for_client,
                    "branding": self.settings.branding_info(),
                }
                if self._closed:
                    # closeEvent has already waited on every runner, so a
                    # thread started now could outlive the window (Qt aborts
                    # on a destroyed running QThread) - with no UI left to
                    # stall, just write the report here.
                    try:
                        html_path, _ = report.generate_report(*report_args, **report_kwargs)
                    except OSError:
                        self._on_report_ready(None, True)
                    else:
                        self._on_report_ready(html_path, False)
                    return
                runner = report.ReportRunner(*report_args, **report_kwargs, parent=self)
                runner.result_ready.connect(self._on_report_ready)
                self._report_runner = runner
                runner.start()
            return
        if not self._app_dir_intact():
            # The app's own install folder (or its Modules/ subfolder) has
            # vanished since this batch started - something external wiped
            # it out from under the running process. Continuing would only
            # dispatch further actions against a filesystem state nobody can
            # reason about, and would keep masking exactly this kind of
            # incident: append_entry() happily recreates a missing Logs/ dir
            # before writing, so a silently-continuing batch leaves almost no
            # trace of when/what actually went missing. Stop now instead.
            self._queue = []
            entry = make_entry(
                "_system",
                "integrity_guard",
                "",
                1,
                "App base directory or Modules/ folder was missing before dispatching the next "
                "queued action - batch stopped for safety.",
                self._batch_dry_run,
                self.run_id,
                **self.target_user.audit_fields(),
            )
            try:
                append_entry(self.state_dir, self.run_id, entry)
            except OSError:
                pass
            if not self._closed:
                confirm_dialog.notify(self, self._t("app_title"), self._t("batch_stopped_app_dir_missing"), language=self.settings.language, warning=True)
            self._run_next()
            return
        action_id = self._queue.pop(0)
        module, action = self._find_action(action_id)
        position = self._queue_total - len(self._queue)
        if not self._closed:
            running_text = self._t("status_bar_running").format(
                pos=position, total=self._queue_total, label=action.label(self.settings.language)
            )
            self.statusBar().showMessage(running_text)
            _announce_to_screen_reader(self, running_text)
            self._current_action_id = action_id
            self._refresh_progress_label()
            self.progress_bar.setValue(position - 1)
            self._update_progress_eta([action_id, *self._queue])

        if self._undo_lost and not self._batch_dry_run and self._needs_undo_script(module, action):
            self._skip_without_undo(module, action)
            return
        needs_restore_point = preflight.needs_restore_point(module, action)
        if needs_restore_point and not self._restore_point_attempted and not self._batch_dry_run:
            panel_runner = self._pending_panel_restore_point_runner
            if _thread_running(panel_runner):
                # Pre-flight refuses a batch while a panel's restore point
                # runs, and panels refuse one during a batch - this is the
                # last line: never two checkpoints at once. Wait for it -
                # polled, since its finished signal may already have fired
                # between the check and a connect.
                self._queue.insert(0, action_id)
                QTimer.singleShot(500, self._run_next)
                return
            self._restore_point_attempted = True
            if not self._write_undo_script(force=True):
                self._skip_without_undo(module, action)
                return
            rp_runner = restore_point.RestorePointRunner(f"PortableFix {self.run_id}", parent=self)
            rp_runner.result_ready.connect(
                lambda success, detail, info, m=module, a=action: self._on_restore_point_checked(success, detail, m, a, info)
            )
            self._pending_restore_point_runner = rp_runner
            if not self._closed:
                # Checkpoint-Computer can take minutes and prints nothing:
                # say so, and show a busy bar instead of a frozen one.
                self._append_console(self._t("panel_restore_point_running"))
                self.statusBar().showMessage(self._t("panel_restore_point_running"))
                self.progress_bar.setRange(0, 0)
                self._watch_restore_point_elapsed(rp_runner, self._append_console)
            rp_runner.start()
            return

        self._proceed_to_action(module, action)

    def _proceed_to_action(self, module: ModuleDef, action: ActionDef) -> None:
        # After the restore point: the requested hive backup (G24) is written
        # right before the batch's first DESTRUCTIVE action - not earlier, so
        # it holds the state that action is about to change.
        if (
            action.risk == RiskLevel.DESTRUCTIVE
            and self._hive_backup_requested
            and not self._hive_backup_attempted
            and not self._batch_dry_run
            and not self._closed
        ):
            self._hive_backup_attempted = True
            dest = hive_backup.backup_dir(self.state_dir, self.run_id)
            self._append_console(self._t("hive_backup_running").format(path=dest))
            runner = hive_backup.HiveBackupRunner(dest, parent=self)
            runner.result_ready.connect(
                lambda success, detail, result, m=module, a=action: self._on_hive_backup_finished(success, detail, result, m, a)
            )
            self._pending_hive_backup_runner = runner
            runner.start()
            return
        self._dispatch_action(module, action)

    def _on_hive_backup_finished(self, success: bool, detail: str, result, module: ModuleDef, action: ActionDef) -> None:
        dest = getattr(result, "dest_dir", None)
        subject = f"{module.module_id}/{action.id}"
        if success:
            output = f"Registry hive backup saved: {dest} ({', '.join(h + hive_backup.HIVE_FILE_SUFFIX for h in hive_backup.HIVES)})."
        else:
            output = f"Registry hive backup failed: {detail}" if detail else "Registry hive backup failed."
        self._log_system_event(
            "hive_backup", 0 if success else 1, output,
            command=hive_backup.command_text(dest) if dest is not None else "", subject=subject,
        )
        if success and dest is not None:
            self._hive_backups.append(Path(dest))
            self._write_undo_script()
        if self._cancel_requested:
            # Cancel (or a close) came while reg save ran - like the restore
            # point, the action it was guarding must never run.
            self._run_next()
            return
        if not self._closed:
            self._append_console(
                self._t("hive_backup_done").format(path=dest) if success else self._t("hive_backup_failed_console")
            )
        if self._undo_lost:
            self._skip_without_undo(module, action)
            return
        if success:
            self._backup_states["hive_backup"] = "done"
        else:
            proceed = confirm_dialog.ask(
                self, self._t("app_title"), self._t("hive_backup_failed_confirm"),
                self._t("confirm_without_backup"), cancel_text=self._t("confirm_skip_irreversible"),
                language=self.settings.language, live=True,
            )
            self._log_system_event(
                "hive_backup_decision", 0,
                "Technician chose to continue without the registry hive backup." if proceed
                else "Technician declined to continue without the registry hive backup - DESTRUCTIVE actions skipped.",
                warned=True, warning_text=self._t("hive_backup_failed_confirm"),
                subject=subject, decision="proceed" if proceed else "skip",
            )
            if not proceed:
                # The backup guarded the DESTRUCTIVE actions only - the rest
                # of the batch keeps its restore point and runs.
                self._queue = [
                    aid for aid in self._queue if self._find_action(aid)[1].risk != RiskLevel.DESTRUCTIVE
                ]
                self._run_next()
                return
            self._backup_states["hive_backup"] = "declined_confirmed"
        self._dispatch_action(module, action)

    def _on_restore_point_checked(
        self, success: bool, detail: str, module: ModuleDef, action: ActionDef, info: dict | None = None,
    ) -> None:
        subject = f"{module.module_id}/{action.id}"
        self._log_restore_point_result(success, detail, info, subject)
        if not self._closed:
            self.progress_bar.setRange(0, self._queue_total)
            self.progress_bar.setValue(self._queue_total - len(self._queue) - 1)
        if self._cancel_requested:
            # Cancel was clicked while the restore point was still being
            # created - the action it was guarding must never run, and
            # _on_cancel_clicked already emptied the queue.
            self._run_next()
            return
        if success:
            self._backup_states["restore_point"] = "done"
        else:
            self._append_console(self._t("restore_point_failed_hint"))
            proceed = confirm_dialog.ask(
                self, self._t("facts_restore_point"), self._restore_point_failed_text(),
                self._t("confirm_without_restore_point"), cancel_text=self._t("confirm_skip_high_risk"),
                language=self.settings.language, live=True,
            )
            # "Continue without a safety net" is exactly what a later dispute
            # is about - record the answer explicitly (research-reporting.md F3).
            self._log_system_event(
                "restore_point_decision", 0,
                "Technician chose to continue without a restore point." if proceed
                else "Technician declined to continue without a restore point - high-risk actions skipped.",
                warned=True, warning_text=self._t("restore_point_failed_confirm"),
                subject=subject, decision="proceed" if proceed else "skip",
            )
            if not proceed:
                self._skip_high_risk_actions_in_queue()
                self._run_next()
                return
            self._backup_states["restore_point"] = "declined_confirmed"
        self._proceed_to_action(module, action)

    def _log_restore_point_result(
        self, success: bool, detail: str, info: dict | None, subject: str, subjects: list[str] | None = None,
    ) -> None:
        # One record for every restore point, the batch's and a panel's (G01).
        # info: the created point's identity (restore_point.parse_restore_point_output),
        # {} / None when it could not be looked up.
        sequence = (info or {}).get("sequence_number") if success else None
        output = "System Restore Point created." if success else (
            f"System Restore Point creation failed: {detail}" if detail else "System Restore Point creation failed."
        )
        if sequence is not None:
            output = f"System Restore Point created (#{sequence})."
        self._log_system_event(
            "restore_point", 0 if success else 1, output,
            command=f"Checkpoint-Computer -Description 'PortableFix {self.run_id}'",
            subject=subject, restore_point_sequence=sequence,
            restore_point_created=(info or {}).get("creation_time", "") if success else "",
            subjects=subjects,
        )

    def _log_system_event(self, action_id: str, exit_code: int | None, output: str, **fields) -> None:
        self._append_system_entry(self._system_entry(action_id, exit_code, output, **fields))

    def _system_entry(self, action_id: str, exit_code: int | None, output: str, **fields):
        # Safety facts about the run (restore point, the technician's answers
        # to safety prompts) go in the same audit log as the actions, under
        # the "_system" module report.py lists in its safety section.
        # A batch's records carry the batch's own mode: "Analyze this PC"
        # runs for real in DRY-RUN mode (G1). The review screen, before
        # _batch_active is set, passes dry_run itself.
        dry_run = fields.pop("dry_run", self._batch_dry_run if self._batch_active else self.settings.dry_run)
        return make_entry(
            "_system", action_id, fields.pop("command", ""), exit_code, output,
            dry_run, self.run_id, elevated=self.is_admin,
            **{**self.target_user.audit_fields(), **fields},
        )

    def _append_system_entry(self, entry) -> bool:
        try:
            append_entry(self.state_dir, self.run_id, entry)
        except OSError:
            if not self._closed:
                self._report_write_failure()
            return False
        return True

    def _save_resume(self, restart_action_id: str) -> bool:
        """Saves what is still queued to the resume file (G03). False when
        it could not be written - the technician is told the rest must be
        started by hand."""
        pending = batch_resume.PendingBatch(
            run_id=self.run_id,
            action_ids=list(self._queue),
            dry_run=self._batch_dry_run,
            restart_after=restart_action_id,
            job=self._job_info(),
            undo_steps=list(self._undo_steps),
            irreversible=list(self._irreversible_actions),
            hive_backups=batch_resume.saved_hive_paths(self.state_dir, self._hive_backups),
            items={aid: list(self._selected_items[aid]) for aid in self._queue if self._selected_items.get(aid)},
            snapshot_before=self._snapshot_before,
        )
        try:
            batch_resume.save_pending(self.state_dir, pending)
        except OSError:
            if not self._closed:
                self._append_console(self._t("resume_save_failed"))
            return False
        self._resume_saved_for = restart_action_id
        return True

    def _restart_pending_entry(self, module: ModuleDef, action: ActionDef, saved: bool, immediate: bool):
        waiting = ", ".join(self._queue)
        if immediate:
            output = f"{action.id} restarts Windows immediately - report and undo.ps1 written before it runs."
        else:
            output = f"{action.id} succeeded and needs a restart before the rest of the batch - batch stopped."
        if self._queue:
            output += (
                f" Saved to continue after the restart: {waiting}." if saved
                else f" Could not save the rest of the batch ({waiting}) - start it again by hand after the restart."
            )
        return self._system_entry(
            "restart_pending", 0, output, risk=action.risk.value, subject=f"{module.module_id}/{action.id}",
        )

    def _prepare_for_restart(self, module: ModuleDef, action: ActionDef) -> None:
        """Before an action that restarts Windows at once (G03): undo.ps1 is
        written first, then what is still queued goes to the resume file, and
        the report and the audit record are written. The action does not run
        when undo.ps1, the report or the audit record could not be written."""
        if not self._write_undo_script(force=True):
            self._skip_without_undo(module, action)
            return
        self._pre_restart_prepared.add(action.id)
        saved = self._save_resume(action.id) if self._queue else False
        # In the report already, in the audit log only once that is written.
        entry = self._restart_pending_entry(module, action, saved, immediate=True)
        # The PC may not come back to this process: the time so far goes in
        # the report written now.
        self._log_batch_duration()
        self._append_console(self._t("restart_writing_report").format(action=action.label(self.settings.language)))
        # Everything up to this point, snapshot included - the PC may not
        # come back to this process.
        self._snapshot_after = self._take_snapshot()
        runner = report.ReportRunner(
            self.state_dir, self.run_id, self.modules, self.settings.language,
            self._snapshot_before, self._snapshot_after,
            job=self._job_info(), storage_fallback=self._storage_fallback,
            redact=self.settings.redact_for_client, branding=self.settings.branding_info(), parent=self,
            pending_entry=dataclasses.asdict(entry),
        )
        runner.result_ready.connect(
            lambda html_path, write_failed, m=module, a=action, e=entry: self._on_pre_restart_report_ready(
                html_path, write_failed, m, a, e,
            )
        )
        self._report_runner = runner
        runner.start()

    def _on_pre_restart_report_ready(
        self, html_path, write_failed: bool, module: ModuleDef, action: ActionDef, entry,
    ) -> None:
        self._report_runner = None
        if write_failed and not self._closed:
            self._report_write_failure()
        if self._cancel_requested or self._closed:
            # Cancelled while the report was written: the restart never
            # comes, so there is nothing to continue after it.
            if self._resume_saved_for == action.id:
                batch_resume.discard_pending(self.state_dir)
                self._resume_saved_for = ""
            self._run_next()
            return
        # The report of a restart that is skipped here is written again at the
        # end of the batch, without it.
        if html_path is None or not self._append_system_entry(entry):
            self._skip_restart_without_record(module, action)
            return
        self._restart_report_path = html_path
        self._dispatch_action(module, action)

    def _dispatch_action(self, module: ModuleDef, action: ActionDef) -> None:
        if self._closed:
            # Never start an action (or pop its confirmation) after the
            # window is gone - it would run unlogged and outlive the app.
            return
        if action.restarts_pc and not self._batch_dry_run and action.id not in self._pre_restart_prepared:
            # A DRY-RUN only previews - nothing restarts, nothing to prepare.
            self._prepare_for_restart(module, action)
            return
        warning_text = ""
        confirmed = True
        if action.id in self._reviewed_warnings:
            # Confirmed on the batch review screen - quote what was shown there.
            warning_text = self._reviewed_warnings[action.id]
        elif self._batch_dry_run:
            # A DRY-RUN previews and changes nothing - nothing to confirm.
            pass
        elif action.risk == RiskLevel.DESTRUCTIVE:
            warning_text = f"[{action.risk.value}] {action.label(self.settings.language)}\n\n{self._t('confirm_destructive_action')}"
            # P1: what cannot be undone needs its own tick, also outside the review.
            confirmed = confirm_dialog.ask(
                self, action.label(self.settings.language), warning_text, self._t("confirm_run_this_action"),
                cancel_text=self._t("confirm_skip_it"), language=self.settings.language, risk=action.risk.value,
                acknowledge="" if action.has_undo else self._t("confirm_ack_irreversible"), live=True,
            )
        elif action.risk != RiskLevel.SAFE:
            warning_text = f"[{action.risk.value}] {action.label(self.settings.language)}\n\n{self._t('confirm_risky_action')}"
            confirmed = confirm_dialog.ask(
                self, action.label(self.settings.language), warning_text, self._t("confirm_run_this_action"),
                cancel_text=self._t("confirm_skip_it"), language=self.settings.language, risk=action.risk.value,
                acknowledge="" if action.has_undo else self._t("confirm_ack_irreversible"), live=True,
            )
        if warning_text and not confirmed:
            # A "No" is as much a part of the record as a "Yes" - without it
            # the log can't show the technician was warned and backed off
            # (research-reporting.md F2).
            self._log_system_event(
                "risk_declined", None, "Technician declined the risk confirmation - action not run.",
                risk=action.risk.value, warned=True, warning_text=warning_text,
                subject=f"{module.module_id}/{action.id}", decision="declined",
            )
            self._run_next()
            return

        # The app's own root IS %TEMP% itself, or %TEMP% is redirected via a
        # junction/symlink so a resolved-path comparison could never match
        # PowerShell's unresolved view of it - either way there's no single
        # safe child to exclude, so refuse to run the temp cleanup at all
        # rather than risk wiping the app out from under itself.
        action_temp_protect, refusal = action_service.temp_protection(action, paths.get_base_dir())
        if refusal:
            confirm_dialog.notify(self, self._t("app_title"), self._t(refusal), language=self.settings.language, warning=True)
            self._run_next()
            return
        item_ids = self._selected_items.get(action.id, []) if action.items_command else None
        if action.items_command and not item_ids:
            # Research G05: nothing picked (or the list could not be read) -
            # the action has nothing to work on.
            self._run_next()
            return
        try:
            prepared = action_service.prepare_plan(
                action, dry_run=self._batch_dry_run, state_dir=self.state_dir, run_id=self.run_id,
                target_user=self.target_user, temp_protect=action_temp_protect, item_ids=item_ids,
            )
        except (OSError, items_mod.ItemsError):
            self._report_write_failure()
            self._run_next()
            return
        plan = prepared.plan
        if prepared.ops_state is not None:
            self._ops_state_paths[action.id] = prepared.ops_state

        self._set_action_status(action.id, "running", self._t("status_running"))
        self._action_start_times[action.id] = time.monotonic()
        self._action_tick_timer.start()
        runner = ActionRunner(
            plan, parent=self,
            inactivity_timeout_sec=action.inactivity_timeout_sec,
            hard_cap_sec=action.hard_cap_sec,
            # Research G09: a real run first asks whether the change is
            # already in place and skips it (on record) when it is.
            check_plan=action_service.check_plan(action, dry_run=self._batch_dry_run, target_user=self.target_user),
            engine_job=self._engine_job(
                action, dry_run=self._batch_dry_run, item_ids=item_ids, accepted=bool(warning_text) and confirmed,
            ),
        )
        self._runner = runner
        runner.output_line.connect(self._append_console)
        runner.finished_with_code.connect(
            lambda code, m=module.module_id, a=action.id, c=action.command, r=runner, w=warning_text: self._on_action_finished(
                m, a, c, code, r, w
            )
        )
        runner.start()

    def _engine_job(
        self, action: ActionDef, *, dry_run: bool, item_ids: list[str] | None = None, accepted: bool = False,
    ) -> rust_engine.EngineJob | None:
        """The run for pfx.exe, None when Python runs it. `accepted`: the
        technician confirmed the warning of this very action."""
        if not rust_engine.chosen(self.settings, self.assets_dir) or (action.restarts_pc and not dry_run):
            # pfx has no way to restart Windows: this window prepares for it
            # (_prepare_for_restart) and has always run such an action itself.
            return None
        return rust_engine.EngineJob(
            action=action, dry_run=dry_run, base_dir=Path(self.assets_dir), state_dir=Path(self.state_dir),
            run_id=self.run_id, language=self.settings.language, target_user=self.target_user,
            allow_modified_modules=self.settings.allow_modified_modules, item_ids=item_ids,
            accept_risk=("DESTRUCTIVE" if action.risk == RiskLevel.DESTRUCTIVE else "MODERATE") if accepted else "",
            **(self._backup_states if accepted else {}),
        )

    def _on_preview_clicked(self, action_id: str) -> None:
        """One card's Preview (research-design-additions item 6): runs the
        exact plan a DRY-RUN batch runs for this action - its preview_command
        via action_service.prepare_plan - and shows what it printed."""
        if self._batch_start_blocked():
            self.statusBar().showMessage(self._t("preview_busy"))
            return
        _, action = self._find_action(action_id)
        temp_protect, refusal = action_service.temp_protection(action, paths.get_base_dir())
        if refusal:
            confirm_dialog.notify(self, self._t("app_title"), self._t(refusal), language=self.settings.language, warning=True)
            return
        try:
            prepared = action_service.prepare_plan(
                action, dry_run=True, state_dir=self.state_dir, run_id=self.run_id,
                target_user=self.target_user, temp_protect=temp_protect,
            )
        except (OSError, items_mod.ItemsError):
            self._report_write_failure()
            return
        self._show_console()
        self._append_console(self._t("preview_console_start").format(action=action.label(self.settings.language)))
        runner = ActionRunner(
            prepared.plan, parent=self,
            inactivity_timeout_sec=action.inactivity_timeout_sec, hard_cap_sec=action.hard_cap_sec,
            engine_job=self._engine_job(action, dry_run=True),
        )
        self._preview_runner = runner
        self._preview_label = self._t("shell_preview_running").format(label=action.label(self.settings.language))
        self._set_preview_busy(True)
        runner.output_line.connect(self._append_console)
        runner.finished_with_code.connect(
            lambda code, a=action_id, r=runner: self._on_preview_finished(a, code, r)
        )
        runner.start()

    def _set_preview_busy(self, busy: bool) -> None:
        for button in self._preview_buttons.values():
            try:
                button.setEnabled(not busy)
            except RuntimeError:
                pass  # a card from before a language toggle
        if not self._batch_active:
            self.cancel_button.setEnabled(busy)
            # The run bar says what holds Run off, with Cancel in its place.
            self.progress_label.setText(self._preview_label if busy else "")
        self._apply_run_button_dry_run_tint()
        self._sync_run_bar()
        self.dashboard_analyze_button.setEnabled(not self._batch_start_blocked())

    def _on_preview_finished(self, action_id: str, exit_code: int, runner: ActionRunner) -> None:
        if self._preview_runner is runner:
            self._preview_runner = None
        if self._closed:
            return
        self._set_preview_busy(False)
        _, action = self._find_action(action_id)
        lines = [line for line in runner.captured_output if line.strip()]
        text = "\n".join(lines[:PREVIEW_MAX_LINES]) or self._t("preview_no_output")
        if len(lines) > PREVIEW_MAX_LINES:
            text += "\n" + self._t("uninstaller_and_more").format(count=len(lines) - PREVIEW_MAX_LINES)
        if self._preview_box is not None:
            self._preview_box.close()
            self._preview_box.deleteLater()  # G21: closed boxes piled up until exit
        # The output whole, monospace, with Copy (B14). Not modal: the
        # technician can read it next to the rows.
        box = confirm_dialog.NoticeDialog(
            self._t("preview_title").format(action=action.label(self.settings.language)), self._t("dry_run_batch_note"),
            language=self.settings.language, output=text, warning=exit_code != 0, parent=self,
        )
        box.show()
        self._preview_box = box

    def _on_action_finished(
        self, module_id: str, action_id: str, command: str, exit_code: int, runner: ActionRunner,
        warning_text: str = "",
    ) -> None:
        _, action = self._find_action(action_id)
        payloads = list(getattr(runner, "pfjson", None) or [])
        item_ids = self._selected_items.get(action_id, []) if action.items_command else []
        skipped = bool(getattr(runner, "skipped_applied", False))
        # warned/warning_text come from the dialog _dispatch_action actually
        # showed and the technician accepted, not re-derived from the risk.
        entry = action_service.audit_entry(
            module_id, action, exit_code, list(runner.captured_output), dry_run=self._batch_dry_run,
            run_id=self.run_id, elevated=self.is_admin, warning_text=warning_text, target_user=self.target_user,
            payloads=payloads, item_ids=item_ids, decision=action_service.ALREADY_APPLIED if skipped else "",
        )
        if action.check_command and not self._batch_dry_run:
            # Research G09: after a success the runner checked again, so this
            # is the state now (kept for the snapshot's drift); after a
            # failure the earlier answer may be stale - the next check looks.
            state = getattr(runner, "check_state", None)
            if state and exit_code == 0:
                self._check_results[action_id] = state
            else:
                self._check_results.pop(action_id, None)
            if not self._closed:
                self._set_check_chip(action_id, self._check_results.get(action_id))
        entry.command = command
        elapsed = time.monotonic() - self._action_start_times.pop(action_id, time.monotonic())
        entry.duration_sec = round(elapsed, 2)
        entry.engine_run = getattr(runner, "engine_run_id", "")
        try:
            append_entry(self.state_dir, self.run_id, entry)
        except OSError:
            if not self._closed:
                self._report_write_failure()
        self._batch_results.append((action_id, exit_code))
        if exit_code != 0:
            self._failure_hints[action_id] = _failure_hint(exit_code, list(runner.captured_output))
        for finding in entry.findings:
            # Newest last, so health.latest_findings-style order holds.
            self._findings.pop(finding["id"], None)
            self._findings[finding["id"]] = finding
            self._fixes_run.difference_update(finding.get("fix") or [])
        if exit_code == 0 and not self._batch_dry_run:
            self._fixes_run.add(action_id)
        if not self._action_start_times:
            self._action_tick_timer.stop()
        self._action_durations[action_id] = elapsed
        status_text = f"{self._t('status_ok') if exit_code == 0 else self._t('status_failed')} ({_elapsed_text(elapsed)})"
        if skipped:
            status_text = self._t("status_already_applied")
        self._set_action_status(action_id, "ok" if exit_code == 0 else "fail", status_text)
        if not getattr(runner, "recorded", True):
            # pfx.exe could not write its own log or undo.ps1.
            self._undo_lost = True
            if not self._closed:
                self._report_write_failure()
        if not self._batch_dry_run:
            if not skipped:
                # Shared with the headless CLI (research G21): undo_command,
                # ops state (G10) and per-item undo (G05) decided in one place.
                outcome = getattr(runner, "undo", None) or action_service.undo_outcome(
                    action, exit_code, language=self.settings.language, target_user=self.target_user,
                    ops_state=self._ops_state_paths.pop(action.id, None), item_ids=item_ids, payloads=payloads,
                )
                if outcome.steps or outcome.irreversible:
                    self._undo_steps.extend(outcome.steps)
                    self._undo_steps_verified = self._undo_steps_verified and outcome.verified
                    if outcome.irreversible:
                        self._irreversible_actions.append(outcome.irreversible)
                    self._write_undo_script()
            # A skipped action changed nothing, so no restart comes after it -
            # for the restart bookkeeping it is a run that did not succeed.
            self._after_restart_action(action, 1 if skipped else exit_code)
        self._run_next()

    def _after_restart_action(self, action: ActionDef, exit_code: int) -> None:
        """Research G03, after a real run of an action: stop the batch where
        a restart has to come first; the rest waits in the resume file."""
        if action.restarts_pc:
            if exit_code == 0:
                # Windows is restarting right now - never start the next
                # action; what was left is already in the resume file.
                self._restarting = True
                self._queue = []
            elif self._resume_saved_for == action.id:
                # It failed, so no restart comes - carry on with the rest here.
                batch_resume.discard_pending(self.state_dir)
                self._resume_saved_for = ""
            return
        if action.restart_before_next and exit_code == 0 and self._queue and not self._cancel_requested:
            module, _ = self._find_action(action.id)
            saved = self._save_resume(action.id)
            self._append_system_entry(self._restart_pending_entry(module, action, saved, immediate=False))
            if saved:
                self._restart_needed_after = action.id
            self._queue = []

    def _write_undo_script(self, force: bool = False) -> bool:
        """False when undo.ps1 could not be written: the caller must not
        change the system any further. force: write it even when nothing is
        new - before the first change this shows the drive still takes it."""
        # LIFO order puts the newest step at the top, so each change is a
        # rewrite - but only an actual change: every later batch's
        # pre-restore-point write used to rewrite an identical file. The
        # exists() check keeps a deleted Backups/ from staying missing.
        state = (len(self._undo_steps), len(self._irreversible_actions), len(self._hive_backups))
        if (
            not force
            and state == self._undo_written_state
            and self._undo_script_path is not None
            and self._undo_script_path.exists()
        ):
            return True
        written = True
        try:
            self._undo_script_path = undo.create_undo_script(
                self.state_dir, self.run_id, steps=list(reversed(self._undo_steps)),
                irreversible=self._irreversible_actions, hive_backups=self._hive_backups,
                verified=self._undo_steps_verified,
            )
            self._undo_written_state = state
        except (OSError, ValueError):
            written = False
            self._undo_lost = True
            # The next call tries again.
            self._undo_written_state = None
            if not self._closed:
                self._report_write_failure()
        # A batch saved for after a restart under this run_id rewrites
        # undo.ps1 from its own copy of these lists - keep that copy in step
        # with every change made since, or the continued batch drops them.
        try:
            batch_resume.sync_undo(
                self.state_dir, self.run_id, undo_steps=self._undo_steps, irreversible=self._irreversible_actions,
                hive_backups=batch_resume.saved_hive_paths(self.state_dir, self._hive_backups),
            )
        except (OSError, ValueError):
            if not self._closed:
                self._report_write_failure()
        return written

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        # hasattr: a state change can arrive before __init__ set up polling.
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_vpn_timer"):
            self._window_minimized = self.isMinimized()
            self._apply_polling_state()

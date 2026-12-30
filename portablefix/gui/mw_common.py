"""Module-level helpers shared by MainWindow and its mixins.

Re-exported from main_window, which is where tests import them from."""

import html
import re

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import style
from .. import intake


# Keys of user-saved presets in _preset_buttons, kept apart from the
# built-in PRESETS keys so a user can name a preset "quick_clean" safely.
CUSTOM_PRESET_PREFIX = "custom:"
# More saved presets than this fold behind a "More presets" button.
VISIBLE_CUSTOM_PRESETS = 4
CONSOLE_MAX_LINES = 20000
# Runs listed on the Job page; the Overview shows the latest one.
HISTORY_MAX_ROWS = 20
# Dashboard one-click complaints (ids in Modules/symptoms.yaml); a missing id is skipped.
DASHBOARD_SYMPTOM_CHIPS = ("no_internet", "slow_pc", "printer_not_working", "outlook_wont_open")


# Console severity by keyword (research-design-additions item 7). Command
# output is free-form PowerShell text, so this sniffs words, not a format.
# ponytail: keyword heuristic - a line like "error-free" still tints red;
# a real per-line severity would need every command to emit PFJSON.
_CONSOLE_ERROR_RE = re.compile(
    r"\b(errors?|exception|failed|failure|fatal|timed out|access is denied|chyba|zlyhal\w*)\b"
    r"|FullyQualifiedErrorId|CategoryInfo",
    re.IGNORECASE,
)
_CONSOLE_NO_ERROR_RE = re.compile(r"\b(no|0|zero|without|not any)\s+(errors?|failures?|exceptions?)\b", re.IGNORECASE)
_CONSOLE_WARNING_RE = re.compile(r"\b(warning|cancell?ed|upozornenie|varovanie)\b", re.IGNORECASE)
_CONSOLE_SUCCESS_RE = re.compile(r"\b(success|successfully|succeeded|úspešne)\b", re.IGNORECASE)


def _console_severity(line: str) -> str | None:
    """"error", "warning", "success" or None (plain) for one console line."""
    if _CONSOLE_ERROR_RE.search(line) and not _CONSOLE_NO_ERROR_RE.search(line):
        return "error"
    if _CONSOLE_WARNING_RE.search(line):
        return "warning"
    if _CONSOLE_SUCCESS_RE.search(line):
        return "success"
    return None


def _elapsed_text(seconds: float) -> str:
    """"3.2s" for a short action, "0:02:05" once it runs past a minute."""
    return f"{seconds:.1f}s" if seconds < 60 else intake.format_clock(seconds)


class _Notice:
    """A row of the notice area under the top bar. setVisible() only records
    whether the row has something to say; the window decides which rows fit
    (LayoutMixin._arrange_notices) and shows them with place()."""

    wanted = False
    arrange = None

    def setVisible(self, visible: bool) -> None:
        self.wanted = bool(visible)
        # Before the area is built the wish is only recorded: showing a row
        # that has no parent yet would open it as a window of its own.
        if self.arrange is not None:
            self.arrange()

    def place(self, shown: bool) -> None:
        super().setVisible(shown)


class _NoticeBox(_Notice, QFrame):
    pass


class _NoticeLabel(_Notice, QLabel):
    pass


class _WatchedLabel(QLabel):
    """Tells the notice area when its text changes: whether the update row
    is urgent depends on what it says."""

    changed = None

    def setText(self, text: str) -> None:
        super().setText(text)
        if self.changed is not None:
            self.changed()


class _RowKeys:
    """Left / Right move between an action row's checkbox and its buttons.
    The buttons join the Tab chain only while their row has the focus, so
    Tab finds them without stopping three times in each of 330 rows."""

    def _row_buttons(self) -> list:
        # The children in the order they were added; the row's layout is nested.
        return [w for w in self.parentWidget().children() if isinstance(w, QAbstractButton)]

    def keyPressEvent(self, event) -> None:
        step = {Qt.Key.Key_Right: 1, Qt.Key.Key_Left: -1}.get(event.key())
        if step is None:
            super().keyPressEvent(event)
            return
        stops = [w for w in self._row_buttons() if w.isEnabled()]
        target = stops.index(self) + step
        if 0 <= target < len(stops):
            stops[target].setFocus(Qt.FocusReason.OtherFocusReason)

    def _set_row_tab_stops(self, on: bool) -> None:
        policy = Qt.FocusPolicy.StrongFocus if on else Qt.FocusPolicy.ClickFocus
        for widget in self._row_buttons():
            if not isinstance(widget, QCheckBox):
                widget.setFocusPolicy(policy)

    def focusInEvent(self, event) -> None:
        self._set_row_tab_stops(True)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        # Qt has the new focus widget set before it sends this event.
        now = QApplication.focusWidget()
        if now is None or now.parentWidget() is not self.parentWidget():
            self._set_row_tab_stops(False)
        super().focusOutEvent(event)


class _RowCheckBox(_RowKeys, QCheckBox):
    pass


class _RowPushButton(_RowKeys, QPushButton):
    pass


class _RowToolButton(_RowKeys, QToolButton):
    pass


class _ModuleGroup(QWidget):
    """One module's rows inside a category card, under a header that folds
    them away. The window fills in the texts (_refresh_module_groups)."""

    def __init__(self, title: str, action_ids: list[str], selectable: bool):
        super().__init__()
        self.title = title
        self.action_ids = action_ids
        # False when every action opts out of bulk selection.
        self.selectable = selectable
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(2)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.toggle = QToolButton()
        self.toggle.setObjectName("moduleGroupHeader")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        header.addWidget(self.toggle)
        # How many actions of each risk are inside (set once by the window).
        self.risk_label = QLabel()
        self.risk_label.setObjectName("selectionScope")
        header.addWidget(self.risk_label)
        header.addStretch(1)
        self.count_label = QLabel()
        self.count_label.setObjectName("selectionScope")
        header.addWidget(self.count_label)
        self.select_button = QPushButton()
        self.select_button.setObjectName("selectionBtn")
        header.addWidget(self.select_button)
        layout.addLayout(header)
        self.body = QWidget()
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(16, 0, 0, 4)
        self.rows.setSpacing(2)
        layout.addWidget(self.body)


# Banner text for each step of an in-app update (see _begin_update_step).
_UPDATE_PHASE_KEYS = {
    "download": "update_downloading",
    "stage": "update_preparing",
    "launch": "update_starting",
}


def plain_tooltip(text: str) -> str:
    """`text` as a tooltip (or message box text) that is shown as it is. Qt
    renders one that looks like HTML as HTML (images, links), and these texts
    come from the registry, files or another program's output (K2)."""
    if "<" not in text:
        return text
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def set_plain_tooltip(widget: QWidget, text: str) -> None:
    """The tooltip for the eye, the untouched text for a screen reader
    (which would otherwise read the escaped tooltip)."""
    widget.setToolTip(plain_tooltip(text))
    widget.setAccessibleDescription(text)


def _ignore_deleted(func):
    """Slot wrapper for a panel's closures: the runner is parented to the
    window (never to the panel, which a language toggle deletes), so its
    signals can still arrive after the panel's widgets are gone. The audit
    entry in each closure is written before any widget is touched."""
    def wrapper(*args):
        try:
            return func(*args)
        except RuntimeError as exc:
            if "already deleted" not in str(exc):
                raise
            return None
    return wrapper


def _thread_running(runner) -> bool:
    # A finished QThread may already be deleteLater'd - its wrapper then
    # raises RuntimeError, which just means "not running".
    try:
        return bool(runner.isRunning())
    except (RuntimeError, AttributeError):
        return False


def copy_text(button: QPushButton, text: str) -> None:
    """Copies `text`; the button shows a check mark for a moment (a swap of
    its text, no motion) and keeps its size and its accessible name."""
    QApplication.clipboard().setText(text)
    if button.text() == "✓":
        return
    label = button.text()
    button.setAccessibleName(button.accessibleName() or label)
    button.setMinimumWidth(button.width())
    button.setText("✓")
    timer = QTimer(button)  # a child: gone with the button
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: (button.setText(label), timer.deleteLater()))
    timer.start(1500)


def fit_lines(box: QPlainTextEdit, lines: int) -> None:
    """Fixes the height of an #actionDetailCommand box to `lines` lines at
    the Windows text size. The font is built here because the box only gets
    the stylesheet's (style.py, 9pt) once it sits in a window."""
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas"])
    font.setPointSizeF(9 * style.text_scale())
    # 24: the box's padding and border, and the document's own margin.
    box.setFixedHeight(QFontMetrics(font).lineSpacing() * lines + 24)

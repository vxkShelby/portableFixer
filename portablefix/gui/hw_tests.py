"""Hardware function tests for the hand-over form (P-10): display colours,
keyboard map, left / right speaker tone, camera and microphone (through
Windows' own apps) and touchpad / mouse targets. Each test ends with the
technician's Pass or Fail, which the form writes into its check field.
`HardwareChecklist` is the list of all nine hand-over checks for the
"Job and hand-over" page.

Pure QtWidgets: no QtMultimedia (megabytes in the exe). Sound is a WAV
built with the stdlib `wave` module and played with `winsound`.
"""

import array
import io
import math
import threading
import wave

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QHeaderView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import style
from .. import i18n, intake

try:
    import winsound
except ImportError:  # not Windows (CI on Linux, dev machines)
    winsound = None

try:
    # Qt 6.8+; older Qt has neither name and the text line is all there is.
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
except ImportError:  # pragma: no cover - depends on the installed PySide6
    QAccessible = QAccessibleAnnouncementEvent = None

# The outtake checks that have a test here; the form puts a Test button beside these.
TESTS = ("display", "keyboard", "sound", "camera", "microphone", "touchpad")

DISPLAY_COLOURS = ("#000000", "#ffffff", "#ff0000", "#00ff00", "#0000ff")

# Windows' own apps for what Qt cannot test without QtMultimedia.
EXTERNAL_URLS = {"camera": "microsoft.windows.camera:", "microphone": "ms-settings:sound"}

TOUCHPAD_TARGETS = ("left", "right", "double", "scroll_up", "scroll_down")

# Esc held this long leaves the keyboard map (a short press only tests the key).
EXIT_HOLD_MS = 1000
# The first colour screen shows its instructions this long.
DISPLAY_NOTE_MS = 2000
DONE_MARK = "✓"


def _done_style(base: str) -> str:
    """`base` plus the theme's "ok" fill. High Contrast applies no stylesheet
    (style.stylesheet), so it gets no inline colour either: the check mark in
    the text is what says "done" there."""
    if style.is_high_contrast():
        return base
    palette = style.PALETTES[style.active_theme()]
    return f"{base} background: {palette['ok']}; color: {palette['on_fill']};"


def make_tone_wav(channel: str, frequency: float = 440.0, seconds: float = 0.7, rate: int = 22050) -> bytes:
    """A 16-bit stereo WAV: a sine tone on `channel` ("left" / "right"),
    silence on the other one."""
    if channel not in ("left", "right"):
        raise ValueError(channel)
    count = int(rate * seconds)
    fade = max(1, int(rate * 0.02))  # 20 ms ramps: no click at start and end
    samples = array.array("h", bytes(4 * count))
    offset = 0 if channel == "left" else 1
    for n in range(count):
        envelope = min(1.0, n / fade, (count - 1 - n) / fade)
        samples[2 * n + offset] = int(12000 * envelope * math.sin(2 * math.pi * frequency * n / rate))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.tobytes())
    return buffer.getvalue()


_SOUND_LOCK = threading.Lock()


def _play_left_then_right() -> None:
    # SND_MEMORY cannot be combined with SND_ASYNC, so this runs in a thread.
    # A second click while it plays is skipped: PlaySound would cut the first
    # tone off and the channels would no longer come left, then right.
    if not _SOUND_LOCK.acquire(blocking=False):
        return
    try:
        for channel in ("left", "right"):
            winsound.PlaySound(make_tone_wav(channel), winsound.SND_MEMORY)
    finally:
        _SOUND_LOCK.release()


# Keyboard map: (label, Windows scan code as Qt reports it - extended keys
# carry 0x100 -, Qt key). The scan code is the physical key, so the map
# works for Slovak QWERTZ as well; the Qt key is the fallback when there is
# no scan code (simulated key presses).
def _row(labels: str, first_scan: int) -> list[tuple[str, int, int]]:
    return [(c, first_scan + i, getattr(Qt.Key, f"Key_{c}", 0)) for i, c in enumerate(labels)]


_K = Qt.Key
KEYBOARD_ROWS: list[list[tuple[str, int, int]]] = [
    [("Esc", 0x01, _K.Key_Escape)]
    + [(f"F{i}", 0x3A + i, getattr(_K, f"Key_F{i}")) for i in range(1, 11)]
    + [("F11", 0x57, _K.Key_F11), ("F12", 0x58, _K.Key_F12), ("Del", 0x153, _K.Key_Delete)],
    [("`", 0x29, _K.Key_QuoteLeft)] + _row("1234567890", 0x02)
    + [("-", 0x0C, _K.Key_Minus), ("=", 0x0D, _K.Key_Equal), ("⌫", 0x0E, _K.Key_Backspace)],
    [("Tab", 0x0F, _K.Key_Tab)] + _row("QWERTYUIOP", 0x10)
    + [("[", 0x1A, _K.Key_BracketLeft), ("]", 0x1B, _K.Key_BracketRight), ("\\", 0x2B, _K.Key_Backslash)],
    [("Caps", 0x3A, _K.Key_CapsLock)] + _row("ASDFGHJKL", 0x1E)
    + [(";", 0x27, _K.Key_Semicolon), ("'", 0x28, _K.Key_Apostrophe), ("Enter", 0x1C, _K.Key_Return)],
    [("Shift", 0x2A, _K.Key_Shift)] + _row("ZXCVBNM", 0x2C)
    + [(",", 0x33, _K.Key_Comma), (".", 0x34, _K.Key_Period), ("/", 0x35, _K.Key_Slash), ("Shift R", 0x36, 0),
       ("↑", 0x148, _K.Key_Up)],
    [("Ctrl", 0x1D, _K.Key_Control), ("Win", 0x15B, _K.Key_Meta), ("Alt", 0x38, _K.Key_Alt),
     ("Space", 0x39, _K.Key_Space), ("Alt R", 0x138, 0), ("Ctrl R", 0x11D, 0),
     ("←", 0x14B, _K.Key_Left), ("↓", 0x150, _K.Key_Down), ("→", 0x14D, _K.Key_Right)],
]


class KeyboardMap(QWidget):
    """Marks every key pressed and lists the ones never pressed. Takes all
    key presses, Tab, Enter and Esc included. The keyboard way out: hold Esc
    for EXIT_HOLD_MS; the map then leaves the tab order (a click brings it
    back) and `exit_requested` tells the dialog to move the focus."""

    progress = Signal(int, int)  # keys pressed, keys on the map
    exit_requested = Signal()
    _CELL = "border: 1px solid palette(mid); border-radius: 3px; padding: 3px;"

    def __init__(self, language: str, parent=None):
        super().__init__(parent)
        self._language = language
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.setInterval(EXIT_HOLD_MS)
        self._exit_timer.timeout.connect(self._leave)
        layout = QVBoxLayout(self)
        grid = QGridLayout()
        grid.setSpacing(3)
        self.key_labels: dict[str, QLabel] = {}
        self._by_scan: dict[int, str] = {}
        self._by_key: dict[int, str] = {}
        for row_index, row in enumerate(KEYBOARD_ROWS):
            for column, (label, scan, qt_key) in enumerate(row):
                cell = QLabel(label)
                cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cell.setMinimumWidth(34)
                cell.setStyleSheet(self._CELL)
                grid.addWidget(cell, row_index, column)
                self.key_labels[label] = cell
                self._by_scan[scan] = label
                if qt_key:
                    self._by_key.setdefault(int(qt_key), label)
        layout.addLayout(grid)
        self.missing_label = QLabel()
        self.missing_label.setWordWrap(True)
        layout.addWidget(self.missing_label)
        self.pressed: set[str] = set()
        self._refresh()

    def showEvent(self, event) -> None:
        # Room for the check mark beside the longest names ("Shift R"), in
        # the font the window's stylesheet gave the cells.
        for label, cell in self.key_labels.items():
            cell.setMinimumWidth(max(34, cell.fontMetrics().horizontalAdvance(DONE_MARK + label) + 10))
        super().showEvent(event)

    def event(self, event) -> bool:
        # event(), not keyPressEvent(): Tab would otherwise move the focus.
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            # Auto-repeat presses of a held key must not restart the timer.
            if event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat():
                self._exit_timer.start()
            # Qt key only without a scan code: numpad keys have their own
            # scan codes but the Qt keys of the top-row digits and arrows.
            scan = event.nativeScanCode()
            label = self._by_scan.get(scan) if scan else self._by_key.get(event.key())
            if label and label not in self.pressed:
                self.pressed.add(label)
                self.key_labels[label].setText(f"{DONE_MARK}{label}")
                self.key_labels[label].setStyleSheet(_done_style(self._CELL))
                self._refresh()
                self.progress.emit(len(self.pressed), len(self.key_labels))
            return True
        if kind == QEvent.Type.FocusOut or (
            kind == QEvent.Type.KeyRelease and event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat()
        ):
            self._exit_timer.stop()
        return super().event(event)

    def _leave(self) -> None:
        # Out of the tab order, so Tab moves between the result buttons only.
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.exit_requested.emit()

    def missing(self) -> list[str]:
        return [label for label in self.key_labels if label not in self.pressed]

    def _refresh(self) -> None:
        missing = self.missing()
        self.missing_label.setText(
            i18n.translate("hw_test_keyboard_missing", self._language).format(keys=" ".join(missing))
            if missing else i18n.translate("hw_test_keyboard_all", self._language)
        )


class ColourCycle(QWidget):
    """Full screen on the dialog's own monitor, one plain colour at a time.
    A click or Space shows the next colour; Esc or a right click leaves at
    once; after the last colour it closes itself. `text` (how to go on and
    how to leave) shows on the first colour for DISPLAY_NOTE_MS."""

    def __init__(self, parent: QWidget, text: str = ""):
        # A window of its own, owned by the test dialog (so it is allowed
        # input while that dialog is modal, and deleted with it).
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        screen = parent.screen()
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setAutoFillBackground(True)
        self.index = 0
        self._paint()
        self.note = QLabel(text)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note.setWordWrap(True)
        # Fixed white, High Contrast included: the screen under it is the
        # test's own black, so a theme or system colour could be unreadable.
        self.note.setStyleSheet(
            f"color: {DISPLAY_COLOURS[1]}; background: transparent; font-size: {round(14 * style.text_scale())}pt;"
        )
        QVBoxLayout(self).addWidget(self.note)
        # A timer of its own: it dies with this window.
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.timeout.connect(self.note.hide)
        self._note_timer.start(DISPLAY_NOTE_MS)
        if screen is not None:
            # Logical geometry of that screen: correct with any DPI scaling
            # and never spans or lands on another monitor.
            self.setScreen(screen)
            self.setGeometry(screen.geometry())

    def _paint(self) -> None:
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(DISPLAY_COLOURS[self.index]))
        self.setPalette(palette)

    def advance(self) -> None:
        self.note.hide()
        if self.index + 1 >= len(DISPLAY_COLOURS):
            self.close()
            return
        self.index += 1
        self._paint()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.advance()
        else:
            # Esc - and any other key, so the technician is never stuck.
            self.close()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.advance()
        else:
            self.close()


class TouchpadTargets(QWidget):
    """Left click, right click, double click, scroll up and down anywhere
    in the area; each target gets a check mark once it was seen."""

    progress = Signal(int, int)  # targets seen, targets
    _CELL = "border: 1px solid palette(mid); border-radius: 4px; padding: 8px;"

    def __init__(self, language: str, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(160)
        self.setStyleSheet("TouchpadTargets { border: 1px dashed palette(mid); }")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(self)
        self.target_labels: dict[str, QLabel] = {}
        for target in TOUCHPAD_TARGETS:
            label = QLabel(i18n.translate(f"hw_test_touchpad_{target}", language))
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            label.setStyleSheet(self._CELL)
            # Clicks on a label reach this widget.
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label)
            self.target_labels[target] = label
        self.done: set[str] = set()

    def mark(self, target: str) -> None:
        if target not in self.done:
            self.done.add(target)
            label = self.target_labels[target]
            label.setText(f"{DONE_MARK} {label.text()}")
            label.setStyleSheet(_done_style(self._CELL))
            self.progress.emit(len(self.done), len(TOUCHPAD_TARGETS))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.mark("left")
        elif event.button() == Qt.MouseButton.RightButton:
            self.mark("right")

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.mark("double")

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta:
            self.mark("scroll_up" if delta > 0 else "scroll_down")


class HwTestDialog(QDialog):
    """One test: what to do, the test itself, then Pass / Fail / Not tested.
    `outcome` is intake.CHECK_PASS / CHECK_FAIL after a click, "" when the
    test was left with "Not tested", Esc or the title bar."""

    def __init__(self, check: str, language: str, parent=None):
        super().__init__(parent)
        self._language = language
        self.check = check
        self.outcome = ""
        self.colour_cycle: ColourCycle | None = None
        self.setWindowTitle(self._t(f"hw_test_title_{check}"))
        self.setStyleSheet(style.stylesheet())
        layout = QVBoxLayout(self)
        if check == "keyboard":
            hint_text = f"{self._t('hw_test_keyboard_how')}\n{self._t('hw_test_keyboard_exit')}"
        elif check == "touchpad":
            hint_text = self._t("hw_test_touchpad_how")
        else:
            hint_text = self._t(f"hw_test_hint_{check}")
            if check in EXTERNAL_URLS:
                hint_text += " " + self._t("hw_test_external_judge")
        hint = QLabel(hint_text)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.content: QWidget | None = None
        self.progress_label: QLabel | None = None
        total = 0
        if check == "keyboard":
            self.content = KeyboardMap(language)
            self.content.setAccessibleName(self.windowTitle())
            self.content.setAccessibleDescription(hint.text())
            total = len(self.content.key_labels)
        elif check == "touchpad":
            self.content = TouchpadTargets(language)
            total = len(TOUCHPAD_TARGETS)
        elif check == "display":
            self.content = self._button("hw_test_display_start", self.start_display)
        elif check == "sound":
            if winsound is None:
                # Said in the open: a tooltip on a disabled button is easy to miss.
                self.content = QLabel(self._t("hw_test_sound_unavailable"))
                self.content.setWordWrap(True)
            else:
                self.content = self._button("hw_test_sound_play", self.play_sound)
        elif check in EXTERNAL_URLS:
            self.content = self._button(f"hw_test_open_{check}", self.open_external)
        if self.content is not None:
            layout.addWidget(self.content)
        if total:
            self.progress_label = QLabel()
            layout.addWidget(self.progress_label, alignment=Qt.AlignmentFlag.AlignRight)
            self.content.progress.connect(self._show_progress)
            self._show_progress(0, total)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        # No default button: Enter on "Start" / "Play" must not end the test.
        self.pass_button = QPushButton(self._t("hw_test_pass"))
        self.fail_button = QPushButton(self._t("hw_test_fail"))
        self.not_tested_button = QPushButton(self._t("hw_result_none"))
        self.not_tested_button.setObjectName("selectionBtn")
        self.pass_button.clicked.connect(lambda _checked=False: self.finish(intake.CHECK_PASS))
        self.fail_button.clicked.connect(lambda _checked=False: self.finish(intake.CHECK_FAIL))
        self.not_tested_button.clicked.connect(lambda _checked=False: self.reject())
        for button in (self.pass_button, self.fail_button, self.not_tested_button):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        if check == "keyboard":
            self.content.exit_requested.connect(lambda: self.not_tested_button.setFocus())
            self.content.setFocus()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self._language)

    def _button(self, key: str, slot) -> QPushButton:
        button = QPushButton(self._t(key))
        button.setObjectName("selectionBtn")
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _show_progress(self, done: int, total: int) -> None:
        text = self._t(f"hw_test_progress_{self.check}").format(done=done, total=total)
        self.progress_label.setText(text)
        if done == total and QAccessibleAnnouncementEvent is not None:
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))

    def finish(self, value: str) -> None:
        self.outcome = value
        self.accept()

    def start_display(self) -> None:
        if self.colour_cycle is not None:
            self.colour_cycle.deleteLater()
        self.colour_cycle = ColourCycle(self, self._t("hw_test_display_keys"))
        self.colour_cycle.showFullScreen()
        self.colour_cycle.activateWindow()

    def play_sound(self) -> None:
        if winsound is not None:
            threading.Thread(target=_play_left_then_right, daemon=True).start()

    def open_external(self) -> None:
        QDesktopServices.openUrl(QUrl(EXTERNAL_URLS[self.check]))


class HardwareChecklist(QWidget):
    """All nine hand-over checks with their results, for the Job page.

    API: `HardwareChecklist(language, results=None, parent=None)`; `results`
    maps a check from intake.OUTTAKE_CHECKS to intake.CHECK_PASS / CHECK_FAIL
    / CHECK_NA, a check not tested is missing (= OuttakeForm.checks).
    `result_changed(check, value)` fires when the technician sets a result
    with the row buttons or a test; value "" means "clear it". The widget
    shows only what it was given: save the value, then call
    `set_results(checks)`. If saving failed call `mark_unsaved(check, value)`:
    the row says so and "Save again" emits the same signal once more."""

    result_changed = Signal(str, str)

    def __init__(self, language: str, results: dict[str, str] | None = None, parent=None):
        super().__init__(parent)
        self._language = language
        self._results: dict[str, str] = {}
        self._unsaved: dict[str, str] = {}
        self.test_dialog: HwTestDialog | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary_label = QLabel()
        self.summary_label.setObjectName("selectionScope")
        layout.addWidget(self.summary_label)
        # One tab stop for the list; the focused row's actions are below it.
        self.tree = QTreeWidget()
        self.tree.setAccessibleName(self._t("category_hardware"))
        self.tree.setHeaderLabels([self._t(f"hw_list_col_{name}") for name in ("check", "result", "note")])
        # As wide as the longest text; the note takes the rest.
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setRootIsDecorated(False)
        # Checks with a test first, then the ones the technician judges alone.
        for check in (*TESTS, *(c for c in intake.OUTTAKE_CHECKS if c not in TESTS)):
            item = QTreeWidgetItem([self._t(f"outtake_check_{check}")])
            item.setData(0, Qt.ItemDataRole.UserRole, check)
            self.tree.addTopLevelItem(item)
        layout.addWidget(self.tree)
        bar = QHBoxLayout()
        self.row_label = QLabel()
        bar.addWidget(self.row_label)
        self.result_buttons: dict[str, QPushButton] = {}
        for value in (*intake.CHECK_RESULTS, ""):
            button = self._button(self._result_text(value), lambda v=value: self._choose(self.current_check(), v))
            self.result_buttons[value] = button
            bar.addWidget(button)
        bar.addStretch(1)
        self.retry_button = self._button(
            self._t("hw_list_retry"), lambda: self._choose(self.current_check(), self._unsaved[self.current_check()])
        )
        bar.addWidget(self.retry_button)
        self.test_button = self._button("", lambda: self.open_test(self.current_check()))
        bar.addWidget(self.test_button)
        layout.addLayout(bar)
        self.tree.currentItemChanged.connect(lambda *_: self._sync_bar())
        # Enter or a double click on a row starts its test.
        self.tree.itemActivated.connect(lambda *_: self.open_test(self.current_check()))
        self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self.set_results(results or {})

    def showEvent(self, event) -> None:
        # All rows without scrolling, at any text size. Measured here: the
        # row height comes from the window's stylesheet.
        tree = self.tree
        tree.setMinimumHeight(
            tree.header().sizeHint().height() + tree.topLevelItemCount() * tree.sizeHintForRow(0)
            + 2 * tree.frameWidth()
        )
        super().showEvent(event)

    def _t(self, key: str) -> str:
        return i18n.translate(key, self._language)

    def _button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("selectionBtn")
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _result_text(self, value: str) -> str:
        return self._t(f"outtake_result_{value}") if value else self._t("hw_result_none")

    def current_check(self) -> str:
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else ""

    def results(self) -> dict[str, str]:
        return dict(self._results)

    def set_results(self, results: dict[str, str]) -> None:
        """Show these saved results (check -> CHECK_RESULTS value)."""
        self._results = {
            check: value for check, value in results.items()
            if check in intake.OUTTAKE_CHECKS and value in intake.CHECK_RESULTS
        }
        # A value that did arrive is no longer unsaved.
        self._unsaved = {c: v for c, v in self._unsaved.items() if self._results.get(c, "") != v}
        self._refresh()

    def mark_unsaved(self, check: str, value: str) -> None:
        """Saving `value` for `check` failed: say so in its row and offer "Save again"."""
        self._unsaved[check] = value
        self._refresh()

    def _refresh(self) -> None:
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            check = item.data(0, Qt.ItemDataRole.UserRole)
            item.setText(1, self._result_text(self._results.get(check, "")))
            if check in self._unsaved:
                note = self._t("hw_list_not_saved").format(result=self._result_text(self._unsaved[check]))
            elif check in EXTERNAL_URLS:
                note = self._t(f"hw_list_opens_{check}")
            else:
                note = "" if check in TESTS else self._t("hw_list_no_test")
            item.setText(2, note)
        for column in range(2):
            self.tree.resizeColumnToContents(column)
        self.summary_label.setText(self._t("hw_list_summary").format(
            done=len(self._results), total=self.tree.topLevelItemCount(),
            failed=sum(value == intake.CHECK_FAIL for value in self._results.values()),
        ))
        self._sync_bar()

    def _sync_bar(self) -> None:
        check = self.current_check()
        if not check:
            return
        name = self._t(f"outtake_check_{check}")
        self.row_label.setText(f"{name}:")
        for value, button in self.result_buttons.items():
            button.setAccessibleName(f"{name}: {button.text()}")
        key = "hw_test_again" if check in self._results else "hw_test_button"
        self.test_button.setText(f"{self._t(key)}…")
        self.test_button.setAccessibleName(f"{self._t(key)} - {name}")
        self.test_button.setEnabled(check in TESTS)
        self.retry_button.setVisible(check in self._unsaved)
        self.retry_button.setAccessibleName(f"{self.retry_button.text()} - {name}")

    def _choose(self, check: str, value: str) -> None:
        if check and (value != self._results.get(check, "") or check in self._unsaved):
            self.result_changed.emit(check, value)

    def open_test(self, check: str) -> None:
        """Opens the test of `check`; its Pass / Fail goes out through
        `result_changed`, "Not tested" keeps what the row had."""
        if check not in TESTS:
            return
        dialog = HwTestDialog(check, self._language, self.window())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.test_dialog = dialog

        def done(_code: int) -> None:
            if self.test_dialog is dialog:
                self.test_dialog = None
            if dialog.outcome:
                self._choose(check, dialog.outcome)

        dialog.finished.connect(done)
        dialog.open()

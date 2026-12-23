"""Hardware function tests for the hand-over form (P-10): display colours,
keyboard map, left / right speaker tone, camera and microphone (through
Windows' own apps) and touchpad / mouse targets. Each test ends with the
technician's Pass or Fail, which the form writes into its check field.

Pure QtWidgets: no QtMultimedia (megabytes in the exe). Sound is a WAV
built with the stdlib `wave` module and played with `winsound`.
"""

import array
import io
import math
import threading
import wave

from PySide6.QtCore import QEvent, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import style
from .. import i18n, intake

try:
    import winsound
except ImportError:  # not Windows (CI on Linux, dev machines)
    winsound = None

# The outtake checks that have a test here; the form puts a Test button beside these.
TESTS = ("display", "keyboard", "sound", "camera", "microphone", "touchpad")

DISPLAY_COLOURS = ("#000000", "#ffffff", "#ff0000", "#00ff00", "#0000ff")

# Windows' own apps for what Qt cannot test without QtMultimedia.
EXTERNAL_URLS = {"camera": "microsoft.windows.camera:", "microphone": "ms-settings:sound"}

TOUCHPAD_TARGETS = ("left", "right", "double", "scroll_up", "scroll_down")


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
    """Lights every key pressed and lists the ones never pressed. Takes all
    key presses, Tab, Enter and Esc included - the dialog's buttons are
    mouse-only while it is open."""

    def __init__(self, language: str, parent=None):
        super().__init__(parent)
        self._language = language
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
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
                cell.setMinimumWidth(30)
                cell.setStyleSheet("border: 1px solid palette(mid); border-radius: 3px; padding: 3px;")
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

    def event(self, event) -> bool:
        # event(), not keyPressEvent(): Tab would otherwise move the focus.
        if event.type() == QEvent.Type.KeyPress:
            # Qt key only without a scan code: numpad keys have their own
            # scan codes but the Qt keys of the top-row digits and arrows.
            scan = event.nativeScanCode()
            label = self._by_scan.get(scan) if scan else self._by_key.get(event.key())
            if label and label not in self.pressed:
                self.pressed.add(label)
                self.key_labels[label].setStyleSheet(
                    "border: 1px solid palette(mid); border-radius: 3px; padding: 3px;"
                    "background: #2e7d32; color: white;"
                )
                self._refresh()
            return True
        return super().event(event)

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
    once; after the last colour it closes itself."""

    def __init__(self, parent: QWidget):
        # A window of its own, owned by the test dialog (so it is allowed
        # input while that dialog is modal, and deleted with it).
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        screen = parent.screen()
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setAutoFillBackground(True)
        self.index = 0
        self._paint()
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
    in the area; each target turns green once it was seen."""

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
            label.setStyleSheet("border: 1px solid palette(mid); border-radius: 4px; padding: 8px;")
            # Clicks on a label reach this widget.
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label)
            self.target_labels[target] = label
        self.done: set[str] = set()

    def mark(self, target: str) -> None:
        if target not in self.done:
            self.done.add(target)
            self.target_labels[target].setStyleSheet(
                "border: 1px solid palette(mid); border-radius: 4px; padding: 8px; background: #2e7d32; color: white;"
            )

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
    """One test: what to do, the test itself, then Pass / Fail. `outcome`
    is intake.CHECK_PASS / CHECK_FAIL after a click, "" when closed."""

    def __init__(self, check: str, language: str, parent=None):
        super().__init__(parent)
        self._language = language
        self.check = check
        self.outcome = ""
        self.colour_cycle: ColourCycle | None = None
        self.setWindowTitle(self._t(f"hw_test_title_{check}"))
        self.setStyleSheet(style.stylesheet())
        layout = QVBoxLayout(self)
        hint = QLabel(self._t(f"hw_test_hint_{check}"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.content: QWidget | None = None
        if check == "keyboard":
            self.content = KeyboardMap(language)
            self.content.setAccessibleName(self.windowTitle())
            self.content.setAccessibleDescription(hint.text())
        elif check == "touchpad":
            self.content = TouchpadTargets(language)
        elif check == "display":
            self.content = self._button("hw_test_display_start", self.start_display)
        elif check == "sound":
            self.content = self._button("hw_test_sound_play", self.play_sound)
            if winsound is None:
                self.content.setEnabled(False)
                self.content.setToolTip(self._t("hw_test_sound_unavailable"))
        elif check in EXTERNAL_URLS:
            self.content = self._button(f"hw_test_open_{check}", self.open_external)
        if self.content is not None:
            layout.addWidget(self.content)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.pass_button = QPushButton(self._t("outtake_result_pass"))
        self.fail_button = QPushButton(self._t("outtake_result_fail"))
        for button, value in ((self.pass_button, intake.CHECK_PASS), (self.fail_button, intake.CHECK_FAIL)):
            button.setObjectName("selectionBtn")
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, v=value: self.finish(v))
            if check == "keyboard":
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        if check == "keyboard":
            self.content.setFocus()

    def _t(self, key: str) -> str:
        return i18n.translate(key, self._language)

    def _button(self, key: str, slot) -> QPushButton:
        button = QPushButton(self._t(key))
        button.setObjectName("selectionBtn")
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def finish(self, value: str) -> None:
        self.outcome = value
        self.accept()

    def start_display(self) -> None:
        if self.colour_cycle is not None:
            self.colour_cycle.deleteLater()
        self.colour_cycle = ColourCycle(self)
        self.colour_cycle.showFullScreen()
        self.colour_cycle.activateWindow()

    def play_sound(self) -> None:
        if winsound is not None:
            threading.Thread(target=_play_left_then_right, daemon=True).start()

    def open_external(self) -> None:
        QDesktopServices.openUrl(QUrl(EXTERNAL_URLS[self.check]))

"""The dialog shell and the decision dialog (redesign PAGES.md A1, A2).

One class for every question that changes the PC, deletes data or goes on
without a safety net: uninstalls, winget, closing mid-batch, a missing
restore point. The batch review (batch_review) is the same shell."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QTextOption
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QListWidget, QPlainTextEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from . import style
from .mw_common import copy_text, fit_lines
from .. import i18n

# A longer run of characters without a space cannot wrap in a label.
_LONGEST_WORD = 48
# Preferred widths in logical px (rule R4); nothing is narrower than 420.
SMALL, MEDIUM, LARGE = 480, 640, 880
BLOCKER, WARNING, INFO = "blocker", "warning", "info"
_NOTICE_WORDS = {BLOCKER: "review_blocker", WARNING: "review_warning"}


def facts(language: str, restore_point: str, undo: str, restart: str, estimate: str = "") -> list[str]:
    """The facts strip: always the same three slots in the same order. A
    slot is never dropped - an empty one says "none"."""
    none = i18n.translate("facts_none", language)
    slots = (("facts_restore_point", restore_point), ("facts_undo", undo), ("facts_restart", restart))
    return [f"{i18n.translate(key, language)}: {value or none}" for key, value in slots] + ([estimate] if estimate else [])


class _CheckLabel(QLabel):
    """The wrapped text of a tick; a click on it is a click on the tick."""

    def __init__(self, text: str, box: QCheckBox):
        super().__init__(text)
        self._box = box
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)

    def mouseReleaseEvent(self, event) -> None:
        self._box.click()


class DialogShell(QDialog):
    """A body the caller fills (`self.body`), and a footer that never
    leaves the screen: the reason line and the buttons. The dialog is never
    taller than the screen; a body that does not fit scrolls, so nothing in
    it is ever cut off while Confirm can be pressed (rule R1)."""

    def __init__(self, title: str, *, language: str, width: int = SMALL, live: bool = False, parent=None):
        super().__init__(parent)
        self.language = language
        self._width = width
        self.setWindowTitle(title)
        self.setStyleSheet(style.stylesheet())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        if live:
            # The dialog can cover the main window's own strip.
            strip = QLabel(i18n.translate("live_mode_banner", language))
            strip.setObjectName("liveModeBanner")
            strip.setWordWrap(True)
            outer.addWidget(strip)
        self._content = QWidget()
        self.body = QVBoxLayout(self._content)
        self.body.setContentsMargins(18, 14, 18, 14)
        self.body.setSpacing(8)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setAccessibleName(title)
        self._scroll.setWidget(self._content)
        # The dialog's own background, not the scroll area's.
        self._scroll.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        outer.addWidget(self._scroll, 1)

        footer = self._footer = QFrame()
        footer.setObjectName("dialogFooter")
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(16, 10, 16, 10)
        self.reason_label = QLabel()
        self.reason_label.setObjectName("dialogReason")
        self.reason_label.setTextFormat(Qt.TextFormat.PlainText)
        self.reason_label.setWordWrap(True)
        self.reason_label.hide()
        footer_layout.addWidget(self.reason_label)
        self.buttons = QDialogButtonBox()
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        footer_layout.addWidget(self.buttons)
        outer.addWidget(footer)

        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        available = screen.availableGeometry()
        self.setMinimumWidth(min(420, available.width()))
        # 40: the title bar Windows draws around the dialog.
        self.setMaximumSize(min(1040, available.width()), available.height() - 40)

    def sizeHint(self) -> QSize:
        # A scroll area asks for a fixed small size; ask for what the body
        # needs at the preferred width, up to the screen.
        width = min(max(self._width, self._footer.sizeHint().width()), self.maximumWidth())
        inner = self._content.heightForWidth(width) if self._content.hasHeightForWidth() else -1
        if inner < 0:
            inner = self._content.sizeHint().height()
        chrome = super().sizeHint().height() - self._scroll.sizeHint().height()
        return QSize(width, min(chrome + inner + 2, self.maximumHeight()))

    def setVisible(self, visible: bool) -> None:
        # Qt would open a dialog at no more than 2/3 of the screen's width,
        # whatever it asks for. A size the user or the caller set stays.
        if visible and not self.testAttribute(Qt.WidgetAttribute.WA_Resized):
            self.resize(self.sizeHint())
        super().setVisible(visible)

    def add_text(self, text: str, name: str = "") -> QWidget | None:
        """A line or paragraph of the body, as plain text: it may hold
        registry text a client's process wrote (K2). Text a label could not
        wrap - a long command or path - goes into a box that wraps anywhere
        and scrolls, so none of it is ever off screen."""
        text = text.strip()
        if not text:
            return None
        if max(len(word) for word in text.split()) > _LONGEST_WORD:
            return self.add_command(text)
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(label)
        return label

    def add_check(self, text: str) -> QCheckBox:
        """A tick whose text wraps. A QCheckBox draws its text on one line,
        and a long one would make the body wider than the dialog."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        box = QCheckBox()
        box.setAccessibleName(text)
        label = _CheckLabel(text, box)
        layout.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(label, 1)
        self.body.addWidget(row)
        return box

    def add_command(self, text: str) -> QPlainTextEdit:
        """A read-only monospace box for a command, shown whole."""
        box = QPlainTextEdit(text)
        box.setObjectName("actionDetailCommand")
        box.setReadOnly(True)
        box.setTabChangesFocus(True)
        box.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        box.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        # Every line is wrapped to the box, so there is nothing to the right.
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.setAccessibleName(self.windowTitle())
        fit_lines(box, min(max(len(text) // 50 + text.count("\n") + 1, 2), 8))
        self.body.addWidget(box)
        return box

    def add_buttons(self, confirm_text: str, cancel_text: str = "", *, danger: bool = False) -> None:
        """Platform order: Confirm, then Cancel at the far right. `danger`
        is for a confirm that really changes the PC or deletes data."""
        self.confirm_button = self.buttons.addButton(confirm_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.confirm_button.setObjectName("runButton")
        self.confirm_button.setProperty("dryrun", "false" if danger else "true")
        # The button box polished it on creation, before it had its name.
        self.confirm_button.style().unpolish(self.confirm_button)
        self.confirm_button.style().polish(self.confirm_button)
        self.cancel_button = self.buttons.addButton(
            cancel_text or i18n.translate("dialog_cancel", self.language), QDialogButtonBox.ButtonRole.RejectRole
        )
        # Cancel takes Enter; Confirm only while it has the focus.
        self.cancel_button.setDefault(True)
        self.confirm_button.setAutoDefault(True)
        self.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def add_close(self, text: str = "") -> None:
        """For a dialog that decides nothing: one button, the safe answer."""
        self.confirm_button = None
        self.cancel_button = self.buttons.addButton(
            text or i18n.translate("dialog_close", self.language), QDialogButtonBox.ButtonRole.RejectRole
        )
        self.cancel_button.setDefault(True)
        self.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def add_secondary(self, text: str) -> QPushButton:
        """A button at the left of the footer. It closes nothing by itself."""
        return self.buttons.addButton(text, QDialogButtonBox.ButtonRole.ActionRole)

    def set_reason(self, reason: str) -> None:
        """Why Confirm is disabled; an empty reason enables it."""
        self.confirm_button.setEnabled(not reason)
        self.confirm_button.setAccessibleDescription(reason)
        self.reason_label.setText(reason)
        self.reason_label.setVisible(bool(reason))

    def accept(self) -> None:
        if self.confirm_button is not None and self.confirm_button.isEnabled():
            super().accept()


class _List(QListWidget):
    """Asks for the height of three to twelve of its rows and scrolls the
    rest itself, so the arrow keys keep the current row in view. Not a
    limit: it takes whatever room a taller dialog has."""

    def sizeHint(self) -> QSize:
        row = max(self.sizeHintForRow(0), self.fontMetrics().lineSpacing())
        return QSize(super().sizeHint().width(), row * min(max(self.count(), 3), 12) + 2 * self.frameWidth())


class ConfirmDialog(DialogShell):
    """`text` is the whole question, as the audit log quotes it. `listed` is
    the part of it that lists the items (capped for the log): it is shown as
    a list holding every one of `lines` instead.

    `facts` (see facts()) and `notices` ((BLOCKER | WARNING | INFO, text)
    pairs) go between the question and the list. `acknowledge` is the text
    of a tick that must be set before Confirm works. `command` is a part of
    `text` to show in a monospace box (when there is no list). `live` repeats the
    live-mode strip and implies `danger`, the red confirm button."""

    def __init__(
        self, title: str, text: str, confirm_text: str, *, language: str, risk: str = "",
        listed: str = "", lines: list[str] | None = None, cancel_text: str = "", heading: str = "",
        facts: list[str] | None = None, notices: list[tuple[str, str]] | None = None, acknowledge: str = "",
        command: str = "", danger: bool = False, live: bool = False, width: int = 0, parent=None,
    ):
        super().__init__(title, language=language, width=width or (MEDIUM if listed else SMALL), live=live, parent=parent)
        notice_texts = [
            f"{i18n.translate(_NOTICE_WORDS[kind], language)}: {notice}" if kind in _NOTICE_WORDS else notice
            for kind, notice in notices or []
        ]
        self.setAccessibleDescription("\n".join([text, *(facts or []), *notice_texts]))
        self._blocked = ""

        if heading:
            self.add_text(heading, "sectionHeading")
        middle = listed or command
        before, _, after = text.partition(middle) if middle else (text, "", "")
        self.add_text(before)
        if risk:
            badge = QLabel(i18n.risk_text(risk, language))
            badge.setObjectName("riskBadge")
            badge.setProperty("risk", risk)
            self.body.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        if facts:
            self.add_text("  |  ".join(facts), "dialogFacts")
        for (kind, _), notice in zip(notices or [], notice_texts):
            label = self.add_text(notice, "dialogNotice")
            if label is not None:
                label.setProperty("kind", kind)

        self.items_view: QListWidget | None = None
        if listed:
            self.items_view = _List()
            self.items_view.setAccessibleName(before.strip() or title)
            self.items_view.setWordWrap(True)
            self.items_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.set_lines(lines or [])
            self.body.addWidget(self.items_view, 1)
        elif command:
            self.add_command(command)
        self.add_text(after)
        if not listed:
            self.body.addStretch(1)

        self.ack_checkbox: QCheckBox | None = None
        if acknowledge:
            self.ack_checkbox = self.add_check(acknowledge)
            self.ack_checkbox.toggled.connect(self._update_confirm)
        self.add_buttons(confirm_text, cancel_text, danger=danger or live)
        self._update_confirm()

    def set_lines(self, lines: list[str]) -> None:
        """Fill the list again, e.g. after "Check again"."""
        self.items_view.clear()
        # Item text is drawn as plain text: registry values stay harmless (K2).
        self.items_view.addItems(lines)

    def set_blocked(self, reason: str) -> None:
        """Disable Confirm for an outside reason (not administrator, another
        task running); an empty reason lifts it. The tick still applies."""
        self._blocked = reason
        self._update_confirm()

    def _update_confirm(self) -> None:
        unticked = self.ack_checkbox is not None and not self.ack_checkbox.isChecked()
        self.set_reason(self._blocked or (i18n.translate("confirm_reason_tick", self.language) if unticked else ""))


class NoticeDialog(DialogShell):
    """Says something and decides nothing (PAGES.md B14): a preview's
    output, "restart needed", "batch stopped". `output` is shown whole in a
    read-only monospace box with a Copy button. `warning` marks the text as
    a warning notice. Not modal unless the caller runs exec()."""

    def __init__(
        self, title: str, text: str, *, language: str, output: str | None = None, warning: bool = False,
        close_text: str = "", width: int = 0, parent=None,
    ):
        super().__init__(title, language=language, width=width or (SMALL if output is None else MEDIUM), parent=parent)
        self.setAccessibleDescription(text)
        label = self.add_text(text, "dialogNotice" if warning else "")
        if warning and label is not None:
            label.setProperty("kind", WARNING)
        self.output_view: QPlainTextEdit | None = None
        if output is None:
            self.body.addStretch(1)
        else:
            self.output_view = self.add_command(output)
            self.output_view.setAccessibleName(text.strip() or title)
            # Takes the room the dialog has; fit_lines' height is the least.
            self.output_view.setMaximumHeight(16777215)
            self.body.setStretchFactor(self.output_view, 1)
            self.copy_button = self.add_secondary(i18n.translate("notice_copy", language))
            self.copy_button.clicked.connect(lambda: copy_text(self.copy_button, output))
        self.add_close(close_text)


def notify(parent, title: str, text: str, *, language: str, warning: bool = False) -> None:
    """In place of QMessageBox.warning / information: says it, waits for Close."""
    dialog = NoticeDialog(title, text, language=language, warning=warning, parent=parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()


CONFIRM, SECONDARY, CANCEL = "confirm", "secondary", "cancel"


def choose(parent, title: str, text: str, confirm_text: str, secondary_text: str, **options) -> str:
    """A question with a third answer at the left of the footer, such as
    "Check again": CONFIRM, SECONDARY or CANCEL (also Esc and the X)."""
    dialog = ConfirmDialog(title, text, confirm_text, parent=parent, **options)
    dialog.add_secondary(secondary_text).clicked.connect(lambda: dialog.done(2))
    try:
        return {QDialog.DialogCode.Accepted.value: CONFIRM, 2: SECONDARY}.get(dialog.exec(), CANCEL)
    finally:
        dialog.deleteLater()


def ask(parent, title: str, text: str, confirm_text: str, **options) -> bool:
    dialog = ConfirmDialog(title, text, confirm_text, parent=parent, **options)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()

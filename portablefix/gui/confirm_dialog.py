"""The dialog shell and the decision dialog (redesign PAGES.md A1, A2).

One class for every question that changes the PC, deletes data or goes on
without a safety net: uninstalls, winget, closing mid-batch, a missing
restore point. The batch review (batch_review) is the same shell."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFrame, QLabel, QListWidget, QPushButton, QVBoxLayout,
    QWidget,
)

from . import style
from .. import i18n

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


class DialogShell(QDialog):
    """A header and body the caller fills (`self.body`), and a footer that
    never leaves the screen: the reason line and the buttons. The dialog is
    never taller than the screen, so whatever stretches in the body scrolls
    (rule R1)."""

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
        content = QWidget()
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(18, 14, 18, 14)
        self.body.setSpacing(8)
        outer.addWidget(content, 1)

        footer = QFrame()
        footer.setObjectName("dialogFooter")
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(16, 10, 16, 10)
        self.reason_label = QLabel()
        self.reason_label.setObjectName("dialogReason")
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
        hint = super().sizeHint()
        return QSize(max(hint.width(), self._width), hint.height()).boundedTo(self.maximumSize())

    def add_buttons(self, confirm_text: str, cancel_text: str = "", *, danger: bool = False) -> None:
        """Platform order: Confirm, then Cancel at the far right. `danger`
        is for a confirm that really changes the PC or deletes data."""
        self.confirm_button = self.buttons.addButton(confirm_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.confirm_button.setObjectName("runButton")
        self.confirm_button.setProperty("dryrun", "false" if danger else "true")
        self.cancel_button = self.buttons.addButton(
            cancel_text or i18n.translate("dialog_cancel", self.language), QDialogButtonBox.ButtonRole.RejectRole
        )
        # Cancel takes Enter; Confirm only while it has the focus.
        self.cancel_button.setDefault(True)
        self.confirm_button.setAutoDefault(True)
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
        if self.confirm_button.isEnabled():
            super().accept()


class ConfirmDialog(DialogShell):
    """`text` is the whole question, as the audit log quotes it. `listed` is
    the part of it that lists the items (capped for the log): it is shown as
    a list holding every one of `lines` instead.

    `facts` (see facts()) and `notices` ((BLOCKER | WARNING | INFO, text)
    pairs) go between the question and the list. `acknowledge` is the text
    of a tick that must be set before Confirm works. `live` repeats the
    live-mode strip and implies `danger`, the red confirm button."""

    def __init__(
        self, title: str, text: str, confirm_text: str, *, language: str, risk: str = "",
        listed: str = "", lines: list[str] | None = None, cancel_text: str = "", heading: str = "",
        facts: list[str] | None = None, notices: list[tuple[str, str]] | None = None, acknowledge: str = "",
        danger: bool = False, live: bool = False, width: int = 0, parent=None,
    ):
        super().__init__(title, language=language, width=width or (MEDIUM if listed else SMALL), live=live, parent=parent)
        notice_texts = [
            f"{i18n.translate(_NOTICE_WORDS[kind], language)}: {notice}" if kind in _NOTICE_WORDS else notice
            for kind, notice in notices or []
        ]
        self.setAccessibleDescription("\n".join([text, *(facts or []), *notice_texts]))
        self._blocked = ""

        if heading:
            self._add_text(heading, "sectionHeading")
        before, _, after = text.partition(listed) if listed else (text, "", "")
        self._add_text(before)
        if risk:
            badge = QLabel(i18n.risk_text(risk, language))
            badge.setObjectName("riskBadge")
            badge.setProperty("risk", risk)
            self.body.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        if facts:
            self._add_text("  |  ".join(facts), "dialogFacts")
        for (kind, _), notice in zip(notices or [], notice_texts):
            label = self._add_text(notice, "dialogNotice")
            if label is not None:
                label.setProperty("kind", kind)

        self.items_view: QListWidget | None = None
        if listed:
            self.items_view = QListWidget()
            self.items_view.setAccessibleName(before.strip() or title)
            self.items_view.setWordWrap(True)
            self.items_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            # As tall as its rows, until the dialog reaches the screen's height.
            self.items_view.setSizeAdjustPolicy(QAbstractItemView.SizeAdjustPolicy.AdjustToContents)
            self.set_lines(lines or [])
            self.body.addWidget(self.items_view, 1)
        self._add_text(after)
        if not listed:
            self.body.addStretch(1)

        self.ack_checkbox: QCheckBox | None = None
        if acknowledge:
            self.ack_checkbox = QCheckBox(acknowledge)
            self.ack_checkbox.toggled.connect(self._update_confirm)
            self.body.addWidget(self.ack_checkbox)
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

    def _add_text(self, text: str, name: str = "") -> QLabel | None:
        if not text.strip():
            return None
        label = QLabel(text.strip())
        label.setObjectName(name)
        # Registry text a client's process could have written (K2).
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(label)
        return label


def ask(parent, title: str, text: str, confirm_text: str, **options) -> bool:
    dialog = ConfirmDialog(title, text, confirm_text, parent=parent, **options)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()

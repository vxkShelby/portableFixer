"""One confirmation for uninstalls, winget and closing mid-batch (design F6).

The batch has its own review screen (batch_review); these asked with plain
Yes/No boxes, although an uninstall is harder to reverse than most actions."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from . import style
from .. import i18n


class ConfirmDialog(QDialog):
    """`text` is the whole question, as the audit log quotes it. `listed` is
    the part of it that lists the items (capped for the log): it is shown as
    a scrollable box holding every one of `lines` instead."""

    def __init__(
        self, title: str, text: str, confirm_text: str, *, language: str, risk: str = "",
        listed: str = "", lines: list[str] | None = None, cancel_text: str = "", parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setStyleSheet(style.stylesheet())
        self.setMinimumWidth(560)
        self.setAccessibleDescription(text)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        if risk:
            badge = QLabel(i18n.risk_text(risk, language))
            badge.setObjectName("riskBadge")
            badge.setProperty("risk", risk)
            layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)

        before, _, after = text.partition(listed) if listed else (text, "", "")
        self._add_text(before)
        self.items_view: QPlainTextEdit | None = None
        if listed:
            self.items_view = QPlainTextEdit("\n".join(f"• {line}" for line in lines or []))
            self.items_view.setReadOnly(True)
            # Tab leaves the list instead of being swallowed by the editor.
            self.items_view.setTabChangesFocus(True)
            self.items_view.setAccessibleName(before.strip() or title)
            rows = min(max(len(lines or []), 3), 12)
            self.items_view.setMinimumHeight(rows * self.items_view.fontMetrics().lineSpacing() + 16)
            layout.addWidget(self.items_view, 1)
        self._add_text(after)

        buttons = QDialogButtonBox()
        self.confirm_button = buttons.addButton(confirm_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = buttons.addButton(
            cancel_text or i18n.translate("dialog_cancel", language), QDialogButtonBox.ButtonRole.RejectRole
        )
        # As in BatchReviewDialog: Enter confirms only on a focused Confirm.
        self.cancel_button.setDefault(True)
        self.confirm_button.setAutoDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _add_text(self, text: str) -> None:
        if not text.strip():
            return
        label = QLabel(text.strip())
        # Registry text a client's process could have written (K2).
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout().addWidget(label)


def ask(parent, title: str, text: str, confirm_text: str, **options) -> bool:
    dialog = ConfirmDialog(title, text, confirm_text, parent=parent, **options)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()

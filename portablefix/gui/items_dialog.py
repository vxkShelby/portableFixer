"""The checklist a per-item action (research G05) asks with before a batch:
which of the listed items the action should work on. Nothing is checked
beforehand - an item is changed only when the technician picked it.

Three outcomes, each with its own button (redesign PAGES.md B5): use the
ticked items, skip this action, cancel the whole batch."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
)

from .. import i18n
from ..items import Item
from .confirm_dialog import LARGE, DialogShell
from .mw_common import plain_tooltip

_ID_ROLE = Qt.ItemDataRole.UserRole


class _Tree(QTreeWidget):
    """Asks for the height of three to twelve of its rows and scrolls the
    rest itself (as the decision dialog's list does)."""

    def sizeHint(self) -> QSize:
        row = max(self.sizeHintForRow(0), self.fontMetrics().lineSpacing())
        rows = min(max(self.topLevelItemCount(), 3), 12)
        return QSize(super().sizeHint().width(), row * rows + self.header().sizeHint().height() + 2 * self.frameWidth())


class ItemsDialog(DialogShell):
    """`texts` holds the caller's words for "select_all" and "select_none".
    `step` is (n, m) when several per-item actions are asked one after
    another."""

    def __init__(
        self, title: str, intro: str, items: list[Item], texts: dict, *, language: str = "sk",
        step: tuple[int, int] | None = None, parent=None,
    ):
        if step:
            title += i18n.translate("items_step", language).format(n=step[0], m=step[1])
        super().__init__(title, language=language, width=LARGE, parent=parent)
        self._t = lambda key: i18n.translate(key, language)
        self._skipped = False
        layout = self.body
        intro_label = QLabel(intro)
        intro_label.setWordWrap(True)
        layout.addWidget(intro_label)

        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self._t("items_search"))
        self.search.setAccessibleName(self._t("items_search"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search, 1)
        self.count_label = QLabel()
        top.addWidget(self.count_label)
        layout.addLayout(top)

        self.list_widget = _Tree()
        self.list_widget.setObjectName("itemsList")
        self.list_widget.setAccessibleName(title)
        self.list_widget.setRootIsDecorated(False)
        self.list_widget.setUniformRowHeights(True)
        self.list_widget.setHeaderLabels([self._t(f"items_col_{name}") for name in ("name", "detail", "note")])
        for item in items:
            row = QTreeWidgetItem([item.label, item.detail, item.risk_hint])
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(0, Qt.CheckState.Unchecked)
            row.setData(0, _ID_ROLE, item.id)
            # A long detail is cut by its column: the whole of it is here
            # and in the line under the list.
            tooltip = f"{item.id}\n{item.detail}" if item.detail else item.id
            for column in range(3):
                row.setToolTip(column, plain_tooltip(tooltip))
            row.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole, tooltip)
            self.list_widget.addTopLevelItem(row)
        # Name and note as wide as their text, the detail takes the rest.
        header = self.list_widget.header()
        header.setStretchLastSection(False)
        for column, mode in enumerate((QHeaderView.ResizeMode.ResizeToContents, QHeaderView.ResizeMode.Stretch,
                                       QHeaderView.ResizeMode.ResizeToContents)):
            header.setSectionResizeMode(column, mode)
        self.list_widget.itemChanged.connect(self._update)
        self.list_widget.currentItemChanged.connect(self._show_details)
        layout.addWidget(self.list_widget, 1)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_label.setWordWrap(True)
        self.empty_label.hide()
        layout.addWidget(self.empty_label)
        # Id and full detail of the focused row; item text may come from
        # the client's registry, so plain text only.
        self.details_label = QLabel()
        self.details_label.setObjectName("mono")
        self.details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.details_label.setWordWrap(True)
        self.details_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details_label)

        select_row = QHBoxLayout()
        for key, state in (("select_all", Qt.CheckState.Checked), ("select_none", Qt.CheckState.Unchecked)):
            button = QPushButton(texts[key])
            button.setObjectName("selectionBtn")
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, s=state: self._set_all(s))
            select_row.addWidget(button)
        select_row.addStretch(1)
        layout.addLayout(select_row)

        # "Cancel the batch" is the default and the Esc answer, as Cancel was.
        self.add_buttons("", self._t("items_cancel_batch"))
        self.skip_button = self.add_secondary(self._t("items_skip"))
        self.skip_button.clicked.connect(self._skip)
        self._update()

    def _rows(self) -> list[QTreeWidgetItem]:
        return [self.list_widget.topLevelItem(i) for i in range(self.list_widget.topLevelItemCount())]

    def _set_all(self, state) -> None:
        """Ticks or clears the rows the search shows."""
        for row in self._rows():
            if not row.isHidden():
                row.setCheckState(0, state)

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        shown = 0
        for row in self._rows():
            hidden = bool(needle) and not any(needle in row.text(column).casefold() for column in range(3))
            row.setHidden(hidden)
            shown += not hidden
        self.empty_label.setText(self._t("items_filtered_none").format(text=text.strip()))
        self.empty_label.setVisible(not shown and bool(needle))

    def _show_details(self, row, _previous=None) -> None:
        self.details_label.setText("" if row is None else "\n".join(
            part for part in (row.data(0, _ID_ROLE), row.text(1)) if part
        ))

    def _update(self, *_args) -> None:
        count = len(self.chosen_ids())
        self.count_label.setText(self._t("items_count").format(count=count, total=self.list_widget.topLevelItemCount()))
        self.confirm_button.setText(self._t("items_use").format(count=count))
        self.set_reason("" if count else self._t("items_reason_none"))

    def _skip(self) -> None:
        self._skipped = True
        # Not through accept(): that is "use the ticked items".
        self.done(QDialog.DialogCode.Accepted)

    def chosen_ids(self) -> list[str]:
        """Every ticked id, also of rows the search hides right now."""
        return [row.data(0, _ID_ROLE) for row in self._rows() if row.checkState(0) == Qt.CheckState.Checked]

    def ask(self) -> list[str] | None:
        """The checked ids, [] when the action is skipped, or None when the
        batch was cancelled."""
        if self.exec() != QDialog.DialogCode.Accepted:
            return None
        return [] if self._skipped else self.chosen_ids()

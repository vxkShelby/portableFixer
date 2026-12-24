"""The tool page shell (redesign PAGES.md A3): title and status line, a
toolbar with a search box, a real item view with ticks in its first column,
a details strip for the focused row, an action bar and a folded log.

The uninstaller, the program updates and the Reports page fill it; what a
row means and what the primary button does stays with each page."""

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import i18n
from .flow_layout import FlowLayout
from .mw_common import fit_lines

KEY_ROLE = Qt.ItemDataRole.UserRole
# What a column sorts by when its text would sort wrongly (sizes, dates).
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_CHECKABLE = Qt.ItemFlag.ItemIsUserCheckable


def plain_tooltip(text: str) -> str:
    """`text` as a tooltip that is shown as it is. Qt renders a tooltip that
    looks like HTML as HTML (images, links), and these texts come from the
    registry, report files on the stick or another program's output (K2)."""
    if "<" not in text:
        return text
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"


def set_plain_tooltip(widget: QWidget, text: str) -> None:
    """The tooltip for the eye, the untouched text for a screen reader
    (which would otherwise read the escaped tooltip)."""
    widget.setToolTip(plain_tooltip(text))
    widget.setAccessibleDescription(text)


class _Row(QTreeWidgetItem):
    def __lt__(self, other) -> bool:
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        mine, theirs = self.data(column, SORT_ROLE), other.data(column, SORT_ROLE)
        if mine is not None and theirs is not None:
            return mine < theirs
        return self.text(column).lower() < other.text(column).lower()


class _Log(QPlainTextEdit):
    """The page's log. Callers show it with setVisible, as they did the old
    console; the "Log" button follows."""

    def __init__(self, toggle: QPushButton):
        super().__init__()
        self._toggle = toggle

    def setVisible(self, visible: bool) -> None:
        super().setVisible(visible)
        self._toggle.setChecked(visible)


class ToolPage(QFrame):
    """Rows are addressed by a key the page chooses (any hashable value).

    Signals: `checked_changed()` after any tick changed, `current_changed(key)`
    when the focused row changed (None when there is none), `activated(key)`
    on Enter or a double click, `shown()` each time the page is shown.
    `row_filter` is an optional `key -> bool` applied on top of the search."""

    checked_changed = Signal()
    current_changed = Signal(object)
    activated = Signal(object)
    shown = Signal()

    def __init__(
        self, title: str, columns: list[str], *, language: str, search_text: str = "", search_name: str = "",
        list_name: str = "", log_name: str = "", framed: bool = True, stretch_column: int = 0, parent=None,
    ):
        super().__init__(parent)
        # Not framed: the page sits in a card that already has the heading.
        if framed:
            self.setObjectName("actionCard")
        self.language = language
        self.row_filter = None
        self.empty_text = ""
        self._items: dict[object, QTreeWidgetItem] = {}
        self._bulk = False
        layout = QVBoxLayout(self)
        if framed:
            layout.setContentsMargins(14, 10, 14, 10)
        else:
            layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(8)

        head = QHBoxLayout()
        self.title_label = QLabel(title)
        self.title_label.setObjectName("pageTitle")
        self.title_label.setVisible(framed)
        head.addWidget(self.title_label)
        head.addStretch(1)
        self.status_label = QLabel()
        self.status_label.setObjectName("selectionScope")
        head.addWidget(self.status_label)
        layout.addLayout(head)

        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setVisible(False)
        layout.addWidget(self.tabs)

        self.toolbar = FlowLayout()
        self.search_box = QLineEdit()
        self.search_box.setObjectName("searchBox")
        self.search_box.setPlaceholderText(search_text)
        self.search_box.setAccessibleName(search_name or search_text.rstrip(".…"))
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setMinimumWidth(220)
        self.search_box.textChanged.connect(lambda _text: self.apply_filter())
        self.toolbar.addWidget(self.search_box)
        toolbar_widget = QWidget()
        toolbar_widget.setLayout(self.toolbar)
        layout.addWidget(toolbar_widget)

        # A scan that failed, a file that is missing: said in the page.
        self.notice_label = QLabel()
        self.notice_label.setObjectName("wingetBanner")
        self.notice_label.setProperty("state", "ok")
        self.notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.notice_label.setWordWrap(True)
        self.notice_label.setVisible(False)
        layout.addWidget(self.notice_label)
        # The other program's own words (winget's error text), shown as they are.
        self.notice_detail = QLabel()
        self.notice_detail.setObjectName("selectionScope")
        self.notice_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.notice_detail.setWordWrap(True)
        self.notice_detail.setVisible(False)
        layout.addWidget(self.notice_detail)

        self.tree = QTreeWidget()
        self.tree.setObjectName("toolList")
        self.tree.setAccessibleName(list_name or title)
        self.tree.setColumnCount(len(columns))
        self.tree.setHeaderLabels(columns)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        # One column takes the room that is left (and elides); the others
        # are as wide as their longest text.
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(stretch_column, QHeaderView.ResizeMode.Stretch)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.currentItemChanged.connect(lambda _now, _before: self._on_current_changed())
        self.tree.itemActivated.connect(lambda item, _column: self.activated.emit(item.data(0, KEY_ROLE)))
        layout.addWidget(self.tree, 1)

        self.empty_label = QLabel()
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(False)
        layout.addWidget(self.empty_label)

        # Plain text: it shows registry values a client's process wrote (K2).
        self.details_label = QLabel()
        self.details_label.setObjectName("selectionScope")
        self.details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.details_label.setWordWrap(True)
        self.details_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details_label.setVisible(False)
        layout.addWidget(self.details_label)
        self.details_buttons = FlowLayout()
        details_widget = QWidget()
        details_widget.setLayout(self.details_buttons)
        layout.addWidget(details_widget)

        self.result_label = QLabel()
        self.result_label.setObjectName("summaryHeader")
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setWordWrap(True)
        self.result_label.setVisible(False)
        layout.addWidget(self.result_label)

        self.action_bar = FlowLayout()
        self.count_label = QLabel()
        self.count_label.setObjectName("selectionScope")
        self.action_bar.addWidget(self.count_label)
        self.select_shown_button = self._button("select_all", self.check_all_shown)
        self.clear_button = self._button("select_none", lambda: self.set_all_checked(False))
        self.log_button = QPushButton(i18n.translate("tool_log", language))
        self.log_button.setObjectName("selectionBtn")
        self.log_button.setCheckable(True)
        self.action_bar.addWidget(self.log_button)
        self.primary_button = QPushButton()
        self.primary_button.setObjectName("runButton")
        self.action_bar.addWidget(self.primary_button)
        self.stop_button = QPushButton()
        self.stop_button.setObjectName("cancelButton")
        self.stop_button.setVisible(False)
        self.action_bar.addWidget(self.stop_button)
        self.action_widget = QWidget()
        self.action_widget.setLayout(self.action_bar)
        layout.addWidget(self.action_widget)

        self.console = _Log(self.log_button)
        self.console.setObjectName("console")
        self.console.setAccessibleName(log_name or i18n.translate("tool_log", language))
        self.console.setReadOnly(True)
        fit_lines(self.console, 8)
        self.console.setVisible(False)
        self.log_button.clicked.connect(self.console.setVisible)
        layout.addWidget(self.console)
        self.apply_filter()

    def _button(self, key: str, on_click) -> QPushButton:
        button = QPushButton(i18n.translate(key, self.language))
        button.setObjectName("selectionBtn")
        button.clicked.connect(lambda _checked=False: on_click())
        self.action_bar.addWidget(button)
        return button

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.shown.emit()

    def add_tool(self, widget: QWidget) -> None:
        self.toolbar.addWidget(widget)

    def set_checkable(self, checkable: bool) -> None:
        """A list nobody ticks (the ignored programs) needs no selection bar."""
        for widget in (self.count_label, self.select_shown_button, self.clear_button, self.primary_button):
            widget.setVisible(checkable)

    # --- rows -------------------------------------------------------------

    def add_row(
        self, key, texts: list[str], *, sort_values: dict[int, object] | None = None, checkable: bool = True,
        tooltip: str = "",
    ) -> QTreeWidgetItem:
        item = _Row([str(text) for text in texts])
        item.setData(0, KEY_ROLE, key)
        for column, value in (sort_values or {}).items():
            item.setData(column, SORT_ROLE, value)
        if tooltip:
            item.setToolTip(0, plain_tooltip(tooltip))
        if checkable:
            item.setFlags(item.flags() | _CHECKABLE)
            item.setCheckState(0, Qt.CheckState.Unchecked)
        else:
            # No tick box at all: a protected program is listed, not offered.
            item.setFlags(item.flags() & ~_CHECKABLE)
        self._items[key] = item
        self.tree.addTopLevelItem(item)
        return item

    def remove_row(self, key) -> None:
        item = self._items.pop(key, None)
        if item is not None:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
            self.checked_changed.emit()
            self._refresh_empty()

    def clear_rows(self) -> None:
        self._items.clear()
        self.tree.clear()
        self.checked_changed.emit()
        self._refresh_empty()

    def item(self, key) -> QTreeWidgetItem | None:
        return self._items.get(key)

    def keys(self) -> list:
        return list(self._items)

    def set_text(self, key, column: int, text: str) -> None:
        item = self._items.get(key)
        if item is not None:
            item.setText(column, text)

    def is_checkable(self, key) -> bool:
        item = self._items.get(key)
        return item is not None and bool(item.flags() & _CHECKABLE)

    def is_checked(self, key) -> bool:
        item = self._items.get(key)
        return item is not None and item.checkState(0) == Qt.CheckState.Checked

    def set_checked(self, key, checked: bool) -> None:
        item = self._items.get(key)
        if item is not None:
            item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def checked_keys(self) -> list:
        """In the order the rows were added, whatever the list is sorted by."""
        return [key for key in self._items if self.is_checked(key)]

    def shown_keys(self) -> list:
        return [key for key, item in self._items.items() if not item.isHidden()]

    def check_all_shown(self) -> None:
        self._set_many([key for key in self.shown_keys() if self.is_checkable(key)], True)

    def set_all_checked(self, checked: bool) -> None:
        self._set_many([key for key in self._items if self.is_checkable(key) or self.is_checked(key)], checked)

    def _set_many(self, keys: list, checked: bool) -> None:
        self._bulk = True
        try:
            for key in keys:
                self.set_checked(key, checked)
        finally:
            self._bulk = False
        self.checked_changed.emit()

    def current_key(self):
        item = self.tree.currentItem()
        return item.data(0, KEY_ROLE) if item is not None else None

    def select_first(self) -> None:
        """Focus a row when none is focused, so the details strip says something."""
        if self.tree.currentItem() is None:
            for index in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                if not item.isHidden():
                    self.tree.setCurrentItem(item)
                    return

    def _on_item_changed(self, _item, column: int) -> None:
        if column == 0 and not self._bulk:
            self.checked_changed.emit()

    def _on_current_changed(self) -> None:
        self.current_changed.emit(self.current_key())

    # --- filter and states ---------------------------------------------------

    def apply_filter(self) -> None:
        needle = self.search_box.text().strip().lower()
        for key, item in self._items.items():
            haystack = " ".join(item.text(column) for column in range(self.tree.columnCount()))
            haystack = f"{haystack} {item.toolTip(0)} {key}".lower()
            shown = (not needle or needle in haystack) and (self.row_filter is None or self.row_filter(key))
            item.setHidden(not shown)
        self._refresh_empty()

    def _refresh_empty(self) -> None:
        query = self.search_box.text().strip()
        if not self._items:
            text = self.empty_text
        elif not self.shown_keys():
            text = i18n.translate("search_no_matches", self.language).format(query=query) if query else self.empty_text
        else:
            text = ""
        self.empty_label.setText(text)
        self.empty_label.setVisible(bool(text))
        # An empty box with column titles looks broken; the sentence is enough.
        self.tree.setVisible(bool(self._items))

    def set_notice(self, text: str, state: str = "ok", detail: str = "") -> None:
        self.notice_label.setText(text)
        set_plain_tooltip(self.notice_label, detail)  # another program's words
        self.notice_label.setProperty("state", state)
        self.notice_label.style().unpolish(self.notice_label)
        self.notice_label.style().polish(self.notice_label)
        self.notice_label.setVisible(bool(text))
        self.notice_detail.setText(detail)
        self.notice_detail.setVisible(bool(detail))

    def set_details(self, text: str) -> None:
        self.details_label.setText(text)
        self.details_label.setVisible(bool(text))

    def clear_detail_buttons(self) -> None:
        while self.details_buttons.count():
            item = self.details_buttons.takeAt(0)
            if item.widget():
                # Hidden now: it is deleted only when the event loop runs.
                item.widget().hide()
                item.widget().deleteLater()

    def add_detail_button(self, text: str, on_click, name: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("selectionBtn")
        if name:
            button.setAccessibleName(name)
        button.clicked.connect(lambda _checked=False: on_click())
        self.details_buttons.addWidget(button)
        return button

    def set_result(self, text: str) -> None:
        """The line that stays after a run ("2 uninstalled, 1 failed")."""
        self.result_label.setText(text)
        self.result_label.setVisible(bool(text))

    def log(self, text: str) -> None:
        self.console.setVisible(True)
        self.console.appendPlainText(text)

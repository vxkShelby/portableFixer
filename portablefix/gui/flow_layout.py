"""A layout that wraps its items onto the next row, like words in a text.

For rows of buttons and chips: in a QHBoxLayout every extra button raises the
window's minimum width, here only the widest single item does."""

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem


class FlowLayout(QLayout):
    def __init__(self, spacing: int = 6):
        super().__init__()
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if not 0 <= index < len(self._items):
            return None
        item = self._items.pop(index)
        self.invalidate()
        return item

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self) -> QSize:
        hints = [item.sizeHint() for item in self._items if not item.isEmpty()]
        width = sum(hint.width() for hint in hints) + self.spacing() * max(len(hints) - 1, 0)
        return QSize(width, max((hint.height() for hint in hints), default=0))

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect: QRect, move: bool) -> int:
        """Fills the rows left to right; returns the height they take."""
        rows: list[tuple[int, list[tuple[QLayoutItem, int]]]] = []
        x = 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            width = min(hint.width(), rect.width())
            # An empty label (width 0) must not open a row of its own.
            if not rows or (width and x + width > rect.width()):
                rows.append((0, []))
                x = 0
            height, placed = rows[-1]
            placed.append((item, width))
            rows[-1] = (max(height, hint.height()), placed)
            x += width + self.spacing()
        y = 0
        for height, placed in rows:
            x = 0
            for item, width in placed:
                if move:
                    # The full row height: Qt centres a button in it.
                    item.setGeometry(QRect(rect.x() + x, rect.y() + y, width, height))
                x += width + self.spacing()
            y += height + self.spacing()
        return max(y - self.spacing(), 0)

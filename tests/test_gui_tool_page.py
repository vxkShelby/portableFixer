"""The tool page shell (redesign PAGES.md A3): the list behind the
uninstaller, the program updates and the Reports page."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible

from portablefix.gui.tool_page import ToolPage


def _page(qtbot):
    page = ToolPage("Programs", ["Name", "Size", "Note"], language="en", search_text="Search…")
    qtbot.addWidget(page)
    page.add_row("zip", ["7-Zip", "5.6 MB", ""], sort_values={1: 5600})
    page.add_row("suite", ["Old Printer Suite", "412 MB", ""], sort_values={1: 412000})
    page.add_row("vc", ["Visual C++", "23 MB", "protected"], sort_values={1: 23000}, checkable=False, tooltip="Acme")
    page.apply_filter()
    return page


def _names(page):
    return [page.tree.topLevelItem(i).text(0) for i in range(page.tree.topLevelItemCount())]


def test_rows_sort_by_size_as_numbers_not_as_text(qtbot):
    page = _page(qtbot)
    assert _names(page) == ["7-Zip", "Old Printer Suite", "Visual C++"]
    page.tree.sortByColumn(1, Qt.SortOrder.DescendingOrder)
    assert _names(page) == ["Old Printer Suite", "Visual C++", "7-Zip"]
    # Whatever the sort, the ticked rows come in the order they were added.
    page.set_checked("suite", True)
    page.set_checked("zip", True)
    assert page.checked_keys() == ["zip", "suite"]


def test_select_all_takes_only_the_shown_rows_that_can_be_ticked(qtbot):
    page = _page(qtbot)
    changes = []
    page.checked_changed.connect(lambda: changes.append(page.checked_keys()))
    page.search_box.setText("printer")
    assert page.shown_keys() == ["suite"]
    page.select_shown_button.click()
    assert page.checked_keys() == ["suite"] and changes == [["suite"]]
    page.search_box.setText("")
    page.select_shown_button.click()
    assert page.checked_keys() == ["zip", "suite"] and not page.is_checkable("vc")
    page.clear_button.click()
    assert page.checked_keys() == []


def test_search_reads_every_column_and_says_when_nothing_matches(qtbot):
    page = _page(qtbot)
    page.search_box.setText("acme")  # the tooltip: publisher and location
    assert page.shown_keys() == ["vc"]
    page.search_box.setText("nothing like it")
    assert page.shown_keys() == [] and "nothing like it" in page.empty_label.text()
    assert not page.empty_label.isHidden()
    page.row_filter = lambda key: key != "zip"
    page.search_box.setText("")
    assert page.shown_keys() == ["suite", "vc"]


def test_a_screen_reader_gets_each_row_with_its_tick(qtbot):
    # DECISIONS C17: the item view stays only if a checkable row is read out.
    page = _page(qtbot)
    page.show()
    interface = QAccessible.queryAccessibleInterface(page.tree)
    assert interface is not None and interface.text(QAccessible.Text.Name) == "Programs"

    def cells():
        found = {}
        for index in range(interface.childCount()):
            child = interface.child(index)
            if child is not None:
                found.setdefault(child.text(QAccessible.Text.Name), child)
        return found

    assert {"7-Zip", "Old Printer Suite", "Visual C++", "412 MB", "protected"} <= set(cells())
    assert cells()["7-Zip"].state().checkable and not cells()["7-Zip"].state().checked
    page.set_checked("zip", True)
    assert cells()["7-Zip"].state().checked
    assert not cells()["Visual C++"].state().checkable


def test_the_log_opens_with_its_first_line_and_the_button_follows(qtbot):
    page = _page(qtbot)
    page.show()
    assert page.console.isHidden() and not page.log_button.isChecked()
    page.log("first line")
    assert not page.console.isHidden() and page.log_button.isChecked()
    page.log_button.click()
    assert page.console.isHidden() and "first line" in page.console.toPlainText()


def test_a_tooltip_that_looks_like_html_is_shown_as_text(qtbot):
    page = ToolPage("T", ["Name"], language="en")
    qtbot.addWidget(page)
    plain = page.add_row("a", ["A"], tooltip="Vendor.App")
    planted = page.add_row("b", ["B"], tooltip="<img src='file:///c:/x'>\n<b>bold</b>")
    assert plain.toolTip(0) == "Vendor.App"
    assert "<img" not in planted.toolTip(0) and "<b>" not in planted.toolTip(0)
    assert "&lt;img" in planted.toolTip(0) and "&lt;b&gt;bold" in planted.toolTip(0)

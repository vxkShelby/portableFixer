"""Helpers for tests that reach a run through the window's Reports page."""

from PySide6.QtWidgets import QMenu

from portablefix.models import ModuleCategory


def reports_page(window):
    return window._category_groups[ModuleCategory.REPORTS]


def reports_action(window, text: str):
    """An entry of the page's "More" menu."""
    return next(a for a in reports_page(window).findChild(QMenu).actions() if a.text() == text)


def reports_buttons(window) -> dict:
    """The buttons of the focused run, by their text."""
    layout = reports_page(window).details_buttons
    return {layout.itemAt(i).widget().text(): layout.itemAt(i).widget() for i in range(layout.count())}

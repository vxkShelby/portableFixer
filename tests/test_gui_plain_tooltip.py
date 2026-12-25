"""Text from the registry, another program or a file is shown as it is, never
rendered as HTML: the app runs as administrator (K2)."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QTreeWidget

from portablefix import winget_updates
from portablefix.gui.items_dialog import ItemsDialog
from portablefix.gui.mw_common import plain_tooltip
from portablefix.items import Item
from portablefix.models import ModuleCategory

from test_gui_main_window import (
    _fake_installed_program, _panel_button, _panel_checkbox, _primary_button, _uninstaller_window,
)

IMG = '<img src="//evil/share/x.png">'
DESCRIPTION = Qt.ItemDataRole.AccessibleDescriptionRole


def _list_row(card, name):
    """The row of a tool page's list whose first column is `name`."""
    return next(
        tree.topLevelItem(i) for tree in card.findChildren(QTreeWidget)
        for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).text(0) == name
    )


def test_only_text_with_a_tag_is_escaped():
    assert plain_tooltip("C:\\A & B\nHKLM") == "C:\\A & B\nHKLM"
    assert plain_tooltip("a & <b>\nc") == "<qt>a &amp; &lt;b&gt;<br>c</qt>"


def test_planted_image_in_an_install_location_is_not_rendered(qtbot, tmp_path, monkeypatch):
    program = replace(_fake_installed_program("Real App", location=f"C:\\{IMG}"), publisher="Acme")
    orphan = _fake_installed_program("Old App", location=f"C:\\{IMG}")
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_plain_tip", [program], dry_run=True, orphans=[orphan],
    )
    row = _list_row(card, "Real App")
    assert "<img" not in row.toolTip(0) and "&lt;img" in row.toolTip(0)
    assert IMG in row.data(0, DESCRIPTION)
    # The leftovers are listed only after an uninstall; a dry run is enough.
    _panel_checkbox(card, "Real App").setChecked(True)
    _primary_button(card).click()
    box = next(cb for cb in card.findChildren(QCheckBox) if cb.text() == "Old App")
    assert "<img" not in box.toolTip() and "&lt;img" in box.toolTip()
    assert IMG in box.accessibleDescription()


def test_planted_image_in_a_winget_id_is_not_rendered(qtbot, tmp_path, monkeypatch):
    window, _ = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_plain_winget", [], dry_run=True)
    package = winget_updates.OutdatedPackage("Tool", IMG, "1.0", "2.0", "winget")
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [package])
    card = window._category_groups[ModuleCategory.WINGET]

    def row():
        return next((
            tree.topLevelItem(i) for tree in card.findChildren(QTreeWidget)
            for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).data(0, DESCRIPTION) == IMG
        ), None)

    refresh = _panel_button(card, window._t("winget_refresh_button"))
    qtbot.waitUntil(refresh.isEnabled, timeout=10000)
    refresh.click()
    qtbot.waitUntil(lambda: row() is not None, timeout=10000)
    assert row().toolTip(0) == plain_tooltip(IMG)


def test_planted_image_in_a_listed_item_is_not_rendered(qtbot):
    texts = {"select_all": "All", "select_none": "None"}
    dialog = ItemsDialog("t", "i", [Item("task", "Task", IMG)], texts)
    qtbot.addWidget(dialog)
    row = dialog.list_widget.topLevelItem(0)
    assert all("<img" not in row.toolTip(column) for column in range(3))
    assert row.data(0, DESCRIPTION) == f"task\n{IMG}"

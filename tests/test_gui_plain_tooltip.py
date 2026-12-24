"""Text from the registry, another program or a file is shown as it is, never
rendered as HTML: the app runs as administrator (K2)."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox

from portablefix import winget_updates
from portablefix.gui.items_dialog import ItemsDialog
from portablefix.gui.mw_common import plain_tooltip
from portablefix.items import Item
from portablefix.models import ModuleCategory

from test_gui_main_window import _fake_installed_program, _panel_button, _panel_checkbox, _uninstaller_window

IMG = '<img src="//evil/share/x.png">'


def test_only_text_with_a_tag_is_escaped():
    assert plain_tooltip("C:\\A & B\nHKLM") == "C:\\A & B\nHKLM"
    assert plain_tooltip("a & <b>\nc") == "<qt>a &amp; &lt;b&gt;<br>c</qt>"


def test_planted_image_in_an_install_location_is_not_rendered(qtbot, tmp_path, monkeypatch):
    program = replace(_fake_installed_program("Real App", location=f"C:\\{IMG}"), publisher="Acme")
    orphan = _fake_installed_program("Old App", location=f"C:\\{IMG}")
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_plain_tip", [program], dry_run=True, orphans=[orphan],
    )
    # The leftovers are listed only after an uninstall; a dry run is enough.
    _panel_checkbox(card, "Real App").setChecked(True)
    _panel_button(card, window._t("uninstaller_uninstall_button")).click()
    for name in ("Real App", "Old App"):
        box = _panel_checkbox(card, name)
        assert "<img" not in box.toolTip() and "&lt;img" in box.toolTip()
        assert IMG in box.accessibleDescription()


def test_planted_image_in_a_winget_id_is_not_rendered(qtbot, tmp_path, monkeypatch):
    window, _ = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_plain_winget", [], dry_run=True)
    package = winget_updates.OutdatedPackage("Tool", IMG, "1.0", "2.0", "winget")
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [package])
    card = window._category_groups[ModuleCategory.WINGET]

    def row():
        return next((cb for cb in card.findChildren(QCheckBox) if cb.accessibleDescription() == IMG), None)

    refresh = _panel_button(card, window._t("winget_refresh_button"))
    qtbot.waitUntil(refresh.isEnabled, timeout=10000)
    refresh.click()
    qtbot.waitUntil(lambda: row() is not None, timeout=10000)
    assert row().toolTip() == plain_tooltip(IMG)


def test_planted_image_in_a_listed_item_is_not_rendered(qtbot):
    texts = {"select_all": "All", "select_none": "None"}
    dialog = ItemsDialog("t", "i", [Item("task", "Task", IMG)], texts)
    qtbot.addWidget(dialog)
    row = dialog.list_widget.item(0)
    assert "<img" not in row.toolTip()
    assert row.data(Qt.ItemDataRole.AccessibleDescriptionRole) == f"task\n{IMG}"

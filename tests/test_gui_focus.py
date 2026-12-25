"""Keyboard focus is visible (review G2): render the real widgets focused and
unfocused and compare the pixels, instead of only checking the QSS text."""

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QColor

from portablefix.gui import style
from portablefix.gui.main_window import MainWindow
from portablefix.settings import Settings

ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: hello
    label_sk: "Pozdrav"
    label_en: "Greeting"
    risk: SAFE
    command: "Write-Output 'hello'"
    description_sk: "Test"
    description_en: "Test"
"""


def _luminance(color: QColor) -> float:
    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _focus_ring_pixels(before, after) -> int:
    """Pixels whose colour changed on focus by at least 3:1 (WCAG 2.4.13 /
    1.4.11: the indicator must stand out from what it replaces)."""
    a, b = before.toImage(), after.toImage()
    assert (a.width(), a.height()) == (b.width(), b.height())  # focus must not resize the widget
    assert a != b, "focus changed no pixel at all"
    return sum(
        1
        for y in range(a.height())
        for x in range(a.width())
        if _contrast(a.pixelColor(x, y), b.pixelColor(x, y)) >= 3.0
    )


def _shot(window, widget):
    """The widget as the user sees it: rendered from the window, so the card
    and panel backgrounds behind it are included (widget.grab() alone paints
    them in the platform's default grey)."""
    return window.grab(QRect(widget.mapTo(window, QPoint(0, 0)), widget.size()))


@pytest.fixture(autouse=True)
def _back_to_dark():
    yield
    style.set_theme("dark")


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_keyboard_focus_draws_a_visible_ring(qtbot, tmp_path, monkeypatch, theme):
    monkeypatch.setattr(style, "is_high_contrast", lambda: False)
    module_dir = tmp_path / "Modules" / "m01_diagnostics"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(ACTIONS_YAML, encoding="utf-8")
    # A second module in the category gives both a group header.
    second = tmp_path / "Modules" / "m07_autoruns"
    second.mkdir()
    (second / "actions.yaml").write_text(
        ACTIONS_YAML.replace("m01_diagnostics", "m07_autoruns").replace("id: hello", "id: other"), encoding="utf-8")
    settings = Settings(language="en", theme=theme, quiet_mode=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_focus")
    qtbot.addWidget(window)
    # Wide: without real fonts every letter is a wide box, and a row that does
    # not fit is scrolled out of the picture.
    window.resize(2400, 1000)
    window.show()
    window.activateWindow()
    qtbot.waitActive(window, timeout=5000)
    window.category_list.setCurrentRow(next(i for i, c in enumerate(window._categories_order) if "hello" in window._category_action_ids.get(c, ())))
    window._module_groups["m01_diagnostics"].toggle.click()
    toggle = window._action_detail_toggles["hello"]

    targets = {
        "action checkbox": window._action_checkboxes["hello"],
        "preview mode": window.mode_preview_button,
        "live mode": window.mode_live_button,
        "detail toggle": toggle,
        "sidebar": window.category_list,
        "module group": window._module_groups["m01_diagnostics"].toggle,
    }
    for name, widget in targets.items():
        window.search_box.setFocus()
        qtbot.waitUntil(window.search_box.hasFocus, timeout=5000)
        before = _shot(window, widget)
        widget.setFocus()
        qtbot.waitUntil(widget.hasFocus, timeout=5000)
        after = _shot(window, widget)
        # At least the length of one side: a ring, not a stray pixel.
        assert _focus_ring_pixels(before, after) >= min(widget.width(), widget.height()), (theme, name)

    # Checked, the toggle already has a solid accent border - focus must still show.
    toggle.setChecked(True)
    window.search_box.setFocus()
    qtbot.waitUntil(window.search_box.hasFocus, timeout=5000)
    before = _shot(window, toggle)
    toggle.setFocus()
    qtbot.waitUntil(toggle.hasFocus, timeout=5000)
    assert _focus_ring_pixels(before, _shot(window, toggle)) >= toggle.height(), (theme, "checked detail toggle")

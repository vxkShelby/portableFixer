import pytest

from portablefix.gui import icons

# The names the redesign uses (research/redesign/SPEC.md, section 5).
NAMES = {
    "Home", "Diagnostic", "Broom", "Repair", "Shield", "Bug", "Devices", "Package", "Delete", "TVMonitor",
    "Search", "Settings", "Info", "ChevronDown", "ChevronRight", "Cancel", "Undo", "Refresh", "Work", "Document",
    "HardDrive", "Warning", "PowerButton", "Battery10", "Component", "Completed",
}


def test_glyph_table_has_every_name_once_in_the_icon_fonts_range():
    assert set(icons.GLYPHS) == NAMES
    codes = list(icons.GLYPHS.values())
    assert len(set(codes)) == len(codes)
    # Both Segoe icon fonts keep their glyphs in the private use area from E700 on.
    assert all(0xE700 <= code <= 0xF8FF for code in codes)
    assert icons.FAMILIES == ("Segoe Fluent Icons", "Segoe MDL2 Assets")


def test_icon_paints_the_glyph_in_the_colour_or_is_empty_without_the_font(qapp):
    from PySide6.QtGui import QFontDatabase

    icon = icons.icon("Home", "#ff0000")
    if not set(icons.FAMILIES) & set(QFontDatabase.families()):
        # The offscreen platform has no system fonts: the UI must do without.
        assert icon.isNull()
        return
    image = icon.pixmap(16, 16).toImage()
    painted = [
        image.pixelColor(x, y) for y in range(image.height()) for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 200
    ]
    assert painted and len(painted) < image.width() * image.height()
    assert all(c.red() >= 240 and c.green() <= 15 and c.blue() <= 15 for c in painted)


def test_unknown_icon_name_is_an_error():
    with pytest.raises(KeyError):
        icons.icon("NoSuchIcon", "#000000")

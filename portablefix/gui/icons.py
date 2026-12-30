"""Chrome and navigation icons, painted from the icon font Windows ships.

The build carries no SVG support (scripts/check_exe_budget.py), so an icon is
a glyph of "Segoe Fluent Icons" (Windows 11) or "Segoe MDL2 Assets" (Windows
10) drawn into a pixmap. The colour is baked in: make the icons again when the
theme changes. Without either font icon() returns an empty QIcon, which is why
no control may be icon-only without a tooltip and an accessible name. Icons
never go into widget text, so a screen reader never meets a private-use
character.
"""

# Microsoft's glyph names and code points, the same in both fonts. Checked
# against the "Segoe MDL2 Assets icons" and "Segoe Fluent Icons font" tables
# on learn.microsoft.com (E713 is "Setting" in the first, "Settings" in the second).
GLYPHS = {
    "Home": 0xE80F,
    "Diagnostic": 0xE9D9,
    "Broom": 0xEA99,
    "Repair": 0xE90F,
    "Shield": 0xEA18,
    "Bug": 0xEBE8,
    "Devices": 0xE772,
    "Package": 0xE7B8,
    "Delete": 0xE74D,
    "TVMonitor": 0xE7F4,
    "Search": 0xE721,
    "Settings": 0xE713,
    "Info": 0xE946,
    "ChevronDown": 0xE70D,
    "ChevronRight": 0xE76C,
    "Cancel": 0xE711,
    "Undo": 0xE7A7,
    "Refresh": 0xE72C,
    "Work": 0xE821,
    "Document": 0xE8A5,
    "HardDrive": 0xEDA2,
    "Warning": 0xE7BA,
    "PowerButton": 0xE7E8,
    "Battery10": 0xE83F,
    "Component": 0xE950,
    "Completed": 0xE930,
}
FAMILIES = ("Segoe Fluent Icons", "Segoe MDL2 Assets")


def icon(name: str, color: str, size: int = 16):
    """The QIcon for a GLYPHS name in `color` ("#rrggbb"), `size` logical px."""
    glyph = chr(GLYPHS[name])
    # Imported here so the name table loads without Qt.
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPixmap

    installed = QFontDatabase.families()
    family = next((f for f in FAMILIES if f in installed), None)
    if family is None:
        return QIcon()
    screen = QGuiApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen else 1.0
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    font = QFont(family)
    font.setPixelSize(size)
    painter = QPainter(pixmap)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, glyph)
    painter.end()
    return QIcon(pixmap)

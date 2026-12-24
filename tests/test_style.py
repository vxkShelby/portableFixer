import ctypes
import sys

from portablefix.gui import style


def _fake_spi(flags: int, ok: int = 1, calls: list | None = None):
    # Stands in for user32.SystemParametersInfoW: fills the HIGHCONTRASTW
    # struct through the pointer it is handed, like Windows does.
    def spi(action, size, pointer, winini):
        if calls is not None:
            calls.append((action, size, winini))
        pointer.contents.dwFlags = flags
        return ok

    return spi


def test_high_contrast_on_is_detected():
    calls = []
    assert style.is_high_contrast(_fake_spi(style.HCF_HIGHCONTRASTON, calls=calls)) is True
    # SPI_GETHIGHCONTRAST with cbSize = sizeof(HIGHCONTRASTW), as the API requires.
    assert calls == [(0x0042, ctypes.sizeof(style._HighContrastW), 0)]


def test_high_contrast_off_or_other_flags_only_is_not_detected():
    assert style.is_high_contrast(_fake_spi(0)) is False
    # HCF_AVAILABLE (0x2) etc. without HCF_HIGHCONTRASTON means "off".
    assert style.is_high_contrast(_fake_spi(0x2 | 0x4)) is False


def test_high_contrast_failed_call_is_not_detected():
    # SystemParametersInfoW returned FALSE - the struct is not trustworthy.
    assert style.is_high_contrast(_fake_spi(style.HCF_HIGHCONTRASTON, ok=0)) is False


def test_high_contrast_call_raising_is_not_detected():
    def raising(*args):
        raise OSError("user32 unavailable")

    assert style.is_high_contrast(raising) is False


def test_high_contrast_is_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert style.is_high_contrast() is False


def test_high_contrast_on_windows_without_windll_is_not_detected(monkeypatch):
    # Defensive: a broken/missing ctypes.windll must not crash startup.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delattr(ctypes, "windll", raising=False)
    assert style.is_high_contrast() is False


def test_highcontrastw_struct_matches_winuser_layout():
    # UINT cbSize; DWORD dwFlags; LPWSTR lpszDefaultScheme.
    assert ctypes.sizeof(style._HighContrastW) == 8 + ctypes.sizeof(ctypes.c_void_p)


def test_stylesheet_is_empty_in_high_contrast_and_full_theme_otherwise(monkeypatch):
    assert style.stylesheet(high_contrast=True) == ""
    assert style.stylesheet(high_contrast=False) == style.STYLE
    monkeypatch.setattr(style, "is_high_contrast", lambda: True)
    assert style.stylesheet() == ""
    monkeypatch.setattr(style, "is_high_contrast", lambda: False)
    assert style.stylesheet() == style.STYLE


# --- light / dark themes ------------------------------------------------------

import pytest


@pytest.fixture(autouse=True)
def _back_to_dark():
    yield
    style.set_theme("dark")


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _over(color, alpha, base):
    """`color` at `alpha` (of 255) painted over `base`, as rgba() does."""
    mix = [round(int(color[i:i + 2], 16) * alpha / 255 + int(base[i:i + 2], 16) * (1 - alpha / 255)) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(mix)


# Every fill text sits on; control_hover is the hover, disabled and "no undo" fill.
SURFACES = ("bg", "surface", "control", "control_hover", "inset")
TEXT_TOKENS = (
    "text", "text_soft", "muted", "accent", "accent_text", "ok", "warn", "bad", "purple", "console_text",
)
FILL_TOKENS = ("accent", "accent_hover", "ok", "warn", "purple")
# Text in its own colour on a tint of it: tags, the checked chip, the selected nav item.
TINTED = ("accent_text", "warn", "purple", "ok", "bad")


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_palette_text_and_accent_colours_reach_wcag_aa_on_every_surface(theme):
    palette = style.PALETTES[theme]
    for token in TEXT_TOKENS:
        for surface in SURFACES:
            assert _contrast(palette[token], palette[surface]) >= 4.5, (theme, token, surface)


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_control_borders_and_disabled_text_reach_3_to_1(theme):
    # WCAG 1.4.11: an unchecked checkbox / input / button outline needs 3:1
    # against what it sits on. Disabled text is exempt by WCAG but is kept at
    # 3:1 so it stays legible on its control_hover fill. High Contrast mode
    # has no palette - it applies no stylesheet at all (see stylesheet()).
    palette = style.PALETTES[theme]
    for surface in SURFACES:
        assert _contrast(palette["control_border"], palette[surface]) >= 3.0, (theme, surface)
        assert _contrast(palette["disabled"], palette[surface]) >= 3.0, (theme, surface)
    # ...and disabled still reads as disabled next to normal button text.
    assert _contrast(palette["disabled"], palette["text_soft"]) >= 2.0, theme


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_focus_ring_reaches_3_to_1_against_what_it_replaces(theme):
    # WCAG 2.4.13: the accent focus ring (checkboxes, buttons, sidebar)
    # against the surfaces it sits on and the border it recolours. On the two
    # filled buttons the ring is the fill's text colour instead.
    # tests/test_gui_focus.py checks the rendered pixels.
    palette = style.PALETTES[theme]
    for neighbour in (*SURFACES, "line", "line_strong"):
        assert _contrast(palette["accent"], palette[neighbour]) >= 3.0, (theme, neighbour)
    assert _contrast(palette["on_fill"], palette["accent"]) >= 3.0, theme
    assert _contrast(palette["on_danger"], palette["danger_fill"]) >= 3.0, theme
    sheet = style.build_stylesheet(theme)
    for selector in (
        "QCheckBox:focus", "QToolButton#actionDetailToggle:focus", "QListWidget#categoryList:focus",
        "QPushButton:focus", "QPushButton#runButton:focus", "QToolButton#iconBtn:focus",
    ):
        assert selector + " {" in sheet


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_palette_text_on_filled_badges_buttons_and_avatars_reaches_wcag_aa(theme):
    palette = style.PALETTES[theme]
    for token in FILL_TOKENS:
        assert _contrast(palette["on_fill"], palette[token]) >= 4.5, (theme, token)
    for background in palette["avatar_bgs"]:
        assert _contrast(palette["avatar_fg"], background) >= 4.5, (theme, background)


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_the_red_fill_carries_white_text_and_stands_out_from_the_window(theme):
    # danger_fill: live strip, live Run button, live half of the mode switch,
    # the "Irreversible" tag. As a shape it needs 3:1 against the window and
    # the cards; on "control" (the mode switch track) its label carries it.
    palette = style.PALETTES[theme]
    assert _contrast(palette["on_danger"], palette["danger_fill"]) >= 4.5, theme
    # The live Run button's hover is the fill at alpha 220 over the run bar.
    for base in ("bg", "surface"):
        assert _contrast(palette["on_danger"], _over(palette["danger_fill"], 220, palette[base])) >= 4.5, (theme, base)
        assert _contrast(palette["danger_fill"], palette[base]) >= 3.0, (theme, base)


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_text_on_its_own_tint_reaches_wcag_aa(theme):
    # Tints are rgba(<colour>, tint) over the window or a card, never over
    # control_hover.
    palette = style.PALETTES[theme]
    for token in TINTED:
        fill = "accent" if token == "accent_text" else token
        for base in ("bg", "surface"):
            tinted = _over(palette[fill], palette["tint"], palette[base])
            assert _contrast(palette[token], tinted) >= 4.5, (theme, token, base)
    # The selected row of a list: accent text on the accent tint over the list's fill.
    assert _contrast(palette["accent_text"], _over(palette["accent"], palette["tint"], palette["inset"])) >= 4.5, theme
    # Banners: body text on a warn / bad / accent tint.
    for fill in ("warn", "bad", "accent"):
        for base in ("bg", "surface"):
            assert _contrast(palette["text"], _over(palette[fill], palette["tint"], palette[base])) >= 4.5
    # The progress bar's text lies on the track and on the translucent chunk.
    chunk = _over(palette["accent"], 90, palette["control_hover"])
    assert "rgba($accent_rgb, 90)" in style.STYLE_TEMPLATE
    assert _contrast(palette["text"], chunk) >= 4.5, theme


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_lists_and_dialog_texts_have_their_own_rules(theme):
    # Without these a list shows Qt's grey header and blue selection, and a
    # ticked row's box is drawn by the Windows style (black on dark).
    sheet = style.build_stylesheet(theme)
    for selector in (
        "QTreeView::item:selected, QListView::item:selected", "QHeaderView::section", "QTreeView::indicator:checked",
        "QTreeView:focus, QListView:focus", "QLabel#dialogReason", "QLabel#dialogFacts", "QLabel#dialogNotice",
        'QLabel#dialogNotice[kind="warning"]', 'QLabel#dialogNotice[kind="blocker"]',
        "QToolButton#iconBtn::menu-indicator",
    ):
        assert selector + " {" in sheet, selector


def test_every_image_the_sheets_name_is_shipped_with_its_2x_twin_and_none_is_unused():
    import re

    named = {name for theme in style.PALETTES for name in re.findall(r"url\(pfimg:([^)]+)\)", style.build_stylesheet(theme))}
    shipped = {path.name for path in style.IMAGES_DIR.glob("*.png")}
    assert named and all(name.startswith(("light-", "dark-")) for name in named)
    assert shipped == named | {name.replace(".png", "@2x.png") for name in named}
    spec = (style.IMAGES_DIR.parents[2] / "scripts" / "PortableFix.spec").read_text(encoding="utf-8")
    assert '"portablefix", "gui", "images"' in spec


def test_alpha_tokens_pass_through_and_removed_tokens_are_gone():
    for theme, palette in style.PALETTES.items():
        tokens = style._tokens(theme)
        assert tokens["tint"] == palette["tint"] and "tint_rgb" not in tokens
        assert tokens["danger_fill_rgb"].count(",") == 2
        # No gradients, no dashed borders, no monospace on buttons or badges.
        sheet = style.build_stylesheet(theme)
        assert "qlineargradient" not in sheet and "dashed" not in sheet
        for removed in ("bg_end", "magenta", "run_a", "subtle", "dashed", "row_bg", "accent2", "custom_text"):
            assert removed not in palette


@pytest.mark.parametrize("theme", sorted(style.PALETTES))
def test_each_theme_builds_a_complete_stylesheet_with_its_own_colours(theme):
    sheet = style.build_stylesheet(theme)
    assert "$" not in sheet
    assert style.PALETTES[theme]["surface"] in sheet
    other = "light" if theme == "dark" else "dark"
    assert style.PALETTES[other]["accent"] not in sheet


def test_both_palettes_define_the_same_tokens_and_dark_is_the_default_sheet():
    assert style.PALETTES["dark"].keys() == style.PALETTES["light"].keys()
    assert style.STYLE == style.build_stylesheet("dark")


def test_set_theme_switches_stylesheet_risk_and_console_colours_in_place():
    console_colors = style.CONSOLE_COLORS
    assert style.set_theme("light") == "light"
    assert style.active_theme() == "light"
    assert style.stylesheet(high_contrast=False) == style.build_stylesheet("light")
    assert style.RISK_COLORS["SAFE"] == style.PALETTES["light"]["ok"]
    assert style.CONSOLE_COLORS is console_colors
    assert console_colors["error"] == style.PALETTES["light"]["bad"]
    assert style.avatar_colors("Fake App")[1] == style.PALETTES["light"]["avatar_fg"]
    # Windows High Contrast stays stylesheet-free in either theme.
    assert style.stylesheet(high_contrast=True) == ""
    assert style.set_theme("dark") == "dark"
    assert style.stylesheet(high_contrast=False) == style.STYLE
    assert console_colors["error"] == style.PALETTES["dark"]["bad"]


def test_risk_and_console_colours_are_readable_on_the_console_background_in_both_themes():
    for theme, palette in style.PALETTES.items():
        style.set_theme(theme)
        for color in (*style.RISK_COLORS.values(), *style.CONSOLE_COLORS.values()):
            assert _contrast(color, palette["inset"]) >= 4.5, (theme, color)


def test_auto_follows_the_os_colour_scheme_and_falls_back_to_dark(monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    class Hints:
        def __init__(self, scheme):
            self._scheme = scheme

        def colorScheme(self):
            return self._scheme

    class NoColorScheme:  # Qt older than 6.5
        pass

    for hints, expected in (
        (Hints(Qt.ColorScheme.Light), "light"),
        (Hints(Qt.ColorScheme.Dark), "dark"),
        (Hints(Qt.ColorScheme.Unknown), "dark"),
        (NoColorScheme(), "dark"),
    ):
        monkeypatch.setattr(QGuiApplication, "styleHints", staticmethod(lambda h=hints: h))
        assert style.resolve_theme("auto") == expected
    assert style.resolve_theme("light") == "light" and style.resolve_theme("dark") == "dark"

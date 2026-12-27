"""QSS theme of the PortableFix windows: a light and a dark palette (see
PALETTES / set_theme) and one stylesheet template for both.

Design direction: a quiet service tool. Neutral surfaces, one petrol-blue
accent, flat 1px borders, three radii (4 tags, 6 controls, 8 cards). Saturated
colour is kept for facts: risk level, run result and live mode. One red fill
(danger_fill) marks what really changes the PC: the live half of the mode
switch, the live strip, the Run button in live mode, the "Irreversible" tag.
Focus is always a 2px accent border with 1px less padding, so nothing moves.
"""

import ctypes
import re
import sys
from pathlib import Path
from string import Template

# Tick, radio dot and arrows, "<theme>-<name>.png" with an "@2x" twin that Qt
# picks on a scaled screen. PNG is read by QtGui itself (no image plugin). The
# tick and dot are in on_fill, the arrows in muted: draw them again when those
# two colours change. scripts/PortableFix.spec puts the folder into the exe.
IMAGES_DIR = Path(__file__).resolve().parent / "images"

# Colour tokens per theme. Every colour in the stylesheet (and every inline
# colour: risk badges, console tints, the avatar) comes from here; the
# translucent rgba() tints use the derived "<name>_rgb" ("r, g, b"). "tint"
# and "veil" are alphas (of 255): colour tints and the hover veil.
PALETTES = {
    "light": {
        "bg": "#f3f4f6",
        "surface": "#ffffff",
        "control": "#f6f7f9",
        "control_hover": "#eceef2",
        "inset": "#ffffff",
        "line": "#e3e6eb",
        "line_strong": "#cdd2da",
        "control_border": "#7b8493",
        "text": "#1b2029",
        "text_soft": "#394150",
        "muted": "#5a6473",
        "disabled": "#7f8897",
        "accent": "#0a6c84",
        "accent_hover": "#085a6e",
        "accent_text": "#07566a",
        "ok": "#14733a",
        "warn": "#8a5200",
        "bad": "#c2182f",
        "purple": "#6a3cc4",
        "on_fill": "#ffffff",
        "danger_fill": "#c2182f",
        "on_danger": "#ffffff",
        "console_text": "#24424c",
        "overlay": "#000000",
        "tint": 26,
        "veil": 10,
        "avatar_fg": "#0a2530",
        "avatar_bgs": ("#bfeaf6", "#b9dcff", "#bfeadf", "#d6cfff", "#bfeaee", "#c6defa"),
    },
    "dark": {
        "bg": "#15171c",
        "surface": "#1c1f26",
        "control": "#252932",
        "control_hover": "#2e333e",
        "inset": "#101216",
        "line": "#2b3039",
        "line_strong": "#3b414d",
        "control_border": "#7d8594",
        "text": "#e7eaef",
        "text_soft": "#c6ccd6",
        "muted": "#9ba4b3",
        "disabled": "#7d8594",
        "accent": "#5ec6df",
        "accent_hover": "#84d5e9",
        "accent_text": "#93dcee",
        "ok": "#55d08a",
        "warn": "#f2b442",
        "bad": "#ff7381",
        "purple": "#b896ff",
        "on_fill": "#111318",
        "danger_fill": "#cf2b41",
        "on_danger": "#ffffff",
        "console_text": "#b9d3da",
        "overlay": "#ffffff",
        "tint": 41,
        "veil": 13,
        "avatar_fg": "#06141a",
        "avatar_bgs": ("#5ee6ff", "#39c2ff", "#6bd4c2", "#8f7cff", "#4dd0e1", "#64b5f6"),
    },
}
THEMES = ("auto", "light", "dark")

# Risk / severity colours for the active theme. Mutated in place by
# set_theme so holders of a reference (the console) follow a live switch.
RISK_COLORS: dict[str, str] = {}
CONSOLE_COLORS: dict[str, str] = {}

_active = "dark"

# Heights are minimums built from padding + min-height + border, never fixed,
# so the Windows "Text size" slider can grow every control.
STYLE_TEMPLATE = """QMainWindow, QWidget#central, QDialog, QMessageBox {
    background: $bg;
}
QWidget {
    color: $text;
    font-family: 'Segoe UI';
    font-size: 10pt;
}

/* ---- headings and text roles ---- */
QLabel#appTitle, QLabel#summaryHeader {
    font-family: 'Sora', 'Segoe UI Semibold', 'Segoe UI';
    font-size: 12pt;
    font-weight: 600;
    color: $text;
}
QLabel#pageTitle {
    font-family: 'Sora', 'Segoe UI Semibold', 'Segoe UI';
    font-size: 14pt;
    font-weight: 600;
    color: $text;
}
QLabel#cardHeading, QLabel#sectionHeading {
    font-size: 11pt;
    font-weight: 600;
    color: $text;
    padding: 2px 0;
}
QLabel#mono {
    font-family: 'Cascadia Mono', 'Consolas';
    font-size: 9pt;
}
QLabel#tableHeader {
    font-size: 9pt;
    font-weight: 600;
    color: $muted;
    min-height: 27px;
    border-bottom: 1px solid $line_strong;
}
/* Muted text needs WCAG AA 4.5:1 on every surface it sits on (9pt text);
   tests/test_style.py checks both palettes. */
QLabel#selectionScope {
    color: $muted;
    font-size: 9pt;
}
QLabel#emptyState {
    color: $muted;
    font-size: 11pt;
    padding: 24px;
}
/* Small heading above a group of rows in the system panel. */
QLabel#sysinfoGroup {
    color: $muted;
    font-size: 9pt;
    font-weight: 600;
    padding-top: 6px;
}

/* ---- window bands ---- */
QFrame#topBar {
    background-color: $surface;
    border-bottom: 1px solid $line;
}
QFrame#runBar {
    background-color: $surface;
    border-top: 1px solid $line;
}
QFrame#runBar[live="true"] {
    border-top: 2px solid $danger_fill;
}
/* The live strip: the only full-width solid band. */
QLabel#liveModeBanner {
    background-color: $danger_fill;
    color: $on_danger;
    font-weight: 600;
    padding: 4px 12px;
    min-height: 20px;
}
QStatusBar {
    background-color: $bg;
    border-top: 1px solid $line;
    color: $muted;
    font-size: 9pt;
}
QStatusBar::item {
    border: none;
}
QFrame#dialogFooter {
    background-color: $surface;
    border-top: 1px solid $line;
}
/* Why the dialog's main button is disabled. */
QLabel#dialogReason {
    color: $warn;
    font-size: 9pt;
}
QLabel#dialogFacts {
    color: $muted;
    font-size: 9pt;
}
/* A banner inside a dialog; "kind" says which (info when unset). */
QLabel#dialogNotice {
    background-color: rgba($accent_rgb, $tint);
    border: 1px solid rgba($accent_rgb, 115);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 9pt;
    color: $text;
}
QLabel#dialogNotice[kind="warning"] {
    background-color: rgba($warn_rgb, $tint);
    border-color: rgba($warn_rgb, 115);
}
QLabel#dialogNotice[kind="blocker"] {
    background-color: rgba($bad_rgb, $tint);
    border-color: rgba($bad_rgb, 115);
}

/* ---- sidebar ---- */
QListWidget#categoryList {
    background-color: $bg;
    border: 1px solid transparent;
    border-right: 1px solid $line;
    border-radius: 0;
    padding: 8px;
    outline: none;
}
QListWidget#categoryList::item {
    padding: 5px 9px;
    border-radius: 6px;
    border-left: 3px solid transparent;
    color: $text_soft;
}
QListWidget#categoryList::item:hover {
    background-color: rgba($overlay_rgb, $veil);
}
QListWidget#categoryList::item:selected {
    background-color: rgba($accent_rgb, $tint);
    border-left: 3px solid $accent;
    color: $accent_text;
    font-weight: 600;
}
/* Keyboard focus: Qt draws no outline on list items, so the list's own
   border carries it (the current item is the selected one). */
QListWidget#categoryList:focus {
    border: 1px solid $accent;
}

/* ---- scrolling ---- */
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
}
QScrollBar::handle {
    background: $line_strong;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    min-height: 30px;
}
QScrollBar::handle:horizontal {
    min-width: 30px;
}
QScrollBar::handle:hover {
    background: $muted;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0;
    height: 0;
}
QSplitter::handle {
    background-color: $line;
}
QSplitter::handle:vertical {
    height: 4px;
}
QSplitter::handle:hover {
    background-color: $accent;
}

/* ---- cards, rows ---- */
QFrame#actionCard {
    background-color: $surface;
    border: 1px solid $line;
    border-radius: 8px;
}
/* Dashboard tiles are keyboard-focusable (Tab, then Enter/Space). */
QFrame#actionCard[tile="true"]:focus {
    border: 2px solid $accent;
}
QWidget#actionRow {
    border-top: 1px solid $line;
    min-height: 32px;
}
QWidget#actionRow:hover {
    background-color: rgba($overlay_rgb, $veil);
}
QFrame#historyRow {
    background: transparent;
    border: none;
    border-bottom: 1px solid $line;
}
QLabel#historyText {
    font-size: 9pt;
    color: $text_soft;
}
QWidget#actionDetailPanel {
    background-color: $bg;
    border-top: 1px solid $line;
}
QLabel#actionDetailDescription {
    color: $text_soft;
    font-size: 9pt;
}
QLabel#actionDetailLabel {
    font-size: 9pt;
    font-weight: 600;
    color: $muted;
}
QPlainTextEdit#actionDetailCommand, QPlainTextEdit#console {
    background-color: $inset;
    border: 1px solid $line;
    border-radius: 6px;
    padding: 6px;
    font-family: 'Cascadia Mono', 'Consolas';
    font-size: 9pt;
    color: $console_text;
}
QPlainTextEdit#console {
    padding: 8px;
}

/* ---- tags: risk, undo, admin ---- */
QLabel#riskBadge, QLabel#adminPill {
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 1px 6px;
    min-height: 16px;
    font-size: 9pt;
    font-weight: 600;
}
/* Most rows are safe, so this one stays quiet. */
QLabel#riskBadge[risk="SAFE"] {
    color: $ok;
    font-weight: normal;
    padding-left: 0;
}
QLabel#riskBadge[risk="MODERATE"] {
    background-color: rgba($warn_rgb, $tint);
    color: $warn;
}
QLabel#riskBadge[risk="DESTRUCTIVE"] {
    background-color: $danger_fill;
    color: $on_danger;
}
QLabel#riskBadge[risk="REQUIRES_REBOOT"] {
    background-color: rgba($purple_rgb, $tint);
    color: $purple;
}
QLabel#riskBadge[risk="UNDO"] {
    border-color: $line_strong;
    color: $text_soft;
    font-weight: normal;
}
/* Heavier than UNDO on purpose: no undo script is the fact to notice. */
QLabel#riskBadge[risk="NOUNDO"] {
    background-color: $control_hover;
    color: $text;
}
QLabel#riskBadge[risk="ADMIN"] {
    border-color: $warn;
    color: $warn;
    font-weight: normal;
}
QLabel#riskBadge[risk="CUSTOM"] {
    border-color: $purple;
    color: $purple;
    font-weight: normal;
}
QLabel#adminPill[admin="true"] {
    border-color: $ok;
    color: $ok;
    font-weight: normal;
}
QLabel#adminPill[admin="false"] {
    background-color: rgba($warn_rgb, $tint);
    color: $warn;
}
QLabel#actionStatus {
    font-size: 9pt;
    font-weight: 600;
}
QLabel#actionStatus[state="running"] { color: $warn; }
QLabel#actionStatus[state="ok"] { color: $ok; }
QLabel#actionStatus[state="fail"] { color: $bad; }
QLabel#actionStatus[checkChip="true"] {
    color: $muted;
    font-weight: normal;
}
QLabel#countPill {
    border-radius: 4px;
    padding: 1px 6px;
    font-family: 'Cascadia Mono', 'Consolas';
    font-size: 9pt;
}
QLabel#countPill[state="ok"] {
    background-color: rgba($ok_rgb, $tint);
    color: $ok;
}
QLabel#countPill[state="warn"] {
    background-color: rgba($warn_rgb, $tint);
    color: $warn;
}
QLabel#countPill[state="idle"] {
    /* Real content (the "0" before any analysis), not a disabled control -
       so it needs 4.5:1 like other text. */
    color: $muted;
}

/* ---- buttons ---- */
QPushButton {
    background-color: $control;
    border: 1px solid $control_border;
    border-radius: 6px;
    padding: 4px 12px;
    min-height: 18px;
}
QPushButton:hover {
    background-color: $control_hover;
}
QPushButton:focus {
    border: 2px solid $accent;
    padding: 3px 11px;
}
QDialogButtonBox QPushButton {
    min-height: 22px;
    min-width: 70px;
}

/* Primary: one per view. The border has the fill's colour, so the box is
   the same as every other button's. */
QPushButton#runButton {
    background-color: $accent;
    border: 1px solid $accent;
    color: $on_fill;
    font-weight: 600;
    padding: 5px 18px;
    min-height: 20px;
}
QPushButton#runButton:hover {
    background-color: $accent_hover;
    border-color: $accent_hover;
}
/* An accent ring would not show on the accent fill. */
QPushButton#runButton:focus {
    border: 2px solid $on_fill;
    padding: 4px 17px;
}
/* Live mode: red, so it is obvious the batch will change this PC. */
QPushButton#runButton[dryrun="false"] {
    background-color: $danger_fill;
    border-color: $danger_fill;
    color: $on_danger;
}
QPushButton#runButton[dryrun="false"]:hover {
    background-color: rgba($danger_fill_rgb, 220);
    border-color: rgba($danger_fill_rgb, 220);
}
QPushButton#runButton[dryrun="false"]:focus {
    border: 2px solid $on_danger;
}

/* Quiet buttons. */
QPushButton#selectionBtn, QToolButton#selectionBtn, QPushButton#panelBtn {
    background-color: transparent;
    border: 1px solid $line_strong;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 16px;  /* 24px with padding and border (WCAG 2.5.8) */
    font-size: 9pt;
    color: $text_soft;
}
QToolButton#selectionBtn::menu-indicator {
    image: none;
    width: 0px;
}
QPushButton#selectionBtn:hover, QToolButton#selectionBtn:hover, QPushButton#panelBtn:hover {
    background-color: $control_hover;
    color: $text;
}
QPushButton#selectionBtn[danger="true"], QPushButton#cancelButton {
    background-color: transparent;
    border: 1px solid $bad;
    color: $bad;
}
QPushButton#cancelButton {
    padding: 5px 12px;
    min-height: 20px;
}
QPushButton#selectionBtn[danger="true"]:hover, QPushButton#cancelButton:hover {
    background-color: rgba($bad_rgb, $tint);
    color: $bad;
}
QPushButton#selectionBtn:focus, QToolButton#selectionBtn:focus, QPushButton#panelBtn:focus,
QPushButton#selectionBtn[danger="true"]:focus {
    border: 2px solid $accent;
    padding: 2px 7px;
}
QPushButton#cancelButton:focus {
    border: 2px solid $accent;
    padding: 4px 11px;
}

/* Chips: presets, symptom suggestions, the job button. */
QPushButton#presetBtn, QPushButton#jobBtn {
    background-color: transparent;
    border: 1px solid $line_strong;
    border-radius: 6px;
    padding: 4px 10px;
    min-height: 16px;
    font-size: 9pt;
    color: $text_soft;
}
QPushButton#presetBtn:hover, QPushButton#jobBtn:hover {
    background-color: $control_hover;
    color: $text;
}
QPushButton#presetBtn:checked, QPushButton#jobBtn[set="true"] {
    background-color: rgba($accent_rgb, $tint);
    border-color: $accent;
    color: $accent_text;
}
QPushButton#presetBtn[custom="true"] {
    border-color: $purple;
    color: $purple;
}
QPushButton#presetBtn[custom="true"]:checked {
    background-color: rgba($purple_rgb, $tint);
}
QPushButton#presetBtn:focus, QPushButton#jobBtn:focus, QPushButton#presetBtn[custom="true"]:focus {
    border: 2px solid $accent;
    padding: 3px 9px;
}

/* Mode switch: two checkable buttons inside QFrame#modeSwitch. */
QFrame#modeSwitch {
    background-color: $control;
    border: 1px solid $control_border;
    border-radius: 6px;
}
/* 600 in both states: Qt sizes a button without :checked, so bold only there cut the text. */
QPushButton#modeBtn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 3px 12px;
    min-height: 16px;
    font-weight: 600;
    color: $text_soft;
}
QPushButton#modeBtn:hover {
    background-color: $control_hover;
}
QPushButton#modeBtn:checked {
    background-color: rgba($accent_rgb, $tint);
    border: 1px solid $accent;
    color: $accent_text;
}
QPushButton#modeBtn:disabled { color: $disabled; }
QPushButton#modeBtn:focus {
    border: 2px solid $accent;
    padding: 2px 11px;
}
QPushButton#modeBtn[live="true"]:checked {
    background-color: $danger_fill;
    border: 1px solid $danger_fill;
    color: $on_danger;
}
QPushButton#modeBtn[live="true"]:checked:focus { border: 2px solid $on_danger; }

/* After every button rule, so it also wins over the id rules above. */
QPushButton:disabled, QPushButton#runButton:disabled, QPushButton#runButton[dryrun="false"]:disabled,
QPushButton#cancelButton:disabled, QPushButton#selectionBtn:disabled, QToolButton#selectionBtn:disabled,
QPushButton#selectionBtn[danger="true"]:disabled, QPushButton#panelBtn:disabled,
QPushButton#presetBtn:disabled, QPushButton#presetBtn[custom="true"]:disabled, QPushButton#jobBtn:disabled {
    background-color: $control_hover;
    border: 1px solid $line_strong;
    color: $disabled;
}

/* ---- tool buttons ---- */
/* Keyboard focus on tool buttons: Qt draws no outline on them, and an id
   rule outranks a bare QToolButton:focus - so each id rule has its own 2px
   border, with 1px less padding to keep the size. */
QToolButton:focus {
    border: 1px solid $accent;
}
QToolButton#iconBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0;
    min-width: 26px;
    min-height: 26px;
}
QToolButton#iconBtn::menu-indicator {
    image: none;
    width: 0px;
}
QToolButton#iconBtn:hover {
    background-color: $control_hover;
}
QToolButton#iconBtn:focus {
    border: 2px solid $accent;
    min-width: 24px;
    min-height: 24px;
}
QToolButton#moduleGroupHeader {
    background: transparent;
    border: 2px solid transparent;
    border-radius: 6px;
    padding: 5px 4px;
    min-height: 22px;
    font-weight: 600;
    color: $text;
}
QToolButton#moduleGroupHeader:hover { color: $accent_text; }
QToolButton#moduleGroupHeader:focus { border-color: $accent; }
QToolButton#actionDetailToggle {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 3px 6px;
    min-height: 20px;
    min-width: 14px;
    font-size: 9pt;
    color: $text_soft;
}
QToolButton#actionDetailToggle:hover {
    background-color: $control_hover;
    color: $text;
}
QToolButton#actionDetailToggle:checked {
    border: 1px solid $accent;
    color: $accent;
}
QToolButton#actionDetailToggle:focus {
    border: 2px solid $accent;
    padding: 2px 5px;
}

/* ---- inputs ---- */
/* Selected text, not the Windows highlight colour. */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDateTimeEdit {
    selection-background-color: $accent;
    selection-color: $on_fill;
}
/* The calendar a date field opens: its bar and the row of day names take
   the Windows colours, its arrows are black images. */
QCalendarWidget QWidget#qt_calendar_navigationbar {
    background-color: $control;
}
QCalendarWidget QToolButton {
    color: $text;
    background-color: transparent;
}
QCalendarWidget QToolButton#qt_calendar_prevmonth {
    qproperty-icon: url(pfimg:$theme-left.png);
}
QCalendarWidget QToolButton#qt_calendar_nextmonth {
    qproperty-icon: url(pfimg:$theme-right.png);
}
QCalendarWidget QToolButton#qt_calendar_monthbutton {
    padding-right: 16px;
}
QCalendarWidget QToolButton::menu-indicator {
    image: url(pfimg:$theme-down.png);
    subcontrol-position: right center;
    width: 10px;
    height: 10px;
}
QCalendarWidget QAbstractItemView {
    alternate-background-color: $control;
    border-radius: 0;
}
QLineEdit, QComboBox, QSpinBox, QDateTimeEdit {
    background-color: $inset;
    border: 1px solid $control_border;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 20px;
    color: $text;
}
QLineEdit {
    placeholder-text-color: $muted;
}
QComboBox {
    min-width: 80px;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateTimeEdit:focus {
    border: 2px solid $accent;
    padding: 2px 7px;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDateTimeEdit:disabled {
    background-color: $bg;
    border: 1px solid $line_strong;
    color: $disabled;
}
/* The editor inside a spin box or date field: the frame is the outer one. */
QAbstractSpinBox QLineEdit, QAbstractSpinBox QLineEdit:focus, QAbstractSpinBox QLineEdit:disabled {
    background: transparent;
    border: none;
    padding: 0;
    min-height: 0;
}
/* Arrows are images (gui/images, one set per theme): a styled box draws none
   of its own. */
QComboBox::drop-down, QDateTimeEdit::drop-down {
    subcontrol-origin: border;
    subcontrol-position: center right;
    width: 24px;
    border: none;
}
QSpinBox::up-button, QSpinBox::down-button {
    subcontrol-origin: border;
    width: 20px;
    border: none;
    background: transparent;
}
QSpinBox::up-button {
    subcontrol-position: top right;
}
QSpinBox::down-button {
    subcontrol-position: bottom right;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background: rgba($overlay_rgb, $veil);
}
QComboBox::down-arrow, QDateTimeEdit::down-arrow, QSpinBox::down-arrow {
    image: url(pfimg:$theme-down.png);
    width: 10px;
    height: 10px;
}
QSpinBox::up-arrow {
    image: url(pfimg:$theme-up.png);
    width: 10px;
    height: 10px;
}
/* A button that opens a menu. */
QPushButton::menu-indicator {
    image: url(pfimg:$theme-down.png);
    subcontrol-origin: padding;
    subcontrol-position: center right;
    right: 8px;
    width: 10px;
    height: 10px;
}
/* Without these, plain text boxes and lists take the Windows palette: light
   text on white when Windows is light and the app is dark. */
QPlainTextEdit, QTextEdit, QAbstractItemView {
    background-color: $inset;
    border: 1px solid $line;
    border-radius: 6px;
    color: $text;
}
/* ---- lists and lists with columns (SPEC "Lists that look like tables") ---- */
QAbstractItemView {
    selection-background-color: rgba($accent_rgb, $tint);
    selection-color: $accent_text;
    outline: none;
}
/* One tab stop per list: its border carries the keyboard focus. */
QTreeView:focus, QListView:focus {
    border-color: $accent;
}
QTreeView::item {
    min-height: 26px;
    padding: 1px 6px;
    border: none;
    border-bottom: 1px solid $line;
}
QListView::item {
    padding: 3px 6px;
}
QTreeView::item:hover, QListView::item:hover {
    background-color: rgba($overlay_rgb, $veil);
}
QTreeView::item:selected, QListView::item:selected {
    background-color: rgba($accent_rgb, $tint);
    color: $accent_text;
}
QHeaderView {
    background-color: transparent;
    border: none;
}
QHeaderView::section {
    background-color: $inset;
    border: none;
    border-bottom: 1px solid $line_strong;
    padding: 5px 6px;
    font-size: 9pt;
    font-weight: 600;
    color: $muted;
}
QHeaderView::section:hover {
    color: $text;
}
QComboBox QAbstractItemView, QMenu {
    background-color: $surface;
    border: 1px solid $line_strong;
    border-radius: 0;
    padding: 4px;
    outline: none;
}
QComboBox QAbstractItemView {
    selection-background-color: rgba($accent_rgb, $tint);
    selection-color: $accent_text;
}
QComboBox QAbstractItemView::item {
    min-height: 28px;
    padding: 0 12px;
    border-radius: 4px;
}
/* Left padding leaves room for the tick of a checkable entry. */
QMenu::item {
    padding: 5px 12px 5px 28px;
    border-radius: 4px;
}
/* Same look as a check box: a styled item draws no tick of its own. */
QMenu::indicator {
    width: 14px;
    height: 14px;
    margin-left: 6px;
    border: 1px solid $control_border;
    border-radius: 3px;
    background: $inset;
}
QMenu::indicator:exclusive {
    border-radius: 8px;
}
QMenu::indicator:checked {
    background: $accent;
    border-color: $accent;
    image: url(pfimg:$theme-check.png);
}
QMenu::indicator:exclusive:checked {
    image: url(pfimg:$theme-dot.png);
}
QMenu::item:selected {
    background-color: rgba($accent_rgb, $tint);
    color: $accent_text;
}
QMenu::item:disabled {
    color: $disabled;
}
QMenu::separator {
    height: 1px;
    background: $line;
    margin: 4px 8px;
}

QCheckBox, QRadioButton {
    spacing: 8px;
    /* The transparent border is the keyboard focus ring (:focus);
       padding is 1px less so the row height stays the same. */
    padding: 3px 0;
    border: 1px solid transparent;
    border-radius: 4px;
}
QRadioButton:focus, QCheckBox:focus {
    border-color: $accent;
}
QCheckBox:disabled, QRadioButton:disabled {
    color: $disabled;
}
QCheckBox::indicator, QRadioButton::indicator, QTreeView::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid $control_border;
    border-radius: 3px;
    background: $inset;
}
QRadioButton::indicator {
    border-radius: 8px;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover, QTreeView::indicator:hover {
    border-color: $accent;
}
QCheckBox::indicator:checked, QRadioButton::indicator:checked, QTreeView::indicator:checked {
    background-color: $accent;
    border-color: $accent;
    image: url(pfimg:$theme-check.png);
}
QRadioButton::indicator:checked {
    image: url(pfimg:$theme-dot.png);
}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled, QTreeView::indicator:disabled {
    border-color: $line_strong;
    background: $bg;
}
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled,
QTreeView::indicator:checked:disabled {
    background-color: $disabled;
    border-color: $disabled;
}

/* ---- banners: one shape, the colour says which kind ---- */
QWidget#readonlyBanner, QLabel#targetUserBanner, QLabel#wingetBanner[state="warn"] {
    background-color: rgba($warn_rgb, $tint);
    border: 1px solid rgba($warn_rgb, 115);
    border-radius: 6px;
    color: $text;
}
QWidget#writeBanner {
    background-color: rgba($bad_rgb, $tint);
    border: 1px solid rgba($bad_rgb, 115);
    border-radius: 6px;
    color: $text;
}
QWidget#updateBanner, QFrame#firstRunBanner {
    background-color: rgba($accent_rgb, $tint);
    border: 1px solid rgba($accent_rgb, 115);
    border-radius: 6px;
    color: $text;
}
QLabel#targetUserBanner, QLabel#wingetBanner {
    padding: 6px 10px;
    font-size: 9pt;
}
QLabel#wingetBanner[state="ok"] {
    color: $muted;
}

/* ---- batch summary ---- */
QLabel#healthState {
    font-size: 9pt;
    font-weight: 600;
    color: $muted;
}
QLabel#healthState[state="ok"] { color: $ok; }
QLabel#healthState[state="attention"] { color: $warn; }
QLabel#healthState[state="critical"] { color: $bad; }
/* The word in front of each problem on the Overview. */
QLabel#healthTag {
    border-radius: 4px;
    padding: 1px 6px;
    min-height: 16px;
    font-size: 9pt;
    font-weight: 600;
    background-color: rgba($warn_rgb, $tint);
    color: $warn;
}
QLabel#healthTag[state="critical"] {
    background-color: rgba($bad_rgb, $tint);
    color: $bad;
}
QLabel#summaryDryRunNote {
    color: $warn;
    font-weight: 600;
}
QLabel#summaryRow[ok="true"] { color: $ok; }
QLabel#summaryRow[ok="false"] { color: $bad; }
QLabel#summaryHint { color: $muted; font-size: 9pt; padding-left: 14px; }
QLabel#summaryMetricName { color: $text; font-size: 9pt; }
QLabel#summaryMetricDelta {
    font-family: 'Cascadia Mono', 'Consolas';
    font-size: 9pt;
    font-weight: 600;
    color: $muted;
}
QLabel#summaryMetricDelta[trend="good"] { color: $ok; }
QLabel#summaryMetricDelta[trend="bad"] { color: $bad; }

/* ---- progress ---- */
/* shortcut: the bar still carries its text ("2 / 3"), so the chunk is a tint
   the text reads on; make it the 6px solid bar once the text sits beside it. */
QProgressBar#batchProgress {
    background-color: $control_hover;
    border: none;
    border-radius: 3px;
    text-align: center;
    font-size: 9pt;
    color: $text;
    min-height: 16px;
}
QProgressBar#batchProgress::chunk {
    background-color: rgba($accent_rgb, 90);
    border-radius: 3px;
}

/* A load reading under its row in the system panel. */
QProgressBar#meter {
    background-color: $control_hover;
    border: none;
    border-radius: 2px;
    min-height: 4px;
    max-height: 4px;
}
QProgressBar#meter::chunk {
    background-color: $accent;
    border-radius: 2px;
}

/* ---- tabs ---- */
QTabWidget::pane {
    background-color: $surface;
    border: 1px solid $line;
}
/* Selected is not bold: the tab's width comes from the normal font. */
QTabBar::tab {
    background: transparent;
    border: 2px solid transparent;
    padding: 4px 12px;
    color: $text_soft;
}
QTabBar::tab:selected {
    border-bottom-color: $accent;
    color: $text;
}
QTabBar::tab:focus {
    border-color: $accent;
}

QToolTip {
    background-color: $surface;
    color: $text;
    border: 1px solid $line_strong;
    border-radius: 4px;
    padding: 6px 8px;
}
QMessageBox QLabel {
    color: $text;
}
"""


def _tokens(name: str) -> dict:
    # Alphas ("tint", "veil") pass through; only colours get an "_rgb".
    tokens = {k: v for k, v in PALETTES[name].items() if isinstance(v, (str, int))}
    for key, value in [(k, v) for k, v in tokens.items() if isinstance(v, str)]:
        tokens[key + "_rgb"] = ", ".join(str(int(value[i:i + 2], 16)) for i in (1, 3, 5))
    tokens["theme"] = name  # the images' file name prefix
    return tokens


# The Windows "Text size" slider (Settings > Accessibility) as a factor. The
# stylesheet sets every font size in pt, which a QApplication font cannot
# override, so the factor is applied to the sheet itself.
_text_scale = 1.0
TEXT_SCALE_MAX = 2.25  # the slider's own ceiling (225 %)


def system_text_scale(read_registry=None) -> float:
    """Windows' "Text size" setting (the TextScaleFactor value under
    HKCU "Software/Microsoft/Accessibility" key, a percentage) as a factor; 1.0
    when unset or unreadable.
    `read_registry` stands in for the registry read so tests can drive it."""
    try:
        if read_registry is None:
            import winreg

            def read_registry():
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as key:
                    return winreg.QueryValueEx(key, "TextScaleFactor")[0]

        percent = read_registry()
    except (ImportError, OSError):
        return 1.0
    if not isinstance(percent, int) or isinstance(percent, bool) or not 100 <= percent <= TEXT_SCALE_MAX * 100:
        return 1.0
    return percent / 100


def set_text_scale(factor: float) -> None:
    global _text_scale
    _text_scale = min(max(float(factor), 1.0), TEXT_SCALE_MAX)


def text_scale() -> float:
    return _text_scale


def _scale_font_sizes(sheet: str, factor: float) -> str:
    if factor == 1.0:
        return sheet
    return re.sub(r"font-size: ([\d.]+)pt", lambda m: f"font-size: {float(m.group(1)) * factor:.1f}pt", sheet)


def build_stylesheet(name: str) -> str:
    return _scale_font_sizes(Template(STYLE_TEMPLATE).substitute(_tokens(name)), _text_scale)


def resolve_theme(setting: str) -> str:
    """"light" or "dark" for a Settings.theme value. "auto" follows the OS
    colour scheme (Qt 6.5+); anything unknown - older Qt, the offscreen
    platform, no QGuiApplication yet - falls back to dark."""
    if setting in PALETTES:
        return setting
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        scheme = getattr(QGuiApplication.styleHints(), "colorScheme", None)
        light = getattr(getattr(Qt, "ColorScheme", None), "Light", None)
        if scheme is not None and light is not None and scheme() == light:
            return "light"
    except Exception:
        pass
    return "dark"


def active_theme() -> str:
    return _active


def set_theme(setting: str) -> str:
    """Make `setting` (auto/light/dark) the theme stylesheet() builds and
    RISK_COLORS/CONSOLE_COLORS report. Returns the resolved name."""
    global _active
    _active = resolve_theme(setting)
    p = PALETTES[_active]
    RISK_COLORS.update(SAFE=p["ok"], MODERATE=p["warn"], DESTRUCTIVE=p["bad"], REQUIRES_REBOOT=p["purple"])
    # Console line tints by severity - the same ok/warn/fail colours the
    # action status labels and the summary rows already use.
    CONSOLE_COLORS.update(success=p["ok"], warning=p["warn"], error=p["bad"])
    return _active


def avatar_colors(name: str) -> tuple[str, str]:
    """(background, text) of the initials avatar for `name`, active theme."""
    p = PALETTES[_active]
    return p["avatar_bgs"][sum(ord(c) for c in name) % len(p["avatar_bgs"])], p["avatar_fg"]


set_theme("dark")
STYLE = build_stylesheet("dark")



# --- Windows High Contrast (research-accessibility.md Finding 3) ---
#
# A user who turned on High Contrast needs *their* colors (often yellow on
# black, or black on white at large contrast) - the theme above
# overrides every one of them. Qt already fills the application palette
# from the High Contrast system colors, so in that mode the app simply
# applies no stylesheet and lets the (Fusion) style paint with that palette.
# The QStyleHints color scheme is not enough to detect this: it only
# reports light/dark, not "the user needs forced colors".

SPI_GETHIGHCONTRAST = 0x0042
HCF_HIGHCONTRASTON = 0x00000001


class _HighContrastW(ctypes.Structure):
    # HIGHCONTRASTW from winuser.h.
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint32),
        ("lpszDefaultScheme", ctypes.c_void_p),
    ]


def is_high_contrast(system_parameters_info=None) -> bool:
    """True when Windows High Contrast is on.

    `system_parameters_info` stands in for user32.SystemParametersInfoW
    (same arguments, gets a ctypes pointer to the struct) so tests can
    drive it; off Windows, with no stand-in, this is always False."""
    if system_parameters_info is None:
        if sys.platform != "win32":
            return False
        try:
            system_parameters_info = ctypes.windll.user32.SystemParametersInfoW
        except (AttributeError, OSError):
            return False
    info = _HighContrastW()
    info.cbSize = ctypes.sizeof(info)
    try:
        ok = system_parameters_info(SPI_GETHIGHCONTRAST, info.cbSize, ctypes.pointer(info), 0)
    except (OSError, ctypes.ArgumentError):
        # Unknown is treated as "off" - the app's own theme is the default.
        return False
    return bool(ok) and bool(info.dwFlags & HCF_HIGHCONTRASTON)


def stylesheet(high_contrast: bool | None = None) -> str:
    """The stylesheet every window/dialog should apply (never STYLE directly),
    so High Contrast is honored everywhere consistently: "" in High
    Contrast mode, the active theme's sheet otherwise (set_theme). Checked on
    each call (it is cheap); High Contrast switched while the app runs fully
    applies after a restart."""
    if high_contrast is None:
        high_contrast = is_high_contrast()
    if high_contrast:
        return ""
    try:
        from PySide6.QtCore import QDir
    except ImportError:
        pass
    else:
        # "pfimg:" in the sheet. A prefix, not a path: the folder may hold
        # spaces, quotes or brackets (a user name under %TEMP% in the exe).
        QDir.setSearchPaths("pfimg", [str(IMAGES_DIR)])
    return build_stylesheet(_active)

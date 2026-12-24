"""First-run wizard (wave 3 U4): language, Home or Tech view with the
technician's name, how PortableFix keeps the PC safe. main.py runs it once,
before the main window is built, so the window starts in the chosen
language and view without a rebuild."""

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QLabel, QLineEdit, QRadioButton, QVBoxLayout, QWidget, QWizard, QWizardPage,
)

from . import style
from .. import i18n
from ..settings import MAX_TECHNICIAN_NAME_LENGTH, Settings

_STEPS = ("language", "mode", "dry_run")
_POINTS = ("first_run_point_mode", "first_run_point_risk", "first_run_point_undo")


def build(settings: Settings) -> QWizard:
    wizard = QWizard()
    wizard.setObjectName("firstRunWizard")
    wizard.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
    wizard.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
    style.set_theme(settings.theme)
    sheet = style.stylesheet()
    wizard.setStyleSheet(sheet)
    pages, bodies = [], []
    for _ in _STEPS:
        page = QWizardPage(wizard)
        body = QLabel()
        body.setWordWrap(True)
        QVBoxLayout(page).addWidget(body)
        pages.append(page)
        bodies.append(body)
        wizard.addPage(page)

    def radios(page: QWizardPage) -> tuple[QRadioButton, QRadioButton]:
        group = QButtonGroup(page)
        pair = (QRadioButton(page), QRadioButton(page))
        for radio in pair:
            group.addButton(radio)
            page.layout().addWidget(radio)
        return pair

    # Each language is named in itself, like the window's language button.
    wizard.lang_sk, wizard.lang_en = radios(pages[0])
    wizard.lang_sk.setText("Slovenčina")
    wizard.lang_en.setText("English")
    (wizard.lang_sk if settings.language == "sk" else wizard.lang_en).setChecked(True)
    pages[0].layout().addStretch(1)
    wizard.mode_home, wizard.mode_tech = radios(pages[1])
    (wizard.mode_home if settings.home_mode else wizard.mode_tech).setChecked(True)
    # Every report shows the technician's name; optional, and only asked
    # of someone who repairs PCs for others.
    name_label = QLabel()
    wizard.name_edit = QLineEdit(settings.technician_name)
    wizard.name_edit.setMaxLength(MAX_TECHNICIAN_NAME_LENGTH)
    name_label.setBuddy(wizard.name_edit)
    for widget in (name_label, wizard.name_edit):
        pages[1].layout().addWidget(widget)
        wizard.mode_tech.toggled.connect(widget.setEnabled)
        widget.setEnabled(wizard.mode_tech.isChecked())
    pages[1].layout().addStretch(1)
    # The three safety points of the dashboard's first-run card.
    points = [QLabel() for _ in _POINTS]
    for point in points:
        point.setWordWrap(True)
        pages[2].layout().addWidget(point)
    pages[2].layout().addStretch(1)

    def retranslate() -> None:
        language = "sk" if wizard.lang_sk.isChecked() else "en"

        def t(key: str) -> str:
            return i18n.translate(key, language)

        wizard.setWindowTitle(t("wizard_title"))
        for number, (page, body, step) in enumerate(zip(pages, bodies, _STEPS), start=1):
            page.setTitle(t(f"wizard_{step}_title"))
            page.setSubTitle(t("wizard_step").format(n=number, m=len(_STEPS)))
            # The language step no longer points at a button in the top bar (D6).
            body.setText(t("wizard_language_body_settings" if step == "language" else f"wizard_{step}_body"))
            body.setAccessibleName(body.text())
        name_label.setText(t("wizard_name_label"))
        wizard.name_edit.setAccessibleName(t("wizard_name_label"))
        for point, key in zip(points, _POINTS):
            point.setText("• " + t(key))
            point.setAccessibleName(point.text())
        wizard.mode_home.setText(t("wizard_mode_home"))
        wizard.mode_tech.setText(t("wizard_mode_tech"))
        for radio in (wizard.lang_sk, wizard.lang_en, wizard.mode_home, wizard.mode_tech):
            radio.setAccessibleName(radio.text())
        for button, key in (
            (QWizard.WizardButton.BackButton, "wizard_back"),
            (QWizard.WizardButton.NextButton, "wizard_next"),
            (QWizard.WizardButton.FinishButton, "wizard_finish"),
            (QWizard.WizardButton.CancelButton, "wizard_skip"),
        ):
            wizard.setButtonText(button, t(key))
            wizard.button(button).setAccessibleName(t(key))

    wizard.lang_sk.toggled.connect(lambda _checked: retranslate())
    retranslate()
    if sheet:
        # The two rule lines are painted from the palette's mid, light and base:
        # white on the dark theme. A style sheet stops palettes from being
        # inherited, so each plain inner widget gets the colours itself.
        wizard.restart()  # builds the rule lines now, as showing would
        line = QColor(style.PALETTES[style.active_theme()]["line_strong"])
        for inner in wizard.findChildren(QWidget):
            if type(inner) is QWidget:
                palette = inner.palette()
                for role in (QPalette.ColorRole.Light, QPalette.ColorRole.Mid, QPalette.ColorRole.Base):
                    palette.setColor(role, line)
                inner.setPalette(palette)
    return wizard


def apply(wizard: QWizard, settings: Settings, accepted: bool) -> None:
    """Skipped or finished, the wizard never comes back; only a finished
    one changes the language and the view."""
    settings.first_run_seen = True
    if accepted:
        settings.language = "sk" if wizard.lang_sk.isChecked() else "en"
        settings.home_mode = wizard.mode_home.isChecked()
        name = wizard.name_edit.text().strip()
        # An empty field never erases a name that is already set.
        if name and not settings.home_mode:
            settings.technician_name = name[:MAX_TECHNICIAN_NAME_LENGTH]


def run_once(settings: Settings) -> bool:
    """Shows the wizard if it was never seen; True when settings changed."""
    if settings.first_run_seen:
        return False
    wizard = build(settings)
    apply(wizard, settings, wizard.exec() == QDialog.DialogCode.Accepted)
    wizard.deleteLater()
    return True

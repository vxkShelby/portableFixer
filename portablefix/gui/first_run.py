"""First-run wizard (wave 3 U4): language, Home or Tech view, what DRY-RUN
means. main.py runs it once, before the main window is built, so the
window starts in the chosen language and view without a rebuild."""

from PySide6.QtWidgets import QButtonGroup, QDialog, QLabel, QRadioButton, QVBoxLayout, QWizard, QWizardPage

from . import style
from .. import i18n
from ..settings import Settings

_STEPS = ("language", "mode", "dry_run")


def build(settings: Settings) -> QWizard:
    wizard = QWizard()
    wizard.setObjectName("firstRunWizard")
    wizard.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
    wizard.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
    style.set_theme(settings.theme)
    wizard.setStyleSheet(style.stylesheet())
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
        page.layout().addStretch(1)
        return pair

    # Each language is named in itself, like the window's language button.
    wizard.lang_sk, wizard.lang_en = radios(pages[0])
    wizard.lang_sk.setText("Slovenčina")
    wizard.lang_en.setText("English")
    (wizard.lang_sk if settings.language == "sk" else wizard.lang_en).setChecked(True)
    wizard.mode_home, wizard.mode_tech = radios(pages[1])
    (wizard.mode_home if settings.home_mode else wizard.mode_tech).setChecked(True)
    pages[2].layout().addStretch(1)

    def retranslate() -> None:
        language = "sk" if wizard.lang_sk.isChecked() else "en"

        def t(key: str) -> str:
            return i18n.translate(key, language)

        wizard.setWindowTitle(t("wizard_title"))
        for page, body, step in zip(pages, bodies, _STEPS):
            page.setTitle(t(f"wizard_{step}_title"))
            body.setText(t(f"wizard_{step}_body"))
            body.setAccessibleName(body.text())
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
    return wizard


def apply(wizard: QWizard, settings: Settings, accepted: bool) -> None:
    """Skipped or finished, the wizard never comes back; only a finished
    one changes the language and the view."""
    settings.first_run_seen = True
    if accepted:
        settings.language = "sk" if wizard.lang_sk.isChecked() else "en"
        settings.home_mode = wizard.mode_home.isChecked()


def run_once(settings: Settings) -> bool:
    """Shows the wizard if it was never seen; True when settings changed."""
    if settings.first_run_seen:
        return False
    wizard = build(settings)
    apply(wizard, settings, wizard.exec() == QDialog.DialogCode.Accepted)
    wizard.deleteLater()
    return True

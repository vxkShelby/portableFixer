"""Wave 3 WP6: Home mode (U1) lists SAFE actions only and no uninstaller,
switching keeps the selection valid; the first-run wizard (U4) runs once."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QWizard

from portablefix.gui import first_run
from portablefix.gui.main_window import MainWindow
from portablefix.models import ModuleCategory
from portablefix.settings import Settings, load_settings

ACTIONS = (
    "module_id: m01_diagnostics\n"
    "actions:\n"
    "  - {id: look, label_sk: Pozri, label_en: Look, risk: SAFE, command: \"Write-Output 1\"}\n"
    "  - {id: change, label_sk: Zmen, label_en: Change, risk: MODERATE, command: \"Write-Output 2\"}\n"
)


@pytest.fixture
def no_winget_scan(monkeypatch):
    from portablefix import winget_updates

    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])


def _window(qtbot, tmp_path, **settings):
    module_dir = tmp_path / "Modules" / "m01_diagnostics"
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / "actions.yaml").write_text(ACTIONS, encoding="utf-8")
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", **settings),
        is_admin=True, run_id="run_home",
    )
    qtbot.addWidget(window)
    return window


def _idle(qtbot, window):
    from portablefix.gui.main_window import _thread_running

    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=30_000)


def test_home_mode_is_off_by_default_and_round_trips_strictly(tmp_path):
    assert Settings().home_mode is False
    settings_file = tmp_path / "Data" / "settings.json"
    settings_file.parent.mkdir()
    settings_file.write_text('{"home_mode": true}', encoding="utf-8")
    assert load_settings(tmp_path).home_mode is True
    settings_file.write_text('{"home_mode": "true"}', encoding="utf-8")
    assert load_settings(tmp_path).home_mode is False


def test_tech_mode_is_todays_full_view(qtbot, tmp_path, no_winget_scan):
    window = _window(qtbot, tmp_path)
    assert set(window._action_checkboxes) == {"look", "change"}
    assert ModuleCategory.UNINSTALLER in window._categories_order
    assert window.job_button.isVisibleTo(window)


def test_home_mode_lists_only_safe_actions_and_no_uninstaller(qtbot, tmp_path, no_winget_scan):
    window = _window(qtbot, tmp_path, home_mode=True)
    assert set(window._action_checkboxes) == {"look"}
    assert ModuleCategory.UNINSTALLER not in window._categories_order
    # The winget panel stays; the hand-over form's hardware tests do not.
    assert ModuleCategory.WINGET in window._categories_order
    assert window.hw_checklist is None and ModuleCategory.JOB not in window._categories_order
    assert ModuleCategory.REPORTS in window._categories_order
    assert window.risk_filter.isHidden()  # one risk level: nothing to filter
    assert not window.job_button.isVisibleTo(window)
    assert window.home_mode_notice.accessibleName()
    # A recommendation that names a non-SAFE action ticks only what is listed.
    window._apply_recommended_selection(["look", "change"], None)
    assert [a for a, cb in window._action_checkboxes.items() if cb.isChecked()] == ["look"]


def test_switching_modes_keeps_the_selection_valid(qtbot, tmp_path, no_winget_scan):
    window = _window(qtbot, tmp_path)
    _idle(qtbot, window)
    for checkbox in window._action_checkboxes.values():
        checkbox.setChecked(True)

    window._set_home_mode(True)
    assert load_settings(tmp_path).home_mode is True
    assert set(window._action_checkboxes) == {"look"}
    assert window._action_checkboxes["look"].isChecked()
    # No stale row of a widget the rebuild deleted.
    assert set(window._action_rows) == {"look"}
    assert "1" in window.run_button.text()

    window._set_home_mode(False)
    assert load_settings(tmp_path).home_mode is False
    assert window._action_checkboxes["look"].isChecked()
    assert not window._action_checkboxes["change"].isChecked()


def test_settings_menu_switches_home_mode(qtbot, tmp_path, no_winget_scan):
    window = _window(qtbot, tmp_path)
    _idle(qtbot, window)
    window.settings_button.click()
    dialog = window._settings_dialog
    assert dialog.view_radios[False].isChecked()
    dialog.view_radios[True].setChecked(True)
    # The view rebuilds the window, so it changes when the dialog closes.
    assert window.settings.home_mode is False
    dialog.reject()
    assert window.settings.home_mode is True
    assert set(window._action_checkboxes) == {"look"}


def test_wizard_applies_its_choices_and_sets_first_run_seen(qtbot):
    settings = Settings()
    wizard = first_run.build(settings)
    qtbot.addWidget(wizard)
    assert wizard.windowTitle() == "Vitajte v PortableFix"
    wizard.lang_en.setChecked(True)
    # The steps follow the language picked on the first one.
    assert wizard.windowTitle() == "Welcome to PortableFix"
    assert wizard.buttonText(QWizard.WizardButton.NextButton) == "Next >"
    assert wizard.mode_tech.isChecked()  # the default keeps today's view
    wizard.mode_home.setChecked(True)
    first_run.apply(wizard, settings, accepted=True)
    assert (settings.first_run_seen, settings.language, settings.home_mode) == (True, "en", True)


def test_wizard_counts_its_steps_asks_the_name_and_carries_the_safety_points(qtbot):
    from PySide6.QtWidgets import QLabel

    from portablefix import i18n

    settings = Settings(language="en", technician_name="Old Name")
    wizard = first_run.build(settings)
    qtbot.addWidget(wizard)
    pages = [wizard.page(page_id) for page_id in wizard.pageIds()]
    assert [page.subTitle() for page in pages] == ["Step 1 of 3", "Step 2 of 3", "Step 3 of 3"]
    texts = [label.text() for label in pages[0].findChildren(QLabel)]
    # D6: there is no language button at the top right any more.
    assert any("Settings" in text and "Ctrl+L" in text for text in texts) and not any("top right" in text for text in texts)
    last = " ".join(label.text() for label in pages[2].findChildren(QLabel))
    for key in ("first_run_point_mode", "first_run_point_risk", "first_run_point_undo"):
        assert i18n.translate(key, "en") in last

    # The name belongs to the technician view; Home hides nothing but disables it.
    assert wizard.name_edit.text() == "Old Name" and wizard.name_edit.isEnabled()
    wizard.name_edit.setText("  Jana Nova  ")
    first_run.apply(wizard, settings, accepted=True)
    assert settings.technician_name == "Jana Nova"
    wizard.name_edit.setText("")
    first_run.apply(wizard, settings, accepted=True)
    assert settings.technician_name == "Jana Nova"  # empty never erases
    wizard.mode_home.setChecked(True)
    assert not wizard.name_edit.isEnabled()
    wizard.name_edit.setText("Someone Else")
    first_run.apply(wizard, settings, accepted=True)
    assert settings.technician_name == "Jana Nova" and settings.home_mode
    # A skipped wizard changes nothing.
    other = Settings(language="en")
    wizard.mode_tech.setChecked(True)
    first_run.apply(wizard, other, accepted=False)
    assert other.technician_name == "" and other.first_run_seen


def test_wizard_runs_once_and_a_skip_changes_nothing_else(monkeypatch):
    shown = []

    def fake_exec(self):
        shown.append(self)
        self.lang_en.setChecked(True)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QWizard, "exec", fake_exec)
    settings = Settings()
    assert first_run.run_once(settings) is True
    assert (settings.first_run_seen, settings.language, settings.home_mode) == (True, "sk", False)
    assert first_run.run_once(settings) is False
    assert len(shown) == 1


def test_cli_does_not_read_the_mode():
    cli = Path(first_run.__file__).resolve().parent.parent / "cli.py"
    assert "home_mode" not in cli.read_text(encoding="utf-8")

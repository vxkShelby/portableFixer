"""P-11: the shop's standard app set in the winget panel - listed with the
already-installed apps unticked, installed one by one through the update
runner, with winget itself stubbed out."""

import json

from PySide6.QtWidgets import QCheckBox, QLabel, QMessageBox

from portablefix import winget_updates
from portablefix.audit_log import audit_log_path
from portablefix.gui.main_window import MainWindow, _thread_running
from portablefix.models import ModuleCategory
from portablefix.settings import Settings

from test_gui_main_window import _audit_entries, _make_base_dir, _panel_button, _panel_console_text, _stub_restore_point

_EXPORT = {
    "Sources": [
        {
            "Packages": [{"PackageIdentifier": "Fake.Browser"}, {"PackageIdentifier": "Fake.Zip"}],
            "SourceDetails": {"Name": "winget"},
        },
        {"Packages": [{"PackageIdentifier": "Fake.Corp"}], "SourceDetails": {"Name": "corp-repo"}},
    ]
}


def _window(qtbot, tmp_path, monkeypatch, run_id, dry_run, write_file=True, ignored=()):
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])
    monkeypatch.setattr(winget_updates, "list_installed_ids", lambda **_: {"fake.zip"})
    base_dir = _make_base_dir(tmp_path)
    if write_file:
        (base_dir / "Data").mkdir(exist_ok=True)
        winget_updates.standard_apps_path(base_dir).write_text(json.dumps(_EXPORT), encoding="utf-8")
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir,
        settings=Settings(language="en", dry_run=dry_run, winget_ignored_ids=list(ignored)),
        is_admin=True, run_id=run_id,
    )
    qtbot.addWidget(window)
    card = window._category_groups[ModuleCategory.DASHBOARD]
    qtbot.waitUntil(lambda: _panel_button(card, window._t("winget_refresh_button")).isEnabled(), timeout=10000)
    return window, card


def _rows(card):
    return {cb.toolTip(): cb for cb in card.findChildren(QCheckBox) if cb.toolTip().startswith("Fake.")}


def _open_set(qtbot, window, card):
    _panel_button(card, window._t("winget_std_button")).click()
    qtbot.waitUntil(lambda: len(_rows(card)) == 3, timeout=10000)
    return _rows(card)


def test_standard_set_lists_apps_with_the_installed_one_unticked(qtbot, tmp_path, monkeypatch):
    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_list", True)
    rows = _open_set(qtbot, window, card)
    assert rows["Fake.Browser"].isChecked()
    assert not rows["Fake.Zip"].isChecked()
    assert window._t("winget_std_installed_suffix") in rows["Fake.Zip"].text()
    # An unknown source is listed but can never be ticked or installed.
    assert not rows["Fake.Corp"].isChecked() and not rows["Fake.Corp"].isEnabled()
    assert window._t("winget_std_unsupported_suffix") in rows["Fake.Corp"].text()
    assert _panel_button(card, window._t("winget_std_install_button")).isEnabled()
    banner = window._t("winget_std_listed").format(count=3, installed=1)
    assert any(lb.text() == banner for lb in card.findChildren(QLabel))


def test_standard_set_missing_file_says_where_to_put_it(qtbot, tmp_path, monkeypatch):
    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_missing", True, write_file=False)
    _panel_button(card, window._t("winget_std_button")).click()
    text = window._t("winget_std_missing").format(path=winget_updates.standard_apps_path(tmp_path))
    assert any(lb.text() == text for lb in card.findChildren(QLabel))
    assert _rows(card) == {}


def test_standard_set_dry_run_only_previews_the_install_commands(qtbot, tmp_path, monkeypatch):
    installed = []
    monkeypatch.setattr(winget_updates, "install_package", lambda app, **_: installed.append(app) or (True, "", 0))
    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_dry", True)
    _open_set(qtbot, window, card)
    _panel_button(card, window._t("winget_std_install_button")).click()
    assert installed == [] and window._winget_update_runner is None
    console = _panel_console_text(card)
    assert "[DRY-RUN] winget install --id Fake.Browser --exact --source winget --scope machine" in console
    assert "Fake.Zip" not in console


def test_standard_set_installs_the_ticked_apps_one_by_one_through_the_runner(qtbot, tmp_path, monkeypatch):
    _stub_restore_point(monkeypatch)
    installed = []

    def fake_install(app, canceller=None, **_):
        installed.append(app.id)
        return True, f"installed {app.id}", 0

    monkeypatch.setattr(winget_updates, "install_package", fake_install)
    monkeypatch.setattr(winget_updates, "update_package", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_real", False)
    rows = _open_set(qtbot, window, card)
    rows["Fake.Zip"].setChecked(True)  # the technician re-ticks an installed one
    shown = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)

    _panel_button(card, window._t("winget_std_install_button")).click()

    summary = window._t("winget_std_summary").format(ok=2, failed=0)
    qtbot.waitUntil(lambda: summary in _panel_console_text(card), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    assert installed == ["Fake.Browser", "Fake.Zip"]
    assert "license terms" in shown[0] and "Fake.Browser (winget)" in shown[0] and "Fake.Corp" not in shown[0]
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_std_real")) if e["module_id"] == "_winget"]
    assert [e["action_id"] for e in entries] == ["Fake.Browser", "Fake.Zip"]
    assert entries[0]["command"].startswith("winget install --id Fake.Browser --exact")
    # The run ends with a fresh update scan, which leaves the install mode.
    assert _panel_button(card, window._t("winget_update_selected_button"))


def test_unignore_during_a_standard_set_install_neither_rescans_nor_loses_the_audit_entry(qtbot, tmp_path, monkeypatch):
    # G2-1: an Unignore click mid-run rescanned, wiped the rows and the run's
    # package lookup, and the finished install was never logged.
    import threading

    from PySide6.QtWidgets import QPushButton

    _stub_restore_point(monkeypatch)
    release = threading.Event()
    installed = []

    def fake_install(app, canceller=None, **_):
        installed.append(app.id)
        release.wait(10)
        return True, f"installed {app.id}", 0

    monkeypatch.setattr(winget_updates, "install_package", fake_install)
    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_unignore", False, ignored=["Fake.Old"])
    _open_set(qtbot, window, card)
    scans = []
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: scans.append(1) or [])
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)

    _panel_button(card, window._t("winget_std_install_button")).click()
    qtbot.waitUntil(lambda: installed == ["Fake.Browser"], timeout=10000)
    name = window._t("a11y_winget_unignore").format(name="Fake.Old")
    next(b for b in card.findChildren(QPushButton) if b.accessibleName() == name).click()
    assert scans == [] and "Fake.Old" not in window.settings.winget_ignored_ids
    release.set()

    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_std_unignore")) if e["module_id"] == "_winget"]
    assert [e["action_id"] for e in entries] == ["Fake.Browser"]
    assert entries[0]["command"].startswith("winget install --id Fake.Browser")


def test_import_never_ticks_an_unsupported_standard_set_row(qtbot, tmp_path, monkeypatch):
    # G2-3: import ticked the disabled third-source row.
    from PySide6.QtWidgets import QFileDialog

    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_import", True)
    rows = _open_set(qtbot, window, card)
    listing = tmp_path / "list.json"
    listing.write_text(json.dumps([{"id": "Fake.Corp"}, {"id": "Fake.Zip"}]), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(listing), ""))
    _panel_button(card, window._t("winget_import_button")).click()
    assert not rows["Fake.Corp"].isChecked()
    assert rows["Fake.Zip"].isChecked()


# --- W4 review items in the same panels -------------------------------------


def test_refresh_is_locked_while_a_scan_runs_so_scans_never_stack(qtbot, tmp_path, monkeypatch):
    # G5: two Refresh clicks during a scan used to start three runners.
    import threading

    release = threading.Event()
    calls = []

    def blocking_scan(**_):
        calls.append(1)
        release.wait(10)
        return []

    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_g5", True)
    monkeypatch.setattr(winget_updates, "list_outdated_packages", blocking_scan)
    refresh = _panel_button(card, window._t("winget_refresh_button"))
    refresh.click()
    qtbot.waitUntil(lambda: calls == [1], timeout=10000)
    assert not refresh.isEnabled()
    refresh.click()
    window._winget_apply_auto_check()  # nothing else may start one either
    release.set()
    qtbot.waitUntil(refresh.isEnabled, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    assert calls == [1]


def test_winget_search_console_and_interval_have_screen_reader_names(qtbot, tmp_path, monkeypatch):
    # G15 (winget part).
    from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit

    window, card = _window(qtbot, tmp_path, monkeypatch, "run_std_g15", True)
    names = {w.accessibleName() for cls in (QLineEdit, QPlainTextEdit, QComboBox) for w in card.findChildren(cls)}
    for key in ("a11y_winget_search", "a11y_winget_console", "a11y_winget_interval"):
        assert window._t(key) in names


def test_a_folded_system_panel_stops_polling(qtbot, tmp_path, monkeypatch):
    # G12: the folded panel kept ping.exe and the sensor thread running.
    window, _card = _window(qtbot, tmp_path, monkeypatch, "run_std_g12", True)
    window._start_sysinfo_polling()
    assert window._sysinfo_timer.isActive()
    window.sysinfo_toggle_button.click()
    assert not window._sysinfo_timer.isActive() and not window._hw_sensor_timer.isActive()
    window.sysinfo_toggle_button.click()
    assert window._sysinfo_timer.isActive()

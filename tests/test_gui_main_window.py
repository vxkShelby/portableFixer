import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from portablefix import backup_acl, elevation, undo
from portablefix.audit_log import audit_log_path
from portablefix.gui import confirm_dialog
from portablefix.gui.main_window import MainWindow
from portablefix.models import ModuleCategory
from portablefix.settings import Settings


def _write_module(base_dir, module_id, category, action_id, changes_system=None):
    module_dir = base_dir / "Modules" / module_id
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        f"module_id: {module_id}\n"
        f"category: {category}\n"
        "actions:\n"
        f"  - id: {action_id}\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        + (f"    changes_system: {str(changes_system).lower()}\n" if changes_system is not None else "")
        + "    command: \"Write-Output 'x'\"\n",
        encoding="utf-8",
    )

ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: hello
    label_sk: "Pozdrav"
    label_en: "Greeting"
    risk: SAFE
    command: "Write-Output 'hello-from-gui-test'"
    description_sk: "Test"
    description_en: "Test"
"""

MODERATE_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: risky
    label_sk: "Riskantna akcia"
    label_en: "Risky action"
    risk: MODERATE
    command: "Write-Output 'risky-ran'"
    description_sk: "Test"
    description_en: "Test"
"""


def _audit_entries(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _executed_action_ids(log_path: Path) -> list[str]:
    # Real action entries only - "_system" entries (restore point, declined
    # confirmations) name the action they guard in `subject` and don't
    # mean it ran.
    return [e["action_id"] for e in _audit_entries(log_path) if e["module_id"] != "_system"]


def _system_events(log_path: Path, kind: str) -> list[dict]:
    return [e for e in _audit_entries(log_path) if e["module_id"] == "_system" and e["action_id"] == kind]


# A ceiling, not a duration: the wait ends as soon as the batch does. A real
# PowerShell has taken more than 10 s to start on a busy CI runner.
BATCH_TIMEOUT_MS = 60_000


def _wait_batch_idle(qtbot, window, timeout=BATCH_TIMEOUT_MS):
    # Wait for the batch AND its (threaded) report to finish before the test
    # ends: otherwise qtbot's teardown closes a window mid-batch, closeEvent
    # asks "a batch is running, close anyway?", and headless that dialog
    # either hangs forever or (with conftest's guard) errors in teardown.
    qtbot.waitUntil(lambda: not window._batch_active and window._report_runner is None, timeout=timeout)


def _toggle_language(qtbot, window):
    # The winget scan the panel starts with the window locks the language
    # toggle (GUI review A1); on a PC with winget it takes seconds.
    from portablefix.gui.main_window import _thread_running

    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=90_000)
    window._on_toggle_language()


def _nav_labels(window) -> list[str]:
    """The navigation's entries, without the gaps between its groups."""
    nav = window.category_list
    return [nav.item(row).text() for row, category in enumerate(window._categories_order) if category is not None]


def _page_select(window, category, which: str) -> None:
    """The page header's Select menu on a category's page: "all" (what is
    shown), "safe" or "none"."""
    window._goto(category)
    getattr(window, f"page_select_{which}_action").trigger()


def _make_base_dir(tmp_path: Path, yaml_text: str = ACTIONS_YAML) -> Path:
    module_dir = tmp_path / "Modules" / "m01_diagnostics"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(yaml_text, encoding="utf-8")
    return tmp_path


def _fake_staged(tmp_path: Path, version: str | None):
    from portablefix.updater import StagedUpdate

    stage_dir = tmp_path / "_update_stage"
    root = stage_dir / "PortableFix"
    (root / "App").mkdir(parents=True, exist_ok=True)
    (root / "App" / "PortableFix.exe").write_bytes(b"new-exe")
    return StagedUpdate(stage_dir=stage_dir, stage_root=root, file_count=1, byte_count=7, version=version)


def _patch_update_flow(monkeypatch, tmp_path: Path, launch_results: list) -> dict:
    """Replaces the network, the staging and the updater spawn behind the
    real Download/Stage/Launch runners; returns the call counts. Nothing
    touches the real install folder (paths.get_base_dir() in a test)."""
    from portablefix import updater

    calls = {"download": 0, "stage": 0, "launch": 0}

    def fake_download(info, dest, on_progress=None, should_stop=None):
        calls["download"] += 1
        zip_path = dest / "PortableFix-update.zip"
        zip_path.write_bytes(b"zip")
        return zip_path

    def fake_stage(zip_path, install_dir, should_stop=None, progress=None, version=None):
        calls["stage"] += 1
        calls["staged_version"] = version
        return _fake_staged(tmp_path, version)

    def fake_launch(staged, install_dir, should_stop=None, **kwargs):
        calls["launch"] += 1
        return launch_results.pop(0)

    monkeypatch.setattr(updater, "download_update", fake_download)
    monkeypatch.setattr(updater, "is_writable", lambda p: True)
    monkeypatch.setattr(updater, "stage_update", fake_stage)
    monkeypatch.setattr(updater, "launch_swap", fake_launch)
    return calls


def test_main_window_loads_m01_actions(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    assert "hello" in window._action_checkboxes


def test_action_checkbox_shows_description_as_tooltip(qtbot, tmp_path):
    module_dir = tmp_path / "Modules" / "m01_diagnostics"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m01_diagnostics\n"
        "category: DIAGNOSTICS\n"
        "actions:\n"
        "  - id: described_action\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'x'\"\n"
        "    description_sk: \"Popis SK\"\n"
        "    description_en: \"Description EN\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_tooltip")
    qtbot.addWidget(window)
    assert window._action_checkboxes["described_action"].toolTip() == "Description EN"
    assert window._action_checkboxes["described_action"].accessibleDescription() == "Description EN"


def test_action_checkbox_accessible_name_includes_risk_level(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_a11y_name")
    qtbot.addWidget(window)

    name = window._action_checkboxes["first_action"].accessibleName()
    assert "First action" in name
    assert "Safe" in name


def test_action_status_update_appends_status_to_accessible_name(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_a11y_status")
    qtbot.addWidget(window)

    window._set_action_status("first_action", "ok", "OK (1.2s)")

    name = window._action_checkboxes["first_action"].accessibleName()
    assert "Safe" in name
    assert "OK (1.2s)" in name


def test_language_toggle_preserves_category_selection_and_focus(qtbot, tmp_path):
    base_dir = tmp_path
    _write_module(base_dir, "m01_diagnostics", "DIAGNOSTICS", "diag_action")
    _write_module(base_dir, "m02_cleanup", "CLEANUP", "clean_action")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_lang_focus")
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    qtbot.waitActive(window, timeout=5000)

    cleanup_row = window._categories_order.index(ModuleCategory.CLEANUP)
    window.category_list.setCurrentRow(cleanup_row)
    window._action_checkboxes["clean_action"].setFocus()
    # hasFocus() only reflects reality once the OS has actually handed this
    # window keyboard focus, which is asynchronous even after activateWindow().
    qtbot.waitUntil(lambda: window._action_checkboxes["clean_action"].hasFocus(), timeout=5000)

    _toggle_language(qtbot, window)

    assert window.category_list.currentRow() == cleanup_row
    qtbot.waitUntil(lambda: window._action_checkboxes["clean_action"].hasFocus(), timeout=5000)


def test_language_toggle_keeps_selection_console_search_and_size(qtbot, tmp_path):
    base_dir = tmp_path
    _write_module(base_dir, "m01_diagnostics", "DIAGNOSTICS", "diag_action")
    _write_module(base_dir, "m02_cleanup", "CLEANUP", "clean_action")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_lang_state")
    qtbot.addWidget(window)
    window._action_checkboxes["clean_action"].setChecked(True)
    window._append_console("kept console line")
    window.search_box.setText("clean")
    window.symptom_box.setText("slow")
    window.resize(1111, 700)
    old_console = window.console

    _toggle_language(qtbot, window)

    assert window.console is not old_console
    assert window._action_checkboxes["clean_action"].isChecked()
    assert not window._action_checkboxes["diag_action"].isChecked()
    assert "kept console line" in window.console.toPlainText()
    assert window.search_box.text() == "clean"
    assert window.symptom_box.text() == "slow"
    assert (window.width(), window.height()) == (1111, 700)


def test_risk_levels_read_in_plain_words_with_a_shape_and_keep_the_enum_in_the_tooltip(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    from portablefix import i18n
    from portablefix.models import RiskLevel

    base_dir = _make_base_dir(tmp_path, MIXED_RISK_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="sk"), is_admin=True, run_id="run_risk_text")
    qtbot.addWidget(window)

    badge = next(
        lb for lb in window._action_checkboxes["destructive_one"].parentWidget().findChildren(QLabel)
        if lb.objectName() == "riskBadge"
    )

    assert badge.text() == "■ Nevratné" and badge.toolTip() == "DESTRUCTIVE"
    assert window._risk_text(RiskLevel.REQUIRES_REBOOT) == "↻ Vyžaduje reštart"
    assert window.global_select_destructive_button.text() == "Len ■ Nevratné"
    assert i18n.risk_text("MODERATE", "en") == "▲ Changes settings"
    assert i18n.risk_text("SAFE", "en", glyph=False) == "Safe"


def test_glyph_only_controls_have_accessible_names_and_ctrl_l_switches_the_language(qtbot, tmp_path):
    from PySide6.QtGui import QKeySequence

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_a11y_glyphs")
    qtbot.addWidget(window)

    assert window.search_box.accessibleName() == window._t("search_placeholder")
    # The output tools carry text now; the icon-only buttons are named.
    assert window.console_popout_button.text() and window.console_fullscreen_button.text()
    for button in (window.settings_button, window.sysinfo_toggle_button, window.console_close_button):
        assert button.accessibleName()
    assert window._action_detail_toggles["hello"].accessibleName() == "Show details: Greeting"
    assert window.update_button.accessibleName() == "Update PortableFix"
    assert window.update_dismiss_button.accessibleName() == "Dismiss the update notice"
    window._begin_update_step("download")
    assert window.progress_bar.accessibleName() == window._t("update_downloading")
    window._end_update_step()
    assert window.progress_bar.accessibleName() == ""
    assert QKeySequence("Ctrl+L") in [s.key() for s in window._extra_shortcuts]


def test_select_all_recounts_the_status_bar_once(qtbot, tmp_path, monkeypatch):
    from portablefix.models import RiskLevel

    base_dir = tmp_path
    _write_module(base_dir, "m01_diagnostics", "DIAGNOSTICS", "diag_action")
    _write_module(base_dir, "m02_cleanup", "CLEANUP", "clean_action")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_bulk_once")
    qtbot.addWidget(window)
    calls = []
    original = window._update_status_bar
    monkeypatch.setattr(window, "_update_status_bar", lambda: calls.append(1) or original())

    window._apply_selection(list(window._action_checkboxes), "all")

    assert len(calls) == 1
    assert all(cb.isChecked() for cb in window._action_checkboxes.values())
    assert window.selection_summary_button.text() == f"Selected: 2 · highest risk {window._risk_text(RiskLevel.SAFE)}"
    window._action_checkboxes["clean_action"].setChecked(False)  # a single click still updates
    assert len(calls) == 2


def test_language_toggle_closes_a_popped_out_console_first(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_lang_popout")
    qtbot.addWidget(window)
    window._on_console_popout_clicked()
    popped = window._console_window
    assert popped is not None
    window._append_console("popped line")

    _toggle_language(qtbot, window)

    assert not popped.isVisible()
    assert "popped line" in window.console.toPlainText()
    assert window._console_window is None
    # G2-11: the closed pop-out is deleted, not left hidden.
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    from shiboken6 import isValid

    assert not isValid(popped)


def test_run_selected_action_writes_console_and_audit_log(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="sk", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    log_path = audit_log_path(base_dir, "testrun")
    qtbot.waitUntil(lambda: log_path.exists() and log_path.read_text(encoding="utf-8").strip() != "", timeout=10000)

    assert "hello-from-gui-test" in window.console.toPlainText()
    line = log_path.read_text(encoding="utf-8").splitlines()[0]
    entry = json.loads(line)
    assert entry["action_id"] == "hello"
    assert entry["exit_code"] == 0


_PROBLEM_KEYWORD_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: diag_check
    label_sk: "Kontrola"
    label_en: "Check"
    risk: SAFE
    command: 'Write-Output ''STATE: BROKEN''; Write-Output ''PFJSON:{"findings": [{"id": "disk.test", "severity": "critical", "area": "disk", "msg_sk": "Zle", "msg_en": "Broken", "fix": ["fix_it"]}]}'''
  - id: fix_it
    label_sk: "Oprava"
    label_en: "Fix"
    risk: MODERATE
    command: "Write-Output 'fixed'"
"""


def test_diagnostic_action_with_matching_output_recommends_fix(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _PROBLEM_KEYWORD_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(dry_run=False), is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    window._action_checkboxes["diag_check"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)
    # Research G02: the finding (not a keyword in the text) recommends the
    # fix, lands in the audit log and turns the Disk area critical.
    assert window._recommended_ids() == ["fix_it"]
    entries = [json.loads(line) for line in audit_log_path(base_dir, "testrun").read_text(encoding="utf-8").splitlines()]
    diag = next(e for e in entries if e["action_id"] == "diag_check")
    assert [f["id"] for f in diag["findings"]] == ["disk.test"]
    assert "PFJSON" not in diag["output"]
    window._refresh_dashboard()
    tile, state_label, _ = window._health_tiles["disk"]
    assert state_label.property("state") == "critical"
    assert "Zle" in tile.toolTip() or "Broken" in tile.toolTip()
    assert set(window._fix_buttons) == {"disk.test"}


def test_diagnostic_action_with_no_matching_output_recommends_nothing(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(dry_run=False), is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)
    assert window._recommended_ids() == []


_USER_TEMP_ACTIONS_YAML = """
module_id: m02_cleanup
actions:
  - id: user_temp
    label_sk: "X"
    label_en: "User temp files"
    risk: SAFE
    command: "Write-Output 'user-temp-ran'"
"""


def test_user_temp_action_is_blocked_when_app_is_temp_root_or_temp_is_redirected(qtbot, tmp_path, monkeypatch):
    # Regression test for the wiring in _dispatch_action, not paths.py's own
    # logic (already covered by tests/test_paths.py) - this is the choke
    # point a future refactor of _dispatch_action could silently break
    # (reordering the check past the dry-run branch, forgetting to call
    # _run_next() and stalling the queue) for a bug that has already
    # recurred twice in the field.
    from portablefix.gui import main_window as mw_module

    base_dir = _make_base_dir(tmp_path, _USER_TEMP_ACTIONS_YAML)
    sentinel = tmp_path / "faketemp"
    sentinel.mkdir()
    monkeypatch.setattr(mw_module.paths, "compute_temp_protected_child", lambda app_dir: sentinel)
    monkeypatch.setattr(mw_module.paths, "resolve_temp_root", lambda: sentinel)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="testrun_blocked")
    qtbot.addWidget(window)
    window._action_checkboxes["user_temp"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)
    assert len(warnings) == 1
    assert "user-temp-ran" not in window.console.toPlainText()


_TWO_SAFE_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: first_action
    label_sk: "X"
    label_en: "First action"
    risk: SAFE
    command: "Write-Output 'first-ran'"
  - id: second_action
    label_sk: "X"
    label_en: "Second action"
    risk: SAFE
    command: "Write-Output 'second-ran'"
"""


def test_batch_continues_past_disk_write_failure_instead_of_stalling(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw_module

    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_diskfail")
    qtbot.addWidget(window)
    window._action_checkboxes["first_action"].setChecked(True)
    window._action_checkboxes["second_action"].setChecked(True)

    def raise_oserror(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(mw_module, "append_entry", raise_oserror)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)

    assert "second-ran" in window.console.toPlainText()
    assert window.console.toPlainText().count("Disk write failed") == 2


def test_batch_stops_when_app_dir_disappears_mid_run(qtbot, tmp_path, monkeypatch):
    # Regression test for the mid-batch integrity guard in _run_next: if the
    # app's own install folder vanishes between two queued actions (the real
    # incident this guard exists for - something external wiped it out from
    # under the running process), the batch must stop immediately instead of
    # dispatching the next action against a filesystem state nobody can
    # reason about, and it must say so loudly rather than silently continue.
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_dir_gone")
    qtbot.addWidget(window)
    window._action_checkboxes["first_action"].setChecked(True)
    window._action_checkboxes["second_action"].setChecked(True)

    calls = {"n": 0}

    def fake_intact():
        calls["n"] += 1
        return calls["n"] == 1  # intact for the first dispatch, gone before the second

    monkeypatch.setattr(window, "_app_dir_intact", fake_intact)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a) or QMessageBox.Ok)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)

    assert "first-ran" in window.console.toPlainText()
    assert "second-ran" not in window.console.toPlainText()
    assert window._queue == []
    assert len(warnings) == 1

    log_path = audit_log_path(base_dir, "run_dir_gone")
    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["module_id"] == "_system" and e["action_id"] == "integrity_guard" for e in entries)


def test_single_action_run_also_stops_when_app_dir_missing_before_dispatch(qtbot, tmp_path, monkeypatch):
    # The guard must not be batch-only: a run with a single selected action
    # goes through the exact same _queue/_run_next path, and this must not
    # false-positive for the normal case either (this test's fake_intact
    # only ever returns False, proving the guard fires even for a 1-item
    # queue rather than being skipped as "too small to be a real batch").
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_single_gone")
    qtbot.addWidget(window)
    window._action_checkboxes["first_action"].setChecked(True)

    monkeypatch.setattr(window, "_app_dir_intact", lambda: False)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a) or QMessageBox.Ok)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)

    assert "first-ran" not in window.console.toPlainText()
    assert window._queue == []
    assert len(warnings) == 1


def test_main_window_warns_but_still_opens_when_one_module_is_broken(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    broken_dir = base_dir / "Modules" / "m02_cleanup"
    broken_dir.mkdir(parents=True)
    (broken_dir / "actions.yaml").write_text("module_id: [unclosed\n  bad: yaml:\n", encoding="utf-8")

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a) or QMessageBox.Ok)

    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_broken_module")
    qtbot.addWidget(window)

    assert len(warnings) == 1
    assert any("m02_cleanup" in str(arg) for arg in warnings[0])
    assert [m.module_id for m in window.modules] == ["m01_diagnostics"]


def test_main_window_warns_when_no_modules_found(qtbot, tmp_path, monkeypatch):
    (tmp_path / "Modules").mkdir()

    from portablefix.gui import style

    warnings = []
    # G2-4: the parent's sheet when the box opens is the one the box inherits.
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[0].styleSheet()) or QMessageBox.Ok)

    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(), is_admin=True, run_id="run_no_modules")
    qtbot.addWidget(window)

    assert warnings == [style.stylesheet()]
    assert window.modules == []


def test_closing_the_window_still_ends_the_app_although_it_hides_first(qtbot, tmp_path):
    # G6 hides the window inside closeEvent; Qt must still see the last
    # window closed, or every close would leave the process running.
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_close_quits")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    app = QApplication.instance()
    assert app.quitOnLastWindowClosed()
    # Qt quits on the last window only inside app.exec(), as main() runs it.
    QTimer.singleShot(0, window.close)
    QTimer.singleShot(20_000, lambda: app.exit(2))
    assert app.exec() == 0


def test_restart_as_admin_button_visibility(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    readonly_window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun"
    )
    qtbot.addWidget(readonly_window)
    readonly_window.show()
    assert readonly_window.restart_admin_button.isVisible()

    admin_window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="testrun"
    )
    qtbot.addWidget(admin_window)
    admin_window.show()
    assert not admin_window.restart_admin_button.isVisible()


def test_audit_log_written_to_state_dir_not_assets_dir(qtbot, tmp_path):
    """Fix 1: Modules must be read from assets_dir while audit log writes to state_dir."""
    assets_dir = _make_base_dir(tmp_path / "usb")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings = Settings(language="sk", dry_run=False)
    window = MainWindow(
        assets_dir=assets_dir, state_dir=state_dir, settings=settings, is_admin=True, run_id="testrun"
    )
    qtbot.addWidget(window)
    assert "hello" in window._action_checkboxes  # module was read from assets_dir
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    log_path = audit_log_path(state_dir, "testrun")
    qtbot.waitUntil(lambda: log_path.exists() and log_path.read_text(encoding="utf-8").strip() != "", timeout=10000)

    assert "hello-from-gui-test" in window.console.toPlainText()
    assert not audit_log_path(assets_dir, "testrun").exists()
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["action_id"] == "hello"
    assert entry["exit_code"] == 0


def test_restart_as_admin_shows_warning_on_failure(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)

    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: 2)  # <=32 means failure/cancel
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    window._on_restart_as_admin()

    assert len(warnings) == 1


def test_restart_as_admin_closes_window_on_success(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)
    window.show()

    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: 42)  # >32 means success
    closed = []
    monkeypatch.setattr(window, "close", lambda: closed.append(True))

    window._on_restart_as_admin()

    assert closed == [True]


def test_restart_as_admin_is_locked_while_a_batch_runs(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=False, run_id="run_admin_batch")
    qtbot.addWidget(window)
    calls = []
    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: calls.append(a) or 42)
    window._batch_active = True
    window._queue = ["hello"]
    window._queue_total = 2

    # The language toggle does nothing mid-batch (G17); a rebuild that does
    # happen must still hand the button back locked.
    window._build_ui()

    assert window.restart_admin_button.isEnabled() is False
    window._on_restart_as_admin()  # a stray call (keyboard/test) must not raise UAC either
    assert calls == []
    assert window.statusBar().currentMessage() == window._t("restart_admin_busy")
    window._batch_active = False
    window._queue = []


def test_restart_as_admin_passes_sys_argv_when_not_frozen(qtbot, tmp_path, monkeypatch):
    import sys as sys_module

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)

    monkeypatch.delattr(sys_module, "frozen", raising=False)
    calls = []
    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: calls.append(a) or 42)
    monkeypatch.setattr(window, "close", lambda: None)

    window._on_restart_as_admin()

    assert calls[0][1] == sys_module.argv


def test_restart_as_admin_passes_no_args_when_frozen(qtbot, tmp_path, monkeypatch):
    import sys as sys_module

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)

    monkeypatch.setattr(sys_module, "frozen", True, raising=False)
    monkeypatch.setattr(elevation, "elevation_blockers", lambda base_dir, should_stop=None: [])
    calls = []
    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: calls.append(a) or 42)
    monkeypatch.setattr(window, "close", lambda: None)

    window._on_restart_as_admin()

    qtbot.waitUntil(lambda: bool(calls), timeout=5000)
    assert calls[0][1] == []


def test_restart_as_admin_refuses_when_the_files_do_not_match_the_manifest(qtbot, tmp_path, monkeypatch):
    # S6: the frozen app re-hashes App/, Modules/, Vendor/ before UAC; a
    # changed file means no elevation and a "re-copy the stick" message.
    import sys as sys_module

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)
    monkeypatch.setattr(sys_module, "frozen", True, raising=False)
    checked = []
    monkeypatch.setattr(
        elevation, "elevation_blockers", lambda base_dir, should_stop=None: checked.append(base_dir) or ["App/PortableFix.exe"]
    )
    calls, warnings = [], []
    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: calls.append(a) or 42)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))

    window._on_restart_as_admin()

    qtbot.waitUntil(lambda: bool(warnings), timeout=5000)
    assert calls == [] and checked == [Path(base_dir)]
    assert "App/PortableFix.exe" in warnings[0][2] and "again" in warnings[0][2]


def test_restart_as_admin_makes_the_new_instance_wait_for_this_one(qtbot, tmp_path, monkeypatch):
    # Without --wait-pid the elevated copy raced this one for the
    # single-instance mutex and usually lost - "already running", no app.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=False, run_id="testrun")
    qtbot.addWidget(window)
    calls = []
    monkeypatch.setattr(elevation, "relaunch_as_admin", lambda *a, **k: calls.append(k) or 42)
    monkeypatch.setattr(window, "close", lambda: None)

    window._on_restart_as_admin()

    assert calls[0]["wait_pids"][0] == os.getpid()


def test_language_toggle_flips_language_and_labels(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="sk")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="testrun")
    qtbot.addWidget(window)

    assert window.settings.language == "sk"
    assert window.run_button.text() == "Náhľad vybraných (nič nezmení)"  # dry-run is the default

    _toggle_language(qtbot, window)

    assert window.settings.language == "en"
    assert window.run_button.text() == "Preview selected (no changes)"


def test_moderate_risk_action_declined_does_not_run_but_logs_the_decline(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path, MODERATE_ACTIONS_YAML)
    settings = Settings(language="sk", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    window._action_checkboxes["risky"].setChecked(True)

    # G12: the decline now happens on the batch review screen.
    _answer_review(monkeypatch, accept=False)

    window.run_selected_actions()

    qtbot.wait(300)
    assert "risky-ran" not in window.console.toPlainText()
    # Not run - but the "No" itself is on record (research-reporting.md F2).
    log_path = audit_log_path(base_dir, "testrun")
    assert "risky" not in _executed_action_ids(log_path)
    assert [e["subject"] for e in _system_events(log_path, "risk_declined")] == ["m01_diagnostics/risky"]


def test_moderate_risk_action_accepted_runs_and_logs(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    # G24: a MODERATE change gets a restore point whatever its category.
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    base_dir = _make_base_dir(tmp_path, MODERATE_ACTIONS_YAML)
    settings = Settings(language="sk", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="testrun")
    qtbot.addWidget(window)
    window._action_checkboxes["risky"].setChecked(True)

    # G12: confirmed once on the batch review screen.
    _answer_review(monkeypatch)

    window.run_selected_actions()

    log_path = audit_log_path(base_dir, "testrun")
    # The review's own "_system" entry is written first now.
    qtbot.waitUntil(lambda: "risky" in _executed_action_ids(log_path), timeout=10000)

    assert "risky-ran" in window.console.toPlainText()
    entry = next(e for e in _audit_entries(log_path) if e["module_id"] != "_system")
    assert entry["action_id"] == "risky"
    assert entry["exit_code"] == 0


DESTRUCTIVE_ACTIONS_YAML = """
module_id: m02_cleanup
actions:
  - id: risky_thing
    label_sk: "Riskantna vec"
    label_en: "Risky thing"
    risk: DESTRUCTIVE
    command: "Write-Output 'destructive-ran'"
    preview_command: "Write-Output 'destructive-preview'"
    description_sk: "Test"
    description_en: "Test"
  - id: safe_thing
    label_sk: "Bezpecna vec"
    label_en: "Safe thing"
    risk: SAFE
    command: "Write-Output 'safe-ran'"
    preview_command: "Write-Output 'safe-preview'"
    description_sk: "Test"
    description_en: "Test"
"""


def _make_destructive_base_dir(tmp_path):
    module_dir = tmp_path / "Modules" / "m02_cleanup"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(DESTRUCTIVE_ACTIONS_YAML, encoding="utf-8")
    return tmp_path


def test_dry_run_with_preview_command_runs_preview_not_real_command(qtbot, tmp_path):
    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_preview"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["safe_thing"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: "safe-preview" in window.console.toPlainText(), timeout=10000)
    assert "safe-ran" not in window.console.toPlainText()
    _wait_batch_idle(qtbot, window)


def test_destructive_action_declined_at_hard_confirm_is_not_run(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    # G12: confirmed on the review screen without ticking "I understand,
    # irreversible" for the DESTRUCTIVE action - that action is declined.
    _answer_review(monkeypatch, tick=False)

    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_decline"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)
    window._action_checkboxes["safe_thing"].setChecked(True)

    window.run_selected_actions()

    from portablefix.audit_log import audit_log_path
    log_path = audit_log_path(base_dir, "run_decline")
    # A synthetic restore_point entry is written first (real execution
    # order), so waiting for "non-empty" alone would resolve before
    # safe_thing has actually run - wait for its specific entry instead.
    qtbot.waitUntil(
        lambda: log_path.exists() and "safe_thing" in log_path.read_text(encoding="utf-8"), timeout=10000
    )

    executed = _executed_action_ids(log_path)
    assert "risky_thing" not in executed
    assert "safe_thing" in executed
    declined = _system_events(log_path, "risk_declined")
    assert len(declined) == 1 and declined[0]["subject"].endswith("/risky_thing")
    assert declined[0]["risk"] == "DESTRUCTIVE"
    assert "confirm" not in declined[0]["warning_text"]  # the real translated copy, not a key
    assert declined[0]["warning_text"]


def test_dry_run_destructive_action_never_creates_restore_point(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from portablefix import restore_point

    def fail_if_called(description):
        raise AssertionError("create_restore_point must not be called in dry-run")

    monkeypatch.setattr(restore_point, "create_restore_point", fail_if_called)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: QMessageBox.Yes))

    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_dryrun_destructive"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: "destructive-preview" in window.console.toPlainText(), timeout=10000)
    assert "destructive-ran" not in window.console.toPlainText()
    _wait_batch_idle(qtbot, window)


def test_take_snapshot_measures_system_drive_not_state_dir(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_snapshot"
    )
    qtbot.addWidget(window)

    captured = {}
    real_disk_usage = shutil.disk_usage  # capture before patching, since it's the same shutil module

    def fake_disk_usage(path):
        captured["path"] = path
        return real_disk_usage(os.environ.get("SystemDrive", "C:") + "\\")

    monkeypatch.setattr("portablefix.gui.main_window.shutil.disk_usage", fake_disk_usage)
    window._take_snapshot()

    assert str(captured["path"]) != str(base_dir)
    assert str(tmp_path) not in str(captured["path"])


def test_run_button_disabled_during_batch_and_reenabled_after(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_button_lock"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()
    assert window.run_button.isEnabled() is False
    assert window.progress_bar.isVisibleTo(window) is True
    assert window.progress_bar.maximum() == 1

    # The batch clears the selection, so Run goes back to neutral (disabled).
    qtbot.waitUntil(lambda: not window._batch_start_blocked(), timeout=10000)
    assert window.run_button.isEnabled() is False
    window._action_checkboxes["hello"].setChecked(True)
    assert window.run_button.isEnabled() is True
    assert window.progress_bar.isVisibleTo(window) is False
    assert window.progress_bar.value() == 1


def test_running_a_batch_generates_a_report(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)  # from F1: single "hello" SAFE action, no preview_command
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_report"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    # generate_report() writes the .html then the .json right after - on a
    # loaded CI runner that gap is enough to lose the race if only the .html
    # is awaited (seen once on main: the .json assert failed immediately
    # after the .html wait succeeded).
    reports_dir = base_dir / "Reports"
    qtbot.waitUntil(
        lambda: reports_dir.exists() and any(reports_dir.glob("*.html")) and any(reports_dir.glob("*.json")),
        timeout=10000,
    )


def test_opening_without_running_anything_generates_no_report(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_none"
    )
    qtbot.addWidget(window)

    window.run_selected_actions()  # nothing checked

    assert not (base_dir / "Reports").exists()


def test_destructive_action_accepted_runs_normally(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    _answer_review(monkeypatch)  # G12: ticked and confirmed on the review screen

    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_accept"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)

    window.run_selected_actions()

    from portablefix.audit_log import audit_log_path
    log_path = audit_log_path(base_dir, "run_accept")
    # The restore_point entry names risky_thing as its subject before the
    # action runs - wait for the action's own entry, not just the string.
    qtbot.waitUntil(lambda: "risky_thing" in _executed_action_ids(log_path), timeout=10000)
    assert "destructive-ran" in window.console.toPlainText()


def test_cancel_during_restore_point_creation_prevents_the_pending_action_from_running(qtbot, tmp_path, monkeypatch):
    # Checkpoint-Computer is a real, slow-ish PowerShell call running on a
    # background QThread - clicking Cancel while it's still in flight must
    # not let the DESTRUCTIVE action it was guarding run anyway once it
    # finishes.
    import time

    from portablefix import restore_point

    def slow_create_restore_point(description):
        time.sleep(0.4)
        return True, ""

    monkeypatch.setattr(restore_point, "create_restore_point", slow_create_restore_point)
    _answer_review(monkeypatch)  # G12: the batch is confirmed on the review screen first

    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_cancel_rp"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)

    window.run_selected_actions()
    qtbot.waitUntil(lambda: window._pending_restore_point_runner is not None, timeout=5000)
    assert window._pending_restore_point_runner.isRunning() is True
    window._on_cancel_clicked()

    qtbot.wait(700)
    assert window._runner is None
    assert "destructive-ran" not in window.console.toPlainText()


def test_batch_restore_point_says_what_it_is_doing_and_shows_a_busy_bar(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import restore_point

    release = threading.Event()
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: release.wait(10) and (True, ""))
    _answer_review(monkeypatch)
    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False),
        is_admin=True, run_id="run_rp_progress",
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)

    window.run_selected_actions()
    qtbot.waitUntil(lambda: window._pending_restore_point_runner is not None, timeout=5000)

    assert window._t("panel_restore_point_running") in window.console.toPlainText()
    assert window.statusBar().currentMessage() == window._t("panel_restore_point_running")
    assert (window.progress_bar.minimum(), window.progress_bar.maximum()) == (0, 0)

    release.set()
    qtbot.waitUntil(lambda: window.progress_bar.maximum() != 0, timeout=10000)
    _wait_batch_idle(qtbot, window)


def test_restore_point_failure_declined_skips_remaining_destructive_but_runs_safe(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (False, "restore point failed"))
    # "No" to the restore-point-failed question; the batch itself was
    # confirmed on the G12 review screen.
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: QMessageBox.No))
    _answer_review(monkeypatch)

    base_dir = _make_destructive_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_rpfail"
    )
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)
    window._action_checkboxes["safe_thing"].setChecked(True)

    window.run_selected_actions()

    from portablefix.audit_log import audit_log_path
    log_path = audit_log_path(base_dir, "run_rpfail")
    qtbot.waitUntil(lambda: log_path.exists() and "safe_thing" in log_path.read_text(encoding="utf-8"), timeout=10000)
    assert "risky_thing" not in _executed_action_ids(log_path)
    assert [e["decision"] for e in _system_events(log_path, "restore_point_decision")] == ["skip"]


def test_category_list_deduplicates_same_category_across_modules(qtbot, tmp_path):
    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    _write_module(tmp_path, "m02_other", "DIAGNOSTICS", "a2")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_cat1")
    qtbot.addWidget(window)
    # Overview, All actions, the tools and the Job page are always there.
    assert _nav_labels(window) == [
        "Dashboard", "All actions", "Diagnostics", "Program updates", "Uninstall programs", "Job and hand-over",
        "Reports"]


def test_category_list_shows_distinct_entries_for_different_categories(qtbot, tmp_path):
    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    _write_module(tmp_path, "m04_integrity", "REPAIR", "a2")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_cat2")
    qtbot.addWidget(window)
    assert _nav_labels(window) == [
        "Dashboard", "All actions", "Diagnostics", "System repair", "Program updates", "Uninstall programs",
        "Job and hand-over", "Reports"]


def test_category_click_shows_only_selected_category_group(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    _write_module(tmp_path, "m04_integrity", "REPAIR", "a2")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_filter")
    qtbot.addWidget(window)

    # row 0 is the always-present Dashboard by default.
    assert window.category_list.currentRow() == 0
    assert window._category_groups[ModuleCategory.DASHBOARD].isHidden() is False

    diag_row = window._categories_order.index(ModuleCategory.DIAGNOSTICS)
    repair_row = window._categories_order.index(ModuleCategory.REPAIR)

    window.category_list.setCurrentRow(diag_row)
    assert not window._category_groups[ModuleCategory.DIAGNOSTICS].isHidden()
    assert window._category_groups[ModuleCategory.REPAIR].isHidden()

    window.category_list.setCurrentRow(repair_row)
    assert window._category_groups[ModuleCategory.DIAGNOSTICS].isHidden()
    assert not window._category_groups[ModuleCategory.REPAIR].isHidden()


def test_winget_category_builds_dynamic_update_panel_without_crashing(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    from portablefix.models import ModuleCategory

    _write_module(tmp_path, "m20_test", "WINGET", "wtest_action")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_winget")
    qtbot.addWidget(window)

    # The live update panel lives on the Winget page, above its static
    # actions; the dashboard has one status line and a link to the page.
    card = window._category_groups[ModuleCategory.WINGET]
    dashboard = window._category_groups[ModuleCategory.DASHBOARD]
    assert card.isAncestorOf(window._winget_panel) and not dashboard.isAncestorOf(window._winget_panel)
    window.winget_open_button.click()
    assert window.category_list.currentItem().text() == "Program updates"
    assert card.isHidden() is False

    def scan_settled() -> bool:
        texts = [label.text() for label in card.findChildren(QLabel)]
        return any(
            "No winget updates" in t or "Updates found" in t or t.startswith("winget ") or "winget update check" in t
            for t in texts
        )

    # The background winget scan (real subprocess call) must finish and
    # settle on any outcome - updates, none, or winget unavailable/failed
    # (a machine without winget) - without the window ever crashing.
    qtbot.waitUntil(scan_settled, timeout=20000)
    assert window._winget_status_line.text() in [label.text() for label in card.findChildren(QLabel)]


def test_checkbox_state_survives_category_switch(qtbot, tmp_path):
    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    _write_module(tmp_path, "m04_integrity", "REPAIR", "a2")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_persist")
    qtbot.addWidget(window)

    window._action_checkboxes["a1"].setChecked(True)
    window._goto(ModuleCategory.DIAGNOSTICS)
    window._goto(ModuleCategory.DASHBOARD)
    assert window._action_checkboxes["a1"].isChecked()


def _write_mixed_module(base_dir, module_id, category, safe_id, moderate_id):
    module_dir = base_dir / "Modules" / module_id
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        f"module_id: {module_id}\n"
        f"category: {category}\n"
        "actions:\n"
        f"  - id: {safe_id}\n"
        "    label_sk: \"S\"\n"
        "    label_en: \"S\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 's'\"\n"
        f"  - id: {moderate_id}\n"
        "    label_sk: \"M\"\n"
        "    label_en: \"M\"\n"
        "    risk: MODERATE\n"
        "    command: \"Write-Output 'm'\"\n",
        encoding="utf-8",
    )


def test_global_select_buttons_cover_all_categories(qtbot, tmp_path):
    _write_mixed_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "d_safe", "d_mod")
    _write_mixed_module(tmp_path, "m04_integrity", "REPAIR", "r_safe", "r_mod")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_selall")
    qtbot.addWidget(window)

    window.global_select_all_button.trigger()
    assert all(cb.isChecked() for cb in window._action_checkboxes.values())

    window.global_select_none_button.trigger()
    assert not any(cb.isChecked() for cb in window._action_checkboxes.values())

    window.global_select_safe_button.trigger()
    assert window._action_checkboxes["d_safe"].isChecked()
    assert window._action_checkboxes["r_safe"].isChecked()
    assert not window._action_checkboxes["d_mod"].isChecked()
    assert not window._action_checkboxes["r_mod"].isChecked()


def test_category_select_buttons_affect_only_their_category(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    _write_mixed_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "d_safe", "d_mod")
    _write_mixed_module(tmp_path, "m04_integrity", "REPAIR", "r_safe", "r_mod")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_selcat")
    qtbot.addWidget(window)

    _page_select(window, ModuleCategory.DIAGNOSTICS, "all")
    assert window._action_checkboxes["d_safe"].isChecked()
    assert window._action_checkboxes["d_mod"].isChecked()
    assert not window._action_checkboxes["r_safe"].isChecked()
    assert not window._action_checkboxes["r_mod"].isChecked()

    _page_select(window, ModuleCategory.REPAIR, "safe")
    assert window._action_checkboxes["r_safe"].isChecked()
    assert not window._action_checkboxes["r_mod"].isChecked()

    _page_select(window, ModuleCategory.DIAGNOSTICS, "none")
    assert not window._action_checkboxes["d_safe"].isChecked()
    assert not window._action_checkboxes["d_mod"].isChecked()
    assert window._action_checkboxes["r_safe"].isChecked()


def _write_module_with_excluded_action(base_dir, module_id, category, safe_id, excluded_id):
    module_dir = base_dir / "Modules" / module_id
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        f"module_id: {module_id}\n"
        f"category: {category}\n"
        "actions:\n"
        f"  - id: {safe_id}\n"
        "    label_sk: \"S\"\n"
        "    label_en: \"S\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 's'\"\n"
        f"  - id: {excluded_id}\n"
        "    label_sk: \"R\"\n"
        "    label_en: \"R\"\n"
        "    risk: MODERATE\n"
        "    command: \"Write-Output 'r'\"\n"
        "    exclude_from_select_all: true\n",
        encoding="utf-8",
    )


def test_category_select_all_skips_actions_excluded_from_select_all(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    _write_module_with_excluded_action(
        tmp_path, "m10_drivers", "DRIVER_UPDATES", "drv_safe", "drv_restore_backup"
    )
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_selexcl"
    )
    qtbot.addWidget(window)

    _page_select(window, ModuleCategory.DRIVER_UPDATES, "all")
    assert window._action_checkboxes["drv_safe"].isChecked()
    assert not window._action_checkboxes["drv_restore_backup"].isChecked()

    # Manually checking it still works - the flag only opts it out of the
    # bulk "select all" sweep, not out of selection entirely.
    window._action_checkboxes["drv_restore_backup"].setChecked(True)
    assert window._action_checkboxes["drv_restore_backup"].isChecked()


def test_batch_completion_shows_summary_dialog(qtbot, tmp_path):
    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_summary")
    qtbot.addWidget(window)
    window._action_checkboxes["a1"].setChecked(True)

    window.run_selected_actions()

    reports_dir = tmp_path / "Reports"
    qtbot.waitUntil(lambda: reports_dir.exists(), timeout=10000)
    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=10000)
    assert window._batch_results == [("a1", 0)]
    assert not window._summary_dialog.isHidden()
    assert window._summary_dialog.windowTitle() == "Batch results"


def test_repair_category_safe_action_triggers_restore_point_and_undo_script(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    captured = {}

    def fake_create_restore_point(description):
        captured["called"] = True
        return True, ""

    monkeypatch.setattr(restore_point, "create_restore_point", fake_create_restore_point)
    # G24: a SAFE action gets one only when it declares that it changes the system.
    _write_module(tmp_path, "m04_integrity", "REPAIR", "safe_repair_action", changes_system=True)

    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_repair")
    qtbot.addWidget(window)
    window._action_checkboxes["safe_repair_action"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: captured.get("called") is True, timeout=10000)
    assert (tmp_path / "Backups" / "run_repair" / "undo.ps1").exists()
    _wait_batch_idle(qtbot, window)


def test_dry_run_repair_action_never_creates_restore_point_or_undo_script(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    def fail_if_called(description):
        raise AssertionError("create_restore_point must not be called in dry-run")

    monkeypatch.setattr(restore_point, "create_restore_point", fail_if_called)
    module_dir = tmp_path / "Modules" / "m04_integrity"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m04_integrity\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: safe_repair_action\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'repaired'\"\n"
        "    preview_command: \"Write-Output 'preview'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_repair_dry")
    qtbot.addWidget(window)
    window._action_checkboxes["safe_repair_action"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: "preview" in window.console.toPlainText(), timeout=10000)
    assert not (tmp_path / "Backups").exists()
    _wait_batch_idle(qtbot, window)


def test_restore_point_failure_declined_skips_remaining_repair_actions_too(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (False, "restore point failed"))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: QMessageBox.No))

    module_dir = tmp_path / "Modules" / "m04_integrity"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m04_integrity\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: repair_action\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    changes_system: true\n"
        "    command: \"Write-Output 'repair-ran'\"\n"
        "  - id: other_repair_action\n"
        "    label_sk: \"Y\"\n"
        "    label_en: \"Y\"\n"
        "    risk: SAFE\n"
        "    changes_system: true\n"
        "    command: \"Write-Output 'other-ran'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_rp_repair_fail")
    qtbot.addWidget(window)
    window._action_checkboxes["repair_action"].setChecked(True)
    window._action_checkboxes["other_repair_action"].setChecked(True)

    window.run_selected_actions()

    reports_dir = tmp_path / "Reports"
    qtbot.waitUntil(lambda: reports_dir.exists(), timeout=10000)
    assert "repair-ran" not in window.console.toPlainText()
    assert "other-ran" not in window.console.toPlainText()


def test_successful_actions_with_undo_command_accumulate_in_undo_script(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m05_windows_update\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: step_one\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'one'\"\n"
        "    undo_command: \"Write-Output 'undo-one'\"\n"
        "  - id: step_two\n"
        "    label_sk: \"Y\"\n"
        "    label_en: \"Y\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'two'\"\n"
        "    undo_command: \"Write-Output 'undo-two'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_undo_accum")
    qtbot.addWidget(window)
    window._action_checkboxes["step_one"].setChecked(True)
    window._action_checkboxes["step_two"].setChecked(True)

    window.run_selected_actions()

    reports_dir = tmp_path / "Reports"
    qtbot.waitUntil(lambda: reports_dir.exists(), timeout=10000)
    undo_content = (tmp_path / "Backups" / "run_undo_accum" / "undo.ps1").read_text(encoding="utf-8")
    assert "Write-Output 'undo-one'" in undo_content
    assert "Write-Output 'undo-two'" in undo_content
    assert undo_content.index("Write-Output 'undo-two'") < undo_content.index("Write-Output 'undo-one'")


def test_failed_action_with_undo_command_not_added_to_undo_script(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m05_windows_update\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: failing_step\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    changes_system: true\n"
        "    command: \"exit 1\"\n"
        "    undo_command: \"Write-Output 'should-not-appear'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_undo_fail")
    qtbot.addWidget(window)
    window._action_checkboxes["failing_step"].setChecked(True)

    window.run_selected_actions()

    reports_dir = tmp_path / "Reports"
    qtbot.waitUntil(lambda: reports_dir.exists(), timeout=10000)
    undo_content = (tmp_path / "Backups" / "run_undo_fail" / "undo.ps1").read_text(encoding="utf-8")
    assert "should-not-appear" not in undo_content
    # Review C3: the failure is listed, with its exit code, not dropped.
    assert "(failing_step) - failed, so its undo step was not added - exit 1" in undo_content


def test_dry_run_action_with_undo_command_never_creates_backups_dir(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    def fail_if_called(description):
        raise AssertionError("create_restore_point must not be called in dry-run")

    monkeypatch.setattr(restore_point, "create_restore_point", fail_if_called)

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m05_windows_update\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: step_one\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'one'\"\n"
        "    undo_command: \"Write-Output 'undo-one'\"\n"
        "    preview_command: \"Write-Output 'preview'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=True)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_undo_dry")
    qtbot.addWidget(window)
    window._action_checkboxes["step_one"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: "preview" in window.console.toPlainText(), timeout=10000)
    assert not (tmp_path / "Backups").exists()
    _wait_batch_idle(qtbot, window)


def test_undo_steps_accumulate_across_batches_in_same_run(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m05_windows_update\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: step_one\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'one'\"\n"
        "    undo_command: \"Write-Output 'undo-one'\"\n"
        "  - id: step_two\n"
        "    label_sk: \"Y\"\n"
        "    label_en: \"Y\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'two'\"\n"
        "    undo_command: \"Write-Output 'undo-two'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_undo_accum_batches")
    qtbot.addWidget(window)

    window._action_checkboxes["step_one"].setChecked(True)
    window.run_selected_actions()
    # The report is written off the GUI thread; the batch is over once it's done.
    qtbot.waitUntil(lambda: not window._batch_start_blocked(), timeout=10000)
    assert window._undo_steps == ["Write-Output 'undo-one'"]

    window._action_checkboxes["step_one"].setChecked(False)
    window._action_checkboxes["step_two"].setChecked(True)
    window.run_selected_actions()
    qtbot.waitUntil(
        lambda: window._undo_steps == ["Write-Output 'undo-one'", "Write-Output 'undo-two'"],
        timeout=10000,
    )

    undo_content = (tmp_path / "Backups" / "run_undo_accum_batches" / "undo.ps1").read_text(encoding="utf-8")
    assert "Write-Output 'undo-one'" in undo_content
    assert "Write-Output 'undo-two'" in undo_content
    assert undo_content.index("Write-Output 'undo-two'") < undo_content.index("Write-Output 'undo-one'")


def test_undo_order_uses_real_m05_undo_commands_in_reversed_order(qtbot, tmp_path, monkeypatch):
    from pathlib import Path

    import yaml as yaml_module

    from portablefix import restore_point
    from portablefix.module_engine import load_module

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    # MODERATE-risk actions are confirmed on the batch review screen (G12);
    # auto-confirm so the test doesn't hang on a real modal.
    _answer_review(monkeypatch)

    real_catalog_path = Path(__file__).resolve().parent.parent / "Modules" / "m05_windows_update" / "actions.yaml"
    real_module = load_module(real_catalog_path)
    real_actions = {a.id: a for a in real_module.actions}
    stop_undo = real_actions["wu_stop_services"].undo_command
    reset_undo = real_actions["wu_reset_cache"].undo_command
    assert stop_undo and reset_undo  # sanity: both must exist in the real catalog

    # command: fields are stubbed so this test never executes the real
    # Stop-Service/Rename-Item commands against this machine; undo_command
    # values are taken verbatim (loaded, not hand-typed) from the real
    # catalog to prove the actual shipped undo strings end up correctly
    # (reverse-) ordered.
    fixture = {
        "module_id": "m05_windows_update",
        "category": "REPAIR",
        "actions": [
            {
                "id": "wu_stop_services",
                "label_sk": "X",
                "label_en": "X",
                "risk": "MODERATE",
                "command": "Write-Output 'stubbed-stop'",
                "undo_command": stop_undo,
            },
            {
                "id": "wu_reset_cache",
                "label_sk": "Y",
                "label_en": "Y",
                "risk": "MODERATE",
                "command": "Write-Output 'stubbed-reset'",
                "undo_command": reset_undo,
            },
        ],
    }
    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(yaml_module.safe_dump(fixture), encoding="utf-8")

    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_real_m05_order")
    qtbot.addWidget(window)
    window._action_checkboxes["wu_stop_services"].setChecked(True)
    window._action_checkboxes["wu_reset_cache"].setChecked(True)

    window.run_selected_actions()

    reports_dir = tmp_path / "Reports"
    qtbot.waitUntil(lambda: reports_dir.exists(), timeout=10000)
    undo_content = (tmp_path / "Backups" / "run_real_m05_order" / "undo.ps1").read_text(encoding="utf-8")
    assert undo_content.index(reset_undo) < undo_content.index(stop_undo)


_TWO_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: temp_cleanup
    label_sk: "X"
    label_en: "Temp cleanup"
    risk: SAFE
    command: "Write-Output 'a'"
  - id: firewall_check
    label_sk: "X"
    label_en: "Firewall status"
    risk: MODERATE
    command: "Write-Output 'b'"
"""


def test_search_box_filters_action_rows_by_label(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_search")
    qtbot.addWidget(window)

    window.search_box.setText("firewall")

    assert window._action_rows["firewall_check"].isHidden() is False
    assert window._action_rows["temp_cleanup"].isHidden() is True


def test_search_box_matches_action_id_and_command_not_just_label(qtbot, tmp_path):
    # "sfc"/"dism" live in the action id and command (e.g. id "sfc_scannow",
    # command "sfc /scannow"), not in the human-friendly label ("System File
    # Checker (repair)") - label-only search missed these entirely.
    yaml_text = """
module_id: m01_diagnostics
actions:
  - id: sfc_scannow
    label_sk: "X"
    label_en: "System File Checker (repair)"
    risk: MODERATE
    command: "sfc /scannow"
  - id: firewall_check
    label_sk: "X"
    label_en: "Firewall status"
    risk: MODERATE
    command: "Write-Output 'b'"
"""
    base_dir = _make_base_dir(tmp_path, yaml_text)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_search_cmd")
    qtbot.addWidget(window)

    window.search_box.setText("sfc")

    assert window._action_rows["sfc_scannow"].isHidden() is False
    assert window._action_rows["firewall_check"].isHidden() is True


def test_search_box_shows_all_rows_when_cleared(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_search2")
    qtbot.addWidget(window)
    window._goto(ModuleCategory.ALL)

    window.search_box.setText("firewall")
    assert window._action_rows["temp_cleanup"].isHidden() is True
    window.search_box.setText("")

    assert window._action_rows["firewall_check"].isHidden() is False
    assert window._action_rows["temp_cleanup"].isHidden() is False


def _set_risk(window, risk):
    window.risk_filter.setCurrentIndex(window.risk_filter.findData(risk))


def test_risk_filter_narrows_the_page_and_works_with_the_search(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    _write_mixed_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "diag_safe", "diag_moderate")
    _write_mixed_module(tmp_path, "m02_cleanup", "CLEANUP", "clean_safe", "clean_moderate")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id="run_risk_filter")
    qtbot.addWidget(window)
    # A filter, not sidebar pages; only the risks the catalog has.
    assert window.category_list.count() == len(window._categories_order)
    assert [window.risk_filter.itemText(i) for i in range(window.risk_filter.count())] == [
        "Any risk", "● Safe", "▲ Changes settings"]

    def shown():
        return {aid for aid, row in window._action_rows.items() if not row.isHidden()}

    # D3: on "All actions" it filters the whole catalog.
    window._goto(ModuleCategory.ALL)
    _set_risk(window, "MODERATE")
    groups = window._category_groups
    assert shown() == {"diag_moderate", "clean_moderate"}
    assert not groups[ModuleCategory.DIAGNOSTICS].isHidden() and not groups[ModuleCategory.CLEANUP].isHidden()
    assert groups[ModuleCategory.DASHBOARD].isHidden() and groups[ModuleCategory.WINGET].isHidden()

    # "Select all shown" ticks only what the filter shows.
    window.page_select_all_action.trigger()
    assert _checked_ids(window) == {"diag_moderate", "clean_moderate"}

    window.search_box.setText("diag_")
    assert shown() == {"diag_moderate"}
    assert groups[ModuleCategory.CLEANUP].isHidden()

    window.search_box.setText("")
    # Going to a page leaves the filter; there it narrows that page only.
    window._goto(ModuleCategory.CLEANUP)
    assert not window.risk_filter.currentData()
    assert shown() == {"clean_safe", "clean_moderate"}
    assert groups[ModuleCategory.DIAGNOSTICS].isHidden() and not groups[ModuleCategory.CLEANUP].isHidden()
    _set_risk(window, "SAFE")
    assert shown() == {"clean_safe"}


def test_language_toggle_keeps_the_risk_filter_and_open_groups(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_filter_lang")
    window._module_groups["m06_network"].toggle.click()
    _set_risk(window, "MODERATE")
    _toggle_language(qtbot, window)
    assert window.risk_filter.currentData() == "MODERATE"
    assert window._action_rows["net_safe"].isHidden() and not window._action_rows["net_moderate"].isHidden()
    window.risk_filter.setCurrentIndex(0)
    assert not window._module_groups["m06_network"].body.isHidden()
    assert window._module_groups["m14_printing"].body.isHidden()


def _grouped_window(qtbot, tmp_path, run_id):
    from portablefix.models import ModuleCategory

    _write_mixed_module(tmp_path, "m06_network", "REPAIR", "net_safe", "net_moderate")
    _write_mixed_module(tmp_path, "m14_printing", "REPAIR", "print_safe", "print_moderate")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id=run_id)
    qtbot.addWidget(window)
    window.category_list.setCurrentRow(window._categories_order.index(ModuleCategory.REPAIR))
    return window


def test_module_groups_fold_count_and_select_their_own_actions(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_groups")
    network, printing = window._module_groups["m06_network"], window._module_groups["m14_printing"]
    assert network.toggle.text() == "▸ Network" and network.body.isHidden()

    network.toggle.click()
    assert network.toggle.text() == "▾ Network" and not network.body.isHidden()
    assert network.body.isAncestorOf(window._action_rows["net_safe"]) and printing.body.isHidden()

    network.select_button.click()
    assert _checked_ids(window) == {"net_safe", "net_moderate"}
    assert network.count_label.text() == "2 / 2 selected" and printing.count_label.text() == "0 / 2 selected"
    assert network.toggle.accessibleName() == "Network, 1 Safe, 1 Changes settings, 2 / 2 selected, expanded"

    # Folding hides the rows, not the selection.
    network.toggle.click()
    assert network.body.isHidden() and _checked_ids(window) == {"net_safe", "net_moderate"}
    assert network.select_button.text() == "Clear group"
    network.select_button.click()
    assert _checked_ids(window) == set()


def test_search_opens_the_groups_with_a_hit_and_folds_them_again(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_groups_search")
    network, printing = window._module_groups["m06_network"], window._module_groups["m14_printing"]
    window.search_box.setText("print_safe")
    assert network.isHidden() and not printing.isHidden() and not printing.body.isHidden()
    window.search_box.setText("")
    assert not network.isHidden() and printing.body.isHidden()


def test_a_recommended_fix_opens_its_group(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_groups_fix")
    window._apply_recommended_selection(["print_safe"], None)
    assert not window._module_groups["m14_printing"].body.isHidden()
    assert window._module_groups["m06_network"].body.isHidden()


def test_real_catalog_has_a_titled_group_per_repair_module(qtbot, tmp_path):
    from portablefix import i18n
    from portablefix.models import ModuleCategory

    window = MainWindow(assets_dir=Path(__file__).parents[1], state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id="run_groups_real")
    qtbot.addWidget(window)
    repair = [m for m in window.modules if m.category == ModuleCategory.REPAIR]
    assert len(repair) >= 13
    for module in repair:
        group = window._module_groups[module.module_id]
        assert group.action_ids == [a.id for a in module.actions]
        assert group.title == i18n.translate(f"module_title_{module.module_id}", "en")
    for module in window.modules:
        for language in ("sk", "en"):
            assert f"module_title_{module.module_id}" in i18n._STRINGS[language]


def test_f6_cycles_the_window_regions(qtbot, tmp_path):
    window = _grouped_window(qtbot, tmp_path, "run_f6")
    window.show()
    window.activateWindow()
    qtbot.waitActive(window, timeout=5000)
    window._set_console_collapsed(False)
    window.category_list.setFocus()
    # Shortcuts need the window active in QApplication too, which is asynchronous.
    qtbot.waitUntil(lambda: window.category_list.hasFocus(), timeout=5000)
    navigation = window.search_box.parentWidget()
    regions = [window._action_scroll, window.run_bar, window._sysinfo_panel, window._console_panel, navigation]
    for region in regions:
        qtbot.keyClick(window.focusWidget(), Qt.Key.Key_F6)
        focused = window.focusWidget()
        assert region is focused or region.isAncestorOf(focused), region
    # The navigation is entered at its find box.
    assert window.focusWidget() is window.search_box
    qtbot.keyClick(window.focusWidget(), Qt.Key.Key_F6, Qt.KeyboardModifier.ShiftModifier)
    assert window._console_panel.isAncestorOf(window.focusWidget())

    # A closed region is skipped: no output panel, no "This PC".
    window._set_console_collapsed(True)
    window.sysinfo_toggle_button.setChecked(False)
    window.run_bar.setFocus()
    window.global_select_button.setFocus()
    window._focus_next_region(1)
    assert navigation.isAncestorOf(window.focusWidget())


def test_tab_goes_from_action_to_action_and_arrows_reach_the_row_buttons(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, ACTIONS_YAML + "    preview_command: \"Write-Output 'p'\"\n")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_tabs")
    qtbot.addWidget(window)
    checkbox, preview, details = (
        window._action_checkboxes["hello"], window._preview_buttons["hello"], window._action_detail_toggles["hello"])
    assert checkbox.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert not (preview.focusPolicy() | details.focusPolicy()) & Qt.FocusPolicy.TabFocus

    window.category_list.setCurrentRow(next(i for i, c in enumerate(window._categories_order) if "hello" in window._category_action_ids.get(c, ())))
    window.show()
    window.activateWindow()
    qtbot.waitActive(window, timeout=5000)
    checkbox.setFocus()
    for key, target in (
        (Qt.Key.Key_Right, preview), (Qt.Key.Key_Right, details), (Qt.Key.Key_Right, details),
        (Qt.Key.Key_Left, preview), (Qt.Key.Key_Left, checkbox),
    ):
        qtbot.keyClick(window.focusWidget(), key)
        assert window.focusWidget() is target


def _two_category_window(qtbot, tmp_path, run_id):
    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "diag_action")
    _write_module(tmp_path, "m02_cleanup", "CLEANUP", "clean_action")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id=run_id)
    qtbot.addWidget(window)
    return window


def test_search_shows_only_the_categories_with_a_hit(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    window = _two_category_window(qtbot, tmp_path, "run_search_cards")
    window._goto(ModuleCategory.DIAGNOSTICS)  # the other category is open

    window.search_box.setText("clean_action")

    # The results have one named place: "All actions".
    assert window._current_category() == ModuleCategory.ALL
    assert "clean_action" in window.page_info.text()
    groups = window._category_groups
    assert groups[ModuleCategory.CLEANUP].isHidden() is False
    assert groups[ModuleCategory.DIAGNOSTICS].isHidden() is True
    assert groups[ModuleCategory.DASHBOARD].isHidden() is True
    assert window._search_empty_label.isHidden() is True

    window.search_box.setText("")

    # Back on the page the search was started from.
    assert window._current_category() == ModuleCategory.DIAGNOSTICS
    assert groups[ModuleCategory.DIAGNOSTICS].isHidden() is False
    assert groups[ModuleCategory.CLEANUP].isHidden() is True


def test_going_to_a_page_ends_the_search(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    window = _two_category_window(qtbot, tmp_path, "run_search_switch")

    window.search_box.setText("clean_action")
    window._goto(ModuleCategory.DIAGNOSTICS)

    # S7: a click in the navigation is never left with nothing to show.
    assert window.search_box.text() == ""
    assert window._category_groups[ModuleCategory.DIAGNOSTICS].isHidden() is False
    assert window._action_rows["diag_action"].isHidden() is False
    assert window._category_groups[ModuleCategory.CLEANUP].isHidden() is True

    # A click on the entry that is already current ends it too.
    window.search_box.setText("clean_action")
    window.category_list.itemClicked.emit(window.category_list.currentItem())
    assert window.search_box.text() == "" and window._action_rows["diag_action"].isHidden() is False


def test_search_with_no_hit_shows_an_empty_state(qtbot, tmp_path):
    window = _two_category_window(qtbot, tmp_path, "run_search_empty")

    window.search_box.setText("zzz")

    assert window._search_empty_label.isHidden() is False
    assert "zzz" in window._search_empty_label.text()
    assert all(card.isHidden() for card in window._category_groups.values())


def test_search_box_shows_no_matches_message(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, MIXED_RISK_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_search_none")
    qtbot.addWidget(window)

    window.search_box.setText("zzz_no_such_action")

    assert "No matches" in window.statusBar().currentMessage()


def test_apply_preset_selects_only_ids_present_in_catalog(qtbot, tmp_path):
    from portablefix.gui.main_window import PRESETS

    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_preset")
    qtbot.addWidget(window)
    PRESETS["_test_preset"] = ["temp_cleanup", "does_not_exist_in_this_catalog"]

    try:
        window._action_checkboxes["firewall_check"].setChecked(True)
        window._apply_preset("_test_preset")

        assert window._action_checkboxes["temp_cleanup"].isChecked() is True
        assert window._action_checkboxes["firewall_check"].isChecked() is False
    finally:
        del PRESETS["_test_preset"]


def test_preset_button_stays_checked_and_is_mutually_exclusive(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_preset_checked")
    qtbot.addWidget(window)

    window._preset_buttons["quick_clean"].click()

    assert window._preset_buttons["quick_clean"].isChecked() is True

    window._preset_buttons["full_diagnostic"].click()

    assert window._preset_buttons["quick_clean"].isChecked() is False
    assert window._preset_buttons["full_diagnostic"].isChecked() is True


def test_applying_a_preset_switches_the_sidebar_to_the_category_it_selected(qtbot, tmp_path):
    # Applying a preset checked the right boxes correctly but left whichever
    # category the sidebar already happened to be on visible - if that
    # wasn't the category the preset actually touched, the user saw no
    # visible change and had no way to tell anything had been selected.
    from portablefix.gui.main_window import PRESETS
    from portablefix.models import ModuleCategory

    diag_dir = tmp_path / "Modules" / "m01_diagnostics"
    diag_dir.mkdir(parents=True)
    (diag_dir / "actions.yaml").write_text(
        "module_id: m01_diagnostics\ncategory: DIAGNOSTICS\nactions:\n"
        "  - id: diag_one\n    label_sk: X\n    label_en: Diag one\n    risk: SAFE\n    command: \"Write-Output 'a'\"\n",
        encoding="utf-8",
    )
    clean_dir = tmp_path / "Modules" / "m02_cleanup"
    clean_dir.mkdir(parents=True)
    (clean_dir / "actions.yaml").write_text(
        "module_id: m02_cleanup\ncategory: CLEANUP\nactions:\n"
        "  - id: clean_one\n    label_sk: X\n    label_en: Clean one\n    risk: SAFE\n    command: \"Write-Output 'b'\"\n",
        encoding="utf-8",
    )
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id="run_preset_switch")
    qtbot.addWidget(window)
    PRESETS["_test_preset_switch"] = ["clean_one"]

    try:
        diag_index = window._categories_order.index(ModuleCategory.DIAGNOSTICS)
        cleanup_index = window._categories_order.index(ModuleCategory.CLEANUP)
        window.category_list.setCurrentRow(diag_index)

        window._apply_preset("_test_preset_switch")

        assert window.category_list.currentRow() == cleanup_index
        assert window._category_groups[ModuleCategory.CLEANUP].isHidden() is False
        assert window._category_groups[ModuleCategory.DIAGNOSTICS].isHidden() is True
    finally:
        del PRESETS["_test_preset_switch"]


def test_clearing_selection_unchecks_the_lit_preset_button(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_preset_clear")
    qtbot.addWidget(window)

    window._preset_buttons["quick_clean"].click()
    assert window._preset_buttons["quick_clean"].isChecked() is True
    # quick_clean has no matching ids in this minimal fixture, so nothing
    # actually got checked - check one by hand so the clear-selection
    # button (now disabled with nothing selected) is actually clickable.
    window._action_checkboxes["temp_cleanup"].setChecked(True)

    window.global_select_none_button.trigger()

    assert window._preset_buttons["quick_clean"].isChecked() is False
    assert all(not cb.isChecked() for cb in window._action_checkboxes.values())


def test_run_bar_shows_selection_count_and_highest_risk(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_statusbar")
    qtbot.addWidget(window)
    summary = window.selection_summary_button

    # S2: permanent, next to Run - not a status message the next one replaces.
    assert summary.text() == "Nothing selected." and not summary.isEnabled()

    window._action_checkboxes["temp_cleanup"].setChecked(True)
    assert summary.text() == "Selected: 1 · highest risk ● Safe"
    assert summary.accessibleName() == summary.text() and summary.isEnabled()

    window._action_checkboxes["firewall_check"].setChecked(True)
    assert summary.text().startswith("Selected: 2 · highest risk ▲ Changes settings")

    # A click lists exactly what will run; a click in the navigation leaves the list.
    summary.click()
    assert window.page_title.text() == "Selected actions: 2"
    assert {aid for aid, row in window._action_rows.items() if not row.isHidden()} == {"temp_cleanup", "firewall_check"}
    window._action_checkboxes["firewall_check"].setChecked(False)
    window.category_list.itemClicked.emit(window.category_list.currentItem())
    assert window.page_title.text() == "All actions"


def test_global_clear_selection_button_only_enabled_when_something_is_selected(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_clear_btn_state")
    qtbot.addWidget(window)

    assert window.global_select_none_button.isEnabled() is False

    window._action_checkboxes["temp_cleanup"].setChecked(True)
    assert window.global_select_none_button.isEnabled() is True

    window.global_select_none_button.trigger()
    assert window.global_select_none_button.isEnabled() is False


def test_console_fullscreen_toggle_collapses_and_restores_the_body_pane(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_console_fs")
    qtbot.addWidget(window)
    window.show()
    window.resize(1000, 700)
    original_sizes = window._main_splitter.sizes()
    assert original_sizes[0] > 0

    window.console_fullscreen_button.click()
    assert window._main_splitter.sizes()[0] == 0
    assert window._main_splitter.sizes()[1] > 0

    window.console_fullscreen_button.click()
    assert window._main_splitter.sizes()[0] > 0


def test_console_popout_reparents_console_and_reattaches_on_close(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_console_popout")
    qtbot.addWidget(window)

    assert window._console_container_layout.indexOf(window.console) != -1

    window.console_popout_button.click()

    assert window._console_window is not None
    assert window._console_container_layout.indexOf(window.console) == -1
    assert window.console.parent() is window._console_window

    window._console_window.close()

    assert window._console_window is None
    assert window._console_container_layout.indexOf(window.console) != -1


def test_update_banner_hidden_by_default(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_update1")
    qtbot.addWidget(window)
    window.show()  # isVisible() reflects the ancestor chain, so the top-level must be shown (see test_restart_as_admin_button_visibility for the same pattern)
    assert window.update_banner.isVisible() is False


def test_a_newer_version_is_a_dot_on_the_gear_and_a_line_on_the_overview(qtbot, tmp_path):
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update2")
    qtbot.addWidget(window)
    window.show()
    assert not window.update_line.isVisible()

    info = UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes="")
    window._on_update_check_finished(info)

    # C9: no banner on a client's PC for an update that only exists.
    assert window.update_banner.isVisible() is False
    assert "9.9.9" in window.update_banner_label.text()
    assert window.update_line.isVisible() and "9.9.9" in window.update_line_label.text()
    window.settings_button.click()
    assert "update_details" in window._settings_dialog.buttons_by_action
    assert any("9.9.9" in label.text() for label in window._settings_dialog.findChildren(QLabel))
    window._settings_dialog.reject()
    assert "9.9.9" in window.settings_button.accessibleName()

    # Downloading (or failed, or waiting for the restart) is a notice row.
    window._begin_update_step("download")
    assert window.update_banner.isVisible() is True
    window._end_update_step()


def test_update_banner_check_finished_with_none_stays_hidden(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update3")
    qtbot.addWidget(window)
    window.show()  # isVisible() reflects the ancestor chain, so the top-level must be shown (see test_restart_as_admin_button_visibility for the same pattern)

    window._on_update_check_finished(None)

    assert window.update_banner.isVisible() is False


@pytest.mark.parametrize("language", ["en", "sk"])
def test_manual_update_check_failure_says_so_and_links_the_releases(qtbot, tmp_path, language):
    from portablefix import updater
    from portablefix.updater import UpdateCheckFailed

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language=language), is_admin=True, run_id="run_update3f")
    qtbot.addWidget(window)
    window.show()

    window._manual_update_check = True
    window._on_update_check_finished(UpdateCheckFailed("URLError"))
    message = window.statusBar().currentMessage()
    assert updater.RELEASES_PAGE_URL in message
    assert message != window._t("update_check_none")
    assert window.update_banner.isVisible() is False
    assert window._manual_update_check is False

    # The automatic check at start stays silent about a failure too.
    window.statusBar().clearMessage()
    window._on_update_check_finished(UpdateCheckFailed("URLError"))
    assert window.statusBar().currentMessage() == ""
    assert window.update_banner.isVisible() is False


def test_update_banner_dismiss_hides_it(qtbot, tmp_path):
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update4")
    qtbot.addWidget(window)
    window.show()  # isVisible() reflects the ancestor chain, so the top-level must be shown (see test_restart_as_admin_button_visibility for the same pattern)

    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))
    window.update_dismiss_button.click()

    assert window.update_banner.isVisible() is False


def test_update_check_skipped_when_not_frozen(qtbot, tmp_path):
    # pytest never runs as a frozen PyInstaller build, so sys.frozen is
    # always falsy here - this proves _start_update_check's own guard,
    # not a monkeypatched substitute for it.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_update5")
    qtbot.addWidget(window)
    assert window._update_check_runner is None


def test_update_dialog_leaves_the_release_pages_checksum_block_out(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import confirm_dialog
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update_notes")
    qtbot.addWidget(window)
    shown = []
    monkeypatch.setattr(confirm_dialog, "ask", lambda parent, title, text, *a, **k: shown.append(text) or False)
    notes = "Fixed a thing.\n\n### SHA-256\n\n```\nabc123  PortableFix-Setup.exe\n```\n"
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=notes))

    window._on_update_button_clicked()

    assert shown[0].endswith("Fixed a thing.")


def test_update_button_click_declined_confirm_does_not_start_download(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update6")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    assert window._update_download_runner is None


def test_update_button_click_confirmed_downloads_stages_and_hands_off(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import LaunchResult, UpdateInfo

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    calls = _patch_update_flow(monkeypatch, tmp_path, [LaunchResult(ok=True, route="direct")])

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update7")
    qtbot.addWidget(window)
    quit_calls = []
    monkeypatch.setattr(window, "_quit_app", lambda: quit_calls.append(True))
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(lambda: quit_calls == [True], timeout=5000)
    assert calls["download"] == 1 and calls["stage"] == 1 and calls["launch"] == 1
    assert calls["staged_version"] == "9.9.9"
    assert window._closing_for_update is True


def test_update_download_progress_signal_updates_progress_bar(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo
    from portablefix.gui import main_window as mw_module
    import threading

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    resume = threading.Event()
    fake_exe = tmp_path / "PortableFix.new.exe"
    fake_exe.write_bytes(b"x")

    def fake_download_update(info, dest, on_progress=None, should_stop=None):
        on_progress(50, 100)
        resume.wait(timeout=5)
        return fake_exe

    monkeypatch.setattr(mw_module.updater, "download_update", fake_download_update)
    # Ends the flow right after the download, so the bar is hidden again.
    monkeypatch.setattr(mw_module.updater, "is_writable", lambda p: False)

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update_progress")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_quit_app", lambda: None)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(lambda: window.progress_bar.maximum() == 100, timeout=5000)
    assert window.progress_bar.isVisibleTo(window) is True
    assert window.progress_bar.value() == 50

    resume.set()
    qtbot.waitUntil(lambda: window.progress_bar.isVisibleTo(window) is False, timeout=5000)


def test_update_download_failure_shows_error_and_reenables_button(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo
    from portablefix.gui import main_window as mw_module

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))

    def raise_it(info, dest, on_progress=None, should_stop=None):
        raise Exception("boom")

    monkeypatch.setattr(mw_module.updater, "download_update", raise_it)

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update8")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(lambda: window.update_button.isEnabled() is True, timeout=5000)
    assert window.update_banner_label.text() == "Downloading the update failed. Check the internet connection and try again later."
    assert window.update_banner_label.toolTip() == "boom"
    assert window.progress_bar.isVisibleTo(window) is False


def test_update_not_writable_shows_error_without_applying(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo
    from portablefix.gui import main_window as mw_module

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    fake_exe = tmp_path / "PortableFix.new.exe"
    fake_exe.write_bytes(b"x")
    monkeypatch.setattr(mw_module.updater, "download_update", lambda info, dest, **k: fake_exe)
    monkeypatch.setattr(mw_module.updater, "is_writable", lambda p: False)
    applied = {}
    monkeypatch.setattr(mw_module.updater, "stage_update", lambda *a, **k: applied.setdefault("called", True))

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update9")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(lambda: window.update_banner_label.text() == "The app folder is not writable, the update cannot be applied.", timeout=5000)
    assert applied.get("called") is None


def test_update_needs_admin_shows_elevation_hint_without_applying(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo
    from portablefix.gui import main_window as mw_module

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    fake_exe = tmp_path / "PortableFix.new.exe"
    fake_exe.write_bytes(b"x")
    monkeypatch.setattr(mw_module.updater, "download_update", lambda info, dest, **k: fake_exe)
    monkeypatch.setattr(mw_module.updater, "is_writable", lambda p: False)
    monkeypatch.setattr(mw_module.updater, "needs_elevation_for_update", lambda p: True)
    applied = {}
    monkeypatch.setattr(mw_module.updater, "stage_update", lambda *a, **k: applied.setdefault("called", True))

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update_needs_admin")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(
        lambda: window.update_banner_label.text()
        == "The app is installed in a protected folder (e.g. Program Files). Use 'Restart as administrator', then try the update again.",
        timeout=5000,
    )
    assert applied.get("called") is None


def test_language_toggle_mid_download_keeps_buttons_disabled(qtbot, tmp_path):
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_toggle_mid_dl")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    # Simulate a download in progress (mirrors what _on_update_button_clicked
    # sets before starting the QThread) without actually starting one.
    window._update_in_progress = True
    window.update_button.setEnabled(False)
    window.update_dismiss_button.setEnabled(False)

    _toggle_language(qtbot, window)

    assert window.update_button.isEnabled() is False
    assert window.update_dismiss_button.isEnabled() is False


def test_language_toggle_mid_batch_does_nothing(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_toggle_mid_batch")
    qtbot.addWidget(window)

    # Simulate a batch in progress (mirrors what run_selected_actions sets)
    # without actually starting one. The ⚙ menu entry reaches the toggle
    # even though the language button is locked (G17): no rebuild.
    window._batch_active = True
    window._queue = ["hello"]
    window._queue_total = 2
    window.run_button.setEnabled(False)
    window.cancel_button.setEnabled(True)
    run_button = window.run_button

    _toggle_language(qtbot, window)

    assert window.settings.language == "en"
    assert window.run_button is run_button
    assert window.run_button.isEnabled() is False
    assert window.cancel_button.isEnabled() is True
    # The batch above is only simulated - end it so teardown's close
    # doesn't ask "a batch is running, close anyway?".
    window._batch_active = False
    window._queue = []


def test_update_button_click_does_nothing_during_active_batch(qtbot, tmp_path):
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update_batch_guard")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))
    window._batch_active = True

    window.update_button.click()

    assert window._update_download_runner is None
    # The batch above is only simulated - end it so teardown's close
    # doesn't ask "a batch is running, close anyway?".
    window._batch_active = False
    window._queue = []


def test_quit_app_routes_through_close_event_and_cancels_a_live_batch_runner(qtbot, tmp_path):
    # _quit_app() used to call QApplication.quit() directly, which bypasses
    # closeEvent entirely - confirming an update restart mid-batch would
    # then leave a live ActionRunner uncancelled and unwaited-on.
    from portablefix.executor import ActionRunner, build_execution_plan

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_quit_app_cleanup")
    qtbot.addWidget(window)

    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan, parent=window)
    window._runner = runner
    runner.start()
    qtbot.waitUntil(lambda: runner._process is not None, timeout=5000)

    window._quit_app()

    assert runner._cancel_requested is True
    qtbot.waitUntil(lambda: runner.isFinished(), timeout=5000)


def test_run_selected_actions_does_nothing_while_update_is_in_progress(qtbot, tmp_path):
    # Symmetric to the update-button guard above: starting a batch while an
    # update download is in flight let _quit_app() (confirmed restart) fire
    # mid-batch with no chance for closeEvent's cleanup to run.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_batch_update_guard")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)
    window._update_in_progress = True

    window.run_selected_actions()

    assert window._batch_active is False
    assert window._runner is None


def test_update_restart_declined_reverts_banner_and_keeps_the_stage(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import UpdateInfo

    answers = [QMessageBox.Yes, QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: answers.pop(0)))
    calls = _patch_update_flow(monkeypatch, tmp_path, [])

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_update10")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_quit_app", lambda: calls.__setitem__("quit", True))
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))

    window.update_button.click()

    qtbot.waitUntil(lambda: window.update_banner_label.text() == "Version 9.9.9 is available", timeout=5000)
    assert answers == []
    assert calls["launch"] == 0 and "quit" not in calls
    assert window._staged_update is not None
    assert window.update_button.isEnabled() and window.progress_bar.isVisibleTo(window) is False


MIXED_RISK_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: safe_one
    label_sk: "Bezpecna"
    label_en: "Safe one"
    risk: SAFE
    command: "Write-Output 'safe'"
    description_sk: "Test"
    description_en: "Test"
  - id: moderate_one
    label_sk: "Riskantna"
    label_en: "Moderate one"
    risk: MODERATE
    command: "Write-Output 'moderate'"
    description_sk: "Test"
    description_en: "Test"
  - id: destructive_one
    label_sk: "Nevratna"
    label_en: "Destructive one"
    risk: DESTRUCTIVE
    command: "Write-Output 'destructive'"
    description_sk: "Test"
    description_en: "Test"
  - id: reboot_one
    label_sk: "Restart"
    label_en: "Reboot one"
    risk: REQUIRES_REBOOT
    command: "Write-Output 'reboot'"
    description_sk: "Test"
    description_en: "Test"
"""


def test_global_select_moderate_destructive_reboot_buttons_select_only_that_risk(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, MIXED_RISK_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_risk_select")
    qtbot.addWidget(window)

    window.global_select_moderate_button.trigger()
    assert [aid for aid, cb in window._action_checkboxes.items() if cb.isChecked()] == ["moderate_one"]

    window.global_select_destructive_button.trigger()
    assert [aid for aid, cb in window._action_checkboxes.items() if cb.isChecked()] == ["destructive_one"]

    window.global_select_reboot_button.trigger()
    assert [aid for aid, cb in window._action_checkboxes.items() if cb.isChecked()] == ["reboot_one"]


def test_sysinfo_panel_has_a_label_for_every_expected_field(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_sysinfo_labels")
    qtbot.addWidget(window)

    expected_keys = {
        "os", "uptime", "cpu_name", "cpu_load", "cpu_clock", "ram", "ram_speed",
        "battery", "disk_health", "gpu_name", "gpu_load", "gpu_temp", "gpu_clock",
        "gpu_vram", "ip", "ping", "vpn",
    }
    assert expected_keys <= set(window._sysinfo_labels.keys())
    assert window.speed_test_button is not None
    assert window.speed_test_result_label is not None


def test_static_info_ready_updates_os_cpu_ip_labels(qtbot, tmp_path):
    from portablefix import sysinfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_static_info")
    qtbot.addWidget(window)

    window._on_static_info_ready(sysinfo.StaticInfo(
        os_name="Windows 11 Pro", cpu_name="Test CPU", cpu_cores=8,
        local_ip="10.0.0.5", ram_speed_mhz=3200, disk_health_summary="Healthy",
    ))

    assert window._sysinfo_labels["os"].text() == "Windows 11 Pro"
    assert window._sysinfo_labels["cpu_name"].text() == "Test CPU (8 cores)"
    assert window._sysinfo_labels["ram_speed"].text() == "3200 MHz"
    assert window._sysinfo_labels["ip"].text() == "10.0.0.5"
    assert window._sysinfo_labels["disk_health"].text() == "Healthy"


def test_format_uptime_formats_days_hours_minutes():
    assert MainWindow._format_uptime(90) == "0h 1m"
    assert MainWindow._format_uptime(100_000) == "1d 3h 46m"


def test_sysinfo_tick_updates_uptime_and_battery_labels(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw_module

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_uptime_battery")
    qtbot.addWidget(window)

    monkeypatch.setattr(mw_module.sysinfo, "get_uptime_seconds", lambda: 100_000)
    monkeypatch.setattr(mw_module.sysinfo, "get_battery_percent", lambda: 77)
    window._on_sysinfo_tick()
    assert window._sysinfo_labels["uptime"].text() == "1d 3h 46m"
    assert window._sysinfo_labels["battery"].text() == "77%"

    monkeypatch.setattr(mw_module.sysinfo, "get_battery_percent", lambda: None)
    window._on_sysinfo_tick()
    assert window._sysinfo_labels["battery"].text() == "N/A"


def test_hw_sensors_ready_updates_cpu_and_gpu_labels(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_hw_sensors")
    qtbot.addWidget(window)

    window._on_hw_sensors_ready({
        "cpu_clock_mhz": 4200.0,
        "gpu_name": "Test GPU",
        "gpu_load_percent": 12.0,
        "gpu_temp_c": 55.0,
        "gpu_clock_mhz": 1800.0,
        "gpu_vram_used_gb": 2.0,
        "gpu_vram_total_gb": 8.0,
    })

    assert window._sysinfo_labels["cpu_clock"].text() == "4200 MHz"
    assert window._sysinfo_labels["gpu_name"].text() == "Test GPU"
    assert window._sysinfo_labels["gpu_load"].text() == "12%"
    assert window._sysinfo_labels["gpu_temp"].text() == "55°C"
    assert window._sysinfo_labels["gpu_clock"].text() == "1800 MHz"
    assert window._sysinfo_labels["gpu_vram"].text() == "2.0 / 8.0 GB"


def test_hw_sensors_ready_shows_na_when_sensor_unavailable(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_hw_sensors_na")
    qtbot.addWidget(window)

    window._on_hw_sensors_ready({
        "cpu_clock_mhz": None, "gpu_name": None, "gpu_load_percent": None,
        "gpu_temp_c": None, "gpu_clock_mhz": None, "gpu_vram_used_gb": None, "gpu_vram_total_gb": None,
    })

    assert window._sysinfo_labels["cpu_clock"].text() == "N/A"
    assert window._sysinfo_labels["gpu_name"].text() == "N/A"
    assert window._sysinfo_labels["gpu_vram"].text() == "N/A"


def test_ping_ready_updates_ping_label(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_ping")
    qtbot.addWidget(window)

    window._on_ping_ready(23.0)
    assert window._sysinfo_labels["ping"].text() == "23 ms"

    window._on_ping_ready(None)
    assert window._sysinfo_labels["ping"].text() == "N/A"


def test_vpn_status_ready_updates_vpn_label(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_vpn")
    qtbot.addWidget(window)

    window._on_vpn_status_ready("WireGuard Tunnel")
    assert window._sysinfo_labels["vpn"].text() == "Connected (WireGuard Tunnel)"

    window._on_vpn_status_ready("")
    assert window._sysinfo_labels["vpn"].text() == "Not connected"

    window._on_vpn_status_ready(None)
    assert window._sysinfo_labels["vpn"].text() == "N/A"


def test_sysinfo_labels_render_as_plain_text_not_rich_text(qtbot, tmp_path):
    # These labels show strings sourced from hardware/OS reports (GPU name,
    # VPN adapter name, disk health summary, ...) that an unprivileged local
    # process can name arbitrarily - they must never be interpreted as HTML.
    from PySide6.QtCore import Qt

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_plaintext_labels")
    qtbot.addWidget(window)

    for key, label in window._sysinfo_labels.items():
        assert label.textFormat() == Qt.TextFormat.PlainText, key


def test_close_event_cancels_and_waits_on_an_in_flight_batch_runner(qtbot, tmp_path):
    from portablefix.executor import ActionRunner, build_execution_plan

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_close_cancel")
    qtbot.addWidget(window)

    plan = build_execution_plan("Start-Sleep -Seconds 30", dry_run=False)
    runner = ActionRunner(plan, parent=window)
    window._runner = runner
    runner.start()
    qtbot.waitUntil(lambda: runner._process is not None, timeout=5000)

    # closeEvent must cancel the still-running action and actually wait for
    # its process to die - not just fire-and-forget, which would either hang
    # the whole app shutdown or destroy the runner mid-flight (a crash risk).
    window.close()

    assert runner._cancel_requested is True
    qtbot.waitUntil(lambda: runner.isFinished(), timeout=5000)


def test_close_event_waits_longer_for_uncancellable_network_runners(qtbot, tmp_path):
    class _FakeRunner:
        def __init__(self):
            self.wait_calls = []
            self.interrupted = False

        def wait(self, *args):
            self.wait_calls.append(args)
            return True

        def requestInterruption(self):
            self.interrupted = True

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_close_slow")
    qtbot.addWidget(window)

    # The speed test makes one blocking, uninterruptible network call -
    # closeEvent can't cancel it, so it must wait long enough to cover its
    # real worst-case duration instead of the 5s used for everything else.
    # The update runners stop once interrupted and are waited for without
    # any cap: a capped wait that ran out destroyed a live QThread.
    speed_test_runner = _FakeRunner()
    update_runners = [_FakeRunner(), _FakeRunner(), _FakeRunner()]
    window._speed_test_runner = speed_test_runner
    window._update_download_runner, window._update_stage_runner, window._update_launch_runner = update_runners

    window.close()

    assert speed_test_runner.wait_calls == [(45_000,)]
    for runner in update_runners:
        assert runner.interrupted is True
        assert runner.wait_calls == [()]


def test_presets_only_reference_action_ids_that_exist_in_the_real_catalogs():
    from portablefix.gui.main_window import PRESETS
    from portablefix.module_engine import load_all_modules

    real_modules_dir = Path(__file__).resolve().parent.parent / "Modules"
    modules, errors = load_all_modules(real_modules_dir)
    assert errors == []
    real_ids = {action.id for module in modules for action in module.actions}

    for preset_name, action_ids in PRESETS.items():
        missing = [a for a in action_ids if a not in real_ids]
        assert not missing, f"preset {preset_name!r} references missing action id(s): {missing}"


def test_full_diagnostic_preset_includes_the_safe_crash_triage():
    from portablefix.gui.main_window import PRESETS
    from portablefix.models import RiskLevel
    from portablefix.module_engine import load_module

    m01 = load_module(Path(__file__).resolve().parent.parent / "Modules" / "m01_diagnostics" / "actions.yaml")
    risk = {a.id: a.risk for a in m01.actions}
    for action_id in ("crash_bugcheck_triage", "whea_hardware_errors"):
        assert action_id in PRESETS["full_diagnostic"], action_id
        # One-click diagnostics must stay read-only.
        assert risk[action_id] == RiskLevel.SAFE, action_id


DETAILED_ACTION_YAML = """
module_id: m01_diagnostics
actions:
  - id: detailed_action
    label_sk: "X"
    label_en: "X"
    risk: SAFE
    command: "Write-Output 'run-me'"
    description_sk: "Popis SK"
    description_en: "Full description EN"
    undo_command: "Write-Output 'undo-me'"
"""


def test_action_detail_panel_starts_hidden(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, DETAILED_ACTION_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_detail1")
    qtbot.addWidget(window)

    assert window._action_detail_panels["detailed_action"].isHidden() is True


def test_clicking_detail_toggle_shows_description_command_and_undo_command(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel, QPlainTextEdit

    base_dir = _make_base_dir(tmp_path, DETAILED_ACTION_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_detail2")
    qtbot.addWidget(window)

    panel = window._action_detail_panels["detailed_action"]
    window._action_detail_toggles["detailed_action"].click()

    assert panel.isHidden() is False
    label_texts = [w.text() for w in panel.findChildren(QLabel)]
    command_texts = [w.toPlainText() for w in panel.findChildren(QPlainTextEdit)]
    assert "Full description EN" in label_texts
    assert "Write-Output 'run-me'" in command_texts
    assert "Write-Output 'undo-me'" in command_texts


def test_clicking_detail_toggle_again_hides_the_panel(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, DETAILED_ACTION_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_detail3")
    qtbot.addWidget(window)

    toggle = window._action_detail_toggles["detailed_action"]
    panel = window._action_detail_panels["detailed_action"]

    toggle.click()
    assert panel.isHidden() is False
    toggle.click()
    assert panel.isHidden() is True


def test_detail_panel_omits_undo_section_when_action_has_no_undo_command(qtbot, tmp_path):
    from PySide6.QtWidgets import QPlainTextEdit

    base_dir = _make_base_dir(tmp_path)  # ACTIONS_YAML's "hello" action has no undo_command
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_detail4")
    qtbot.addWidget(window)

    panel = window._action_detail_panels["hello"]
    window._action_detail_toggles["hello"].click()

    command_texts = [w.toPlainText() for w in panel.findChildren(QPlainTextEdit)]
    assert command_texts == ["Write-Output 'hello-from-gui-test'"]


def test_close_during_active_batch_prompts_and_can_be_cancelled(qtbot, tmp_path, monkeypatch):
    # Regression test for the closeEvent gap: closing the window mid-batch
    # used to proceed immediately with no prompt, even though a subprocess
    # could still be running.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_close_confirm")
    qtbot.addWidget(window)
    window.show()
    window._batch_active = True
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))

    window.close()

    assert window.isVisible() is True
    assert window._closed is False


def test_close_during_active_batch_confirmed_closes_normally(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_close_confirm_yes")
    qtbot.addWidget(window)
    window.show()
    window._batch_active = True
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))

    window.close()

    assert window._closed is True


def test_batch_summary_shows_space_freed_delta(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel

    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_space_delta")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    snapshots = iter([{"free_gb": 100.0, "total_gb": 200.0}, {"free_gb": 101.5, "total_gb": 200.0}])
    monkeypatch.setattr(window, "_take_snapshot", lambda: next(snapshots))

    window.run_selected_actions()

    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=10000)
    texts = [w.text() for w in window._summary_dialog.findChildren(QLabel)]
    assert any("+1.5 GB" in t for t in texts)


def test_batch_summary_shows_before_after_metrics(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False),
                        is_admin=True, run_id="run_snap_metrics")
    qtbot.addWidget(window)
    window._batch_results = [("hello", 0)]
    window._snapshot_before = {
        "free_gb": 40.0, "temp_user_mb": 3000.0, "temp_user_complete": False,
        "startup_entries": 8, "recycle_bin_mb": 500.0, "mem_available_mb": 4000,
    }
    window._snapshot_after = {
        "free_gb": 43.5, "temp_user_mb": 10.0, "temp_user_complete": True,
        "startup_entries": 9, "recycle_bin_mb": None, "mem_available_mb": 4000,
    }

    window._show_batch_summary(tmp_path / "report.html")

    dialog = window._summary_dialog
    names = [w.text() for w in dialog.findChildren(QLabel, "summaryMetricName")]
    assert names == [
        "Free space on the system drive", "User temporary files (%TEMP%)",
        "Startup programs (Run keys)", "Available memory (RAM)",
    ]  # Recycle Bin unknown after the batch -> omitted
    deltas = {w.text(): w.property("trend") for w in dialog.findChildren(QLabel, "summaryMetricDelta")}
    assert deltas["(+3.5 GB)"] == "good"
    assert deltas["(+1)"] == "bad"
    assert deltas["(0 MB)"] == "same"
    assert any(t.startswith("(≤ −") and trend == "good" for t, trend in deltas.items())
    texts = [w.text() for w in dialog.findChildren(QLabel)]
    assert "40 GB → 43.5 GB" in texts
    assert "≥ 2.93 GB → 10 MB" in texts
    assert window._t("snapshot_lower_bound_note") in texts


def test_batch_summary_lists_failed_first_with_a_hint_and_can_rerun_them(qtbot, tmp_path):
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QLabel, QPushButton

    from portablefix.executor import TIMEOUT_EXIT_CODE

    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_summary_failed")
    qtbot.addWidget(window)
    window._batch_results = [("temp_cleanup", 0), ("firewall_check", TIMEOUT_EXIT_CODE)]
    window._failure_hints = {"firewall_check": "failure_hint_timeout"}

    window._show_batch_summary(tmp_path / "report.html")

    dialog = window._summary_dialog
    rows = [w.text() for w in dialog.findChildren(QLabel) if w.objectName() in ("summaryRow", "summaryHint")]
    assert rows == [
        "[FAILED] Firewall status", window._t("failure_hint_timeout"), "[OK] Temp cleanup",
    ]
    buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
    # One primary, Close, and the rare ones behind "More" (rule R2).
    assert window._t("open_report_folder") in [a.text() for a in dialog.findChildren(QAction)]
    assert [b.text() for b in dialog.findChildren(QPushButton) if b.objectName() == "runButton"] == [window._t("open_report")]
    assert window._t("purge_close") in buttons

    buttons[window._t("rerun_failed")].click()

    assert [aid for aid, cb in window._action_checkboxes.items() if cb.isChecked()] == ["firewall_check"]
    assert not dialog.isVisible()


def test_failure_hint_maps_exit_codes_and_access_denied():
    from portablefix import executor
    from portablefix.gui.main_window import _failure_hint

    assert _failure_hint(executor.TIMEOUT_EXIT_CODE, []) == "failure_hint_timeout"
    assert _failure_hint(executor.CANCELLED_EXIT_CODE, []) == "failure_hint_cancelled"
    assert _failure_hint(executor.POWERSHELL_NOT_FOUND_EXIT_CODE, []) == "failure_hint_powershell"
    assert _failure_hint(1, ["Set-Item : Access is denied."]) == "failure_hint_denied"
    assert _failure_hint(1, ["boom"]) == "failure_hint_generic"
    assert _failure_hint(3010, []) == "failure_hint_reboot"
    assert _failure_hint(1, ["The file is being used by another process."]) == "failure_hint_in_use"
    assert _failure_hint(1, ["Chyba 0x80072EE7"]) == "failure_hint_network"


def test_batch_summary_without_comparable_metrics_shows_no_metrics(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False),
                        is_admin=True, run_id="run_snap_empty")
    qtbot.addWidget(window)
    window._batch_results = [("hello", 0)]
    window._snapshot_before = {"free_gb": None, "startup_entries": 3}
    window._snapshot_after = {}

    window._show_batch_summary(tmp_path / "report.html")

    assert window._summary_dialog.findChildren(QLabel, "summaryMetricName") == []


def test_take_snapshot_returns_extended_metrics_without_raising(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
                        is_admin=True, run_id="run_snap_keys")
    qtbot.addWidget(window)

    snap = window._take_snapshot()

    for key in ("free_gb", "total_gb", "temp_user_mb", "temp_windows_mb", "recycle_bin_mb",
                "startup_entries", "mem_available_mb"):
        assert key in snap
    json.dumps(snap)


def test_batch_summary_open_undo_script_button_present_when_undo_steps_exist(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from portablefix import restore_point

    # REPAIR-category actions trigger a real System Restore Point attempt
    # (Checkpoint-Computer) before dispatch - must be mocked or this test
    # would hang on/actually invoke a real Windows system call.
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m05_windows_update\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: step_one\n"
        "    label_sk: \"X\"\n"
        "    label_en: \"X\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'one'\"\n"
        "    undo_command: \"Write-Output 'undo-one'\"\n",
        encoding="utf-8",
    )
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id="run_undo_button")
    qtbot.addWidget(window)
    window._action_checkboxes["step_one"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=10000)
    buttons = [b.text() for b in window._summary_dialog.findChildren(QPushButton)]
    assert "Open undo script" in buttons
    assert window._undo_script_path is not None
    assert window._undo_script_path.exists()


def test_batch_summary_has_no_open_undo_script_button_when_no_undo_steps(qtbot, tmp_path):
    from PySide6.QtWidgets import QPushButton

    base_dir = _make_base_dir(tmp_path)  # "hello" action has no undo_command
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_no_undo_button")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=10000)
    buttons = [b.text() for b in window._summary_dialog.findChildren(QPushButton)]
    assert "Open undo script" not in buttons


def test_select_all_shortcut_guard_skips_when_search_box_focused(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    settings = Settings(language="en")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_shortcut_guard")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitActive(window, timeout=5000)
    page = next(c for c, ids in window._category_action_ids.items() if "first_action" in ids)
    window._goto(page)

    window.search_box.setFocus()
    qtbot.waitUntil(lambda: window.search_box.hasFocus(), timeout=5000)
    window._on_select_all_shortcut()
    assert not window._action_checkboxes["first_action"].isChecked()

    window.search_box.clearFocus()
    window.category_list.setFocus()
    qtbot.waitUntil(lambda: window.category_list.hasFocus(), timeout=5000)
    window._on_select_all_shortcut()
    assert window._action_checkboxes["first_action"].isChecked()


def test_select_all_shortcut_takes_the_current_page_only(qtbot, tmp_path):
    from portablefix.models import ModuleCategory

    window = _two_category_window(qtbot, tmp_path, "run_shortcut_page")
    window.show()
    qtbot.waitActive(window, timeout=5000)
    window.category_list.setFocus()
    qtbot.waitUntil(lambda: window.category_list.hasFocus(), timeout=5000)

    # D4: a page of one category - its actions, nothing else.
    window._goto(ModuleCategory.CLEANUP)
    window._on_select_all_shortcut()
    assert _checked_ids(window) == {"clean_action"}

    # "All actions" unfiltered is the whole catalog: refused, with the way to do it.
    window._apply_selection(list(window._action_checkboxes), "none")
    window._goto(ModuleCategory.ALL)
    window._on_select_all_shortcut()
    assert _checked_ids(window) == set()
    assert "Select in the whole catalog" in window.statusBar().currentMessage()

    # Narrowed by a search it selects what is shown.
    window.search_box.setText("diag_")
    window._on_select_all_shortcut()
    assert _checked_ids(window) == {"diag_action"}


def test_f5_shortcut_runs_selected_but_not_while_batch_already_active(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", dry_run=False)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_f5")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)

    # F5 while a batch is already flagged active must not re-enter
    # run_selected_actions - the run_button.setEnabled(False) guard that
    # protects a stray mouse click doesn't stop a keyboard shortcut.
    window._batch_active = True
    window._on_run_shortcut()
    assert window._queue == []
    window._batch_active = False

    window._on_run_shortcut()
    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)
    assert "hello-from-gui-test" in window.console.toPlainText()


def test_high_contrast_mode_drops_custom_theme_on_window_and_dialogs(qtbot, tmp_path, monkeypatch):
    # research-accessibility.md Finding 3: every place that used to set
    # style.STYLE goes through style.stylesheet(), so High Contrast users
    # get their system colors on the main window *and* its dialogs.
    from portablefix.gui import style

    monkeypatch.setattr(style, "is_high_contrast", lambda: True)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_hc")
    qtbot.addWidget(window)
    assert window.styleSheet() == ""

    window.console_popout_button.click()
    assert window._console_window is not None
    assert window._console_window.styleSheet() == ""
    window._console_window.close()


def test_normal_mode_keeps_custom_theme(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import style

    monkeypatch.setattr(style, "is_high_contrast", lambda: False)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_nohc")
    qtbot.addWidget(window)
    assert window.styleSheet() == style.STYLE


def test_dashboard_health_areas_are_unknown_until_findings_then_explained(qtbot, tmp_path):
    # Research G02: no score formula - every area is Unknown until a
    # diagnostic reports on it, then shows its verdict and the reason.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True,
                        run_id="run_score")
    qtbot.addWidget(window)
    assert all(t[1].property("state") == "unknown" for t in window._health_tiles.values())

    window._findings = {
        "security.uac": {"id": "security.uac", "severity": "attention", "area": "security", "msg_sk": "s",
                         "msg_en": "UAC prompts are weakened", "fix": ["hello"]},
        "disk.health": {"id": "disk.health", "severity": "ok", "area": "disk", "msg_sk": "s", "msg_en": "Healthy",
                        "fix": []},
    }
    window._refresh_dashboard()
    tile, state, _ = window._health_tiles["security"]
    assert state.property("state") == "attention" and state.text() == "Attention · 1 problem"
    assert tile.toolTip() == "UAC prompts are weakened"
    assert "Security: Attention" in tile.accessibleName()
    assert window._health_tiles["disk"][1].property("state") == "ok" and set(window._fix_buttons) == {"security.uac"}
    assert window._health_tiles["battery"][1].property("state") == "unknown"
    window._fix_buttons["security.uac"].click()
    assert window._queue_total == 1 and window._batch_dry_run
    qtbot.waitUntil(lambda: not window._batch_start_blocked(), timeout=15000)


def _two_action_base_dir(tmp_path):
    module_dir = tmp_path / "Modules" / "m01_diagnostics"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m01_diagnostics\n"
        "actions:\n"
        "  - {id: one, label_sk: Jedna, label_en: One, risk: SAFE, command: \"Write-Output 1\"}\n"
        "  - {id: two, label_sk: Dva, label_en: Two, risk: SAFE, command: \"Write-Output 2\"}\n",
        encoding="utf-8",
    )
    return tmp_path


def test_custom_preset_save_apply_delete_persists(qtbot, tmp_path, monkeypatch):
    from portablefix.settings import load_settings

    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_preset")
    qtbot.addWidget(window)
    assert not window.save_preset_button.isEnabled()

    window._action_checkboxes["two"].setChecked(True)
    assert window.save_preset_button.isEnabled()
    assert window._save_custom_preset("  Môj servis  ", ["two"]) is True
    assert load_settings(base_dir).custom_presets == {"Môj servis": ["two"]}
    button = window._preset_buttons["custom:Môj servis"]
    assert button.text() == "Môj servis · 1"

    window._apply_selection(list(window._action_checkboxes), "none")
    window._action_checkboxes["one"].setChecked(True)
    # "one" was ticked by hand: the preset asks before it replaces it (D1).
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a: QMessageBox.Yes))
    button.click()
    assert window._action_checkboxes["two"].isChecked()
    assert not window._action_checkboxes["one"].isChecked()

    # Deleting asks first; "No" keeps the preset.
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda p, t, text, *a: asked.append(text) or QMessageBox.No))
    window._delete_custom_preset("Môj servis")
    assert "Môj servis" in asked[0] and "custom:Môj servis" in window._preset_buttons
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a: QMessageBox.Yes))
    window._delete_custom_preset("Môj servis")
    assert "custom:Môj servis" not in window._preset_buttons
    assert load_settings(base_dir).custom_presets == {}


def test_custom_preset_rejects_empty_name_and_respects_overwrite_answer(qtbot, tmp_path, monkeypatch):
    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_preset2")
    qtbot.addWidget(window)
    assert window._save_custom_preset("   ", ["one"]) is False
    assert window._save_custom_preset("A", ["one"]) is True
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.No)
    assert window._save_custom_preset("A", ["two"]) is False
    assert asked[0][-1] == QMessageBox.StandardButton.No  # overwriting is not the default (review G11)
    assert window.settings.custom_presets["A"] == ["one"]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    assert window._save_custom_preset("A", ["two"]) is True
    assert window.settings.custom_presets["A"] == ["two"]


def test_custom_presets_survive_language_toggle(qtbot, tmp_path):
    base_dir = _two_action_base_dir(tmp_path)
    settings = Settings(custom_presets={"Moje": ["one"]})
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_preset3")
    qtbot.addWidget(window)
    assert "custom:Moje" in window._preset_buttons
    _toggle_language(qtbot, window)
    assert "custom:Moje" in window._preset_buttons


def test_console_line_count_is_capped(qtbot, tmp_path):
    from portablefix.gui.main_window import CONSOLE_MAX_LINES

    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_console")
    qtbot.addWidget(window)
    assert window.console.maximumBlockCount() == CONSOLE_MAX_LINES


def test_dashboard_history_lists_past_runs(qtbot, tmp_path):
    import socket

    base_dir = _two_action_base_dir(tmp_path)
    reports = base_dir / "Reports"
    reports.mkdir()
    data = {"run_id": "20260924T100000-abcd", "generated_at": "2026-09-24T10:00:00+00:00",
            "actions": [{"exit_code": 1, "dry_run": False}]}
    (reports / f"{socket.gethostname()}_20260924T100000-abcd.json").write_text(json.dumps(data), encoding="utf-8")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_hist")
    qtbot.addWidget(window)
    from reports_page import reports_page

    page = reports_page(window)
    assert page.keys() == [(socket.gethostname(), "20260924T100000-abcd")]
    assert page.item(page.current_key()).text(4) == "1"  # failed
    # The Overview's "last run" line marks it too.
    assert window._last_run_layout.itemAt(0).widget().property("failed") is True


def test_job_details_are_kept_and_technician_persisted(qtbot, tmp_path):
    from portablefix.settings import load_settings

    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_job")
    qtbot.addWidget(window)
    assert window.job_button.text() == "Zákazka…"
    window._set_job("  Ján Technik ", "Firma s.r.o. #1234", "Pomalý štart, vírus?")
    assert window._job_info() == {
        "technician": "Ján Technik",
        "client": "Firma s.r.o. #1234",
        "note": "Pomalý štart, vírus?",
    }
    assert window.job_button.text() == "Zákazka: Firma s.r.o. #1234"
    assert load_settings(base_dir).technician_name == "Ján Technik"
    # Survives the full UI rebuild of a language toggle.
    _toggle_language(qtbot, window)
    assert window.job_button.text() == "Job: Firma s.r.o. #1234"


def test_job_dialog_accept_applies_values(qtbot, tmp_path):
    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(technician_name="Eva"), is_admin=True, run_id="run_job2",
    )
    qtbot.addWidget(window)
    window._open_job_dialog()
    dialog = window._job_dialog
    dialog.client_edit.setText("Klient X")
    dialog.note_edit.setPlainText("poznámka")
    dialog.accept()
    assert window._job_info() == {"technician": "Eva", "client": "Klient X", "note": "poznámka"}


def test_ctrl_f_focuses_search_and_esc_clears_it(qtbot, tmp_path):
    from PySide6.QtCore import Qt

    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_keys")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    window.activateWindow()
    window._on_search_shortcut()
    # Offscreen windows never become active, so check the window's focus
    # child rather than application focus.
    assert window.focusWidget() is window.search_box
    window.search_box.setText("abc")
    qtbot.keyClick(window.search_box, Qt.Key.Key_Escape)
    assert window.search_box.text() == ""


def test_batch_finished_notification_is_silent_when_window_is_active(qtbot, tmp_path, monkeypatch):
    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_notify")
    qtbot.addWidget(window)
    alerts = []
    monkeypatch.setattr(QApplication, "alert", lambda *a: alerts.append(a))
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    window._notify_batch_finished()
    assert alerts == []
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    window._batch_results = [("one", 0), ("two", 1)]
    window._notify_batch_finished()
    assert len(alerts) == 1


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in self._slots:
            slot(*args)


class _FakeRunner:
    """Stands in for ActionRunner so audit-trail wiring can be tested
    without a real powershell.exe (finishes synchronously with exit 0)."""

    def __init__(self, plan, parent=None, **kwargs):
        self.output_line = _FakeSignal()
        self.finished_with_code = _FakeSignal()
        self.captured_output = ["fake-output"]

    def start(self):
        self.finished_with_code.emit(0)

    def cancel(self):
        pass

    def wait(self, *args):
        return True


def _destructive_window(qtbot, tmp_path, monkeypatch, run_id, language="en"):
    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language=language, dry_run=False),
        is_admin=True, run_id=run_id,
    )
    qtbot.addWidget(window)
    # Tests below drive a single step directly - keep the batch loop (and
    # its end-of-batch report/snapshot) out of it.
    monkeypatch.setattr(window, "_run_next", lambda: None)
    return window, base_dir


def test_declined_destructive_confirmation_is_logged_with_exact_warning_text(qtbot, tmp_path, monkeypatch):
    # research-reporting.md F2: a "No" to the risk warning is evidence too.
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: shown.append(a[2]) or QMessageBox.No))
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_decl_log")
    module, action = window._find_action("risky_thing")

    window._dispatch_action(module, action)

    log_path = audit_log_path(base_dir, "run_decl_log")
    assert _executed_action_ids(log_path) == []
    [event] = _system_events(log_path, "risk_declined")
    assert event["subject"] == "m02_cleanup/risky_thing"
    assert event["decision"] == "declined"
    assert event["warned"] is True
    assert event["risk"] == "DESTRUCTIVE"
    assert event["warning_text"] == shown[0]
    assert event["exit_code"] is None


def test_accepted_confirmation_records_the_warning_shown_in_the_action_entry(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: shown.append(a[2]) or QMessageBox.Yes))
    monkeypatch.setattr(mw, "ActionRunner", _FakeRunner)
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_warn_ok")
    module, action = window._find_action("risky_thing")

    window._dispatch_action(module, action)

    [entry] = [e for e in _audit_entries(audit_log_path(base_dir, "run_warn_ok")) if e["action_id"] == "risky_thing"]
    assert entry["warned"] is True
    assert entry["warning_text"] == shown[0]
    assert "Risky thing" in entry["warning_text"]
    assert entry["risk"] == "DESTRUCTIVE"


def test_safe_action_is_logged_as_not_warned(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw

    monkeypatch.setattr(mw, "ActionRunner", _FakeRunner)
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_safe_nowarn")
    module, action = window._find_action("safe_thing")

    window._dispatch_action(module, action)

    [entry] = _audit_entries(audit_log_path(base_dir, "run_safe_nowarn"))
    assert entry["warned"] is False and entry["warning_text"] == ""


def test_restore_point_failure_and_proceed_decision_are_logged(qtbot, tmp_path, monkeypatch):
    # research-reporting.md F1 + F3.
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: QMessageBox.Yes))
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_rp_proceed")
    dispatched = []
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: dispatched.append(a.id))
    module, action = window._find_action("risky_thing")

    window._on_restore_point_checked(False, "System Restore is disabled", module, action)

    log_path = audit_log_path(base_dir, "run_rp_proceed")
    [rp] = _system_events(log_path, "restore_point")
    assert rp["exit_code"] == 1
    assert "System Restore is disabled" in rp["output"]
    assert rp["subject"] == "m02_cleanup/risky_thing"
    assert rp["elevated"] is True
    [decision] = _system_events(log_path, "restore_point_decision")
    assert decision["decision"] == "proceed"
    assert decision["warning_text"]
    assert dispatched == ["risky_thing"]


def test_restore_point_failure_declined_logs_skip_decision(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **kw: QMessageBox.No))
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_rp_skip")
    dispatched = []
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: dispatched.append(a.id))
    module, action = window._find_action("risky_thing")

    window._on_restore_point_checked(False, "", module, action)

    [decision] = _system_events(audit_log_path(base_dir, "run_rp_skip"), "restore_point_decision")
    assert decision["decision"] == "skip"
    assert dispatched == []


def test_successful_restore_point_logs_no_decision(qtbot, tmp_path, monkeypatch):
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_rp_ok")
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: None)
    module, action = window._find_action("risky_thing")

    window._on_restore_point_checked(True, "", module, action)

    log_path = audit_log_path(base_dir, "run_rp_ok")
    assert [e["exit_code"] for e in _system_events(log_path, "restore_point")] == [0]
    assert _system_events(log_path, "restore_point_decision") == []


def test_restore_point_sequence_flows_from_runner_into_audit_log(qtbot, tmp_path, monkeypatch):
    # research-reporting.md F1: the real RestorePointRunner signal carries the
    # created point's SequenceNumber through to the "_system" audit entry.
    from portablefix import restore_point

    monkeypatch.setattr(
        restore_point, "create_restore_point",
        lambda description: restore_point.RestorePointResult(
            True, "", {"sequence_number": 123, "creation_time": "20260924101530.123456-000"},
        ),
    )
    _write_module(tmp_path, "m04_integrity", "REPAIR", "safe_repair_action", changes_system=True)
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False),
        is_admin=True, run_id="run_rp_seq",
    )
    qtbot.addWidget(window)
    window._action_checkboxes["safe_repair_action"].setChecked(True)
    dispatched = []
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: dispatched.append(a.id))
    # Only the restore-point step matters here: no real disk snapshot
    # (SystemDrive doesn't exist off Windows) ...
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})

    window.run_selected_actions()

    qtbot.waitUntil(lambda: dispatched == ["safe_repair_action"], timeout=10000)
    # ... and the stubbed dispatch never finishes the batch - end it so
    # teardown's closeEvent doesn't ask about a running batch.
    window._batch_active = False
    [rp] = _system_events(audit_log_path(tmp_path, "run_rp_seq"), "restore_point")
    assert rp["exit_code"] == 0
    assert rp["restore_point_sequence"] == 123
    assert rp["restore_point_created"] == "20260924101530.123456-000"
    assert "#123" in rp["output"]


def test_restore_point_without_info_logs_no_sequence(qtbot, tmp_path, monkeypatch):
    # Lookup failed (or an older caller passes no info) - still "created".
    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_rp_noseq")
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: None)
    module, action = window._find_action("risky_thing")

    window._on_restore_point_checked(True, "", module, action, {})

    [rp] = _system_events(audit_log_path(base_dir, "run_rp_noseq"), "restore_point")
    assert rp["exit_code"] == 0
    assert rp["restore_point_sequence"] is None
    assert rp["output"] == "System Restore Point created."


def test_irreversible_action_is_listed_in_undo_script(qtbot, tmp_path, monkeypatch):
    # research-reporting.md F9: undo.ps1 must not imply a DESTRUCTIVE change
    # without an undo_command was reversible.
    from types import SimpleNamespace

    window, base_dir = _destructive_window(qtbot, tmp_path, monkeypatch, "run_irrev")
    runner = SimpleNamespace(captured_output=["done"])

    window._on_action_finished("m02_cleanup", "safe_thing", "cmd", 0, runner)
    window._on_action_finished("m02_cleanup", "risky_thing", "cmd", 0, runner, "warned")

    content = (base_dir / "Backups" / "run_irrev" / "undo.ps1").read_text(encoding="utf-8")
    assert "# NOT reversible" in content
    assert "[DESTRUCTIVE] Risky thing (risky_thing)" in content
    assert "safe_thing" not in content
    assert "# full report:" in content


def test_dry_run_irreversible_action_writes_no_undo_script(qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=True),
        is_admin=True, run_id="run_irrev_dry",
    )
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_run_next", lambda: None)

    window._on_action_finished("m02_cleanup", "risky_thing", "cmd", 0, SimpleNamespace(captured_output=[]))

    assert not (base_dir / "Backups").exists()


def test_report_is_flagged_when_state_dir_is_the_temp_fallback(qtbot, tmp_path, monkeypatch):
    # research-reporting.md F4: main.py passes different assets/state dirs
    # only when the USB wasn't writable.
    from portablefix import report

    usb = tmp_path / "usb"
    usb.mkdir()
    assets_dir = _make_base_dir(usb)
    state_dir = tmp_path / "temp_fallback"
    state_dir.mkdir()
    window = MainWindow(assets_dir=assets_dir, state_dir=state_dir, settings=Settings(language="en"), is_admin=True, run_id="run_fb")
    qtbot.addWidget(window)
    captured = {}

    def fake_generate_report(*args, **kwargs):
        captured.update(kwargs)
        raise OSError("stop here")

    monkeypatch.setattr(report, "generate_report", fake_generate_report)
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})
    window._batch_active = True
    window._queue = []
    window._run_next()

    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)
    assert captured["storage_fallback"] is True
    same = MainWindow(assets_dir=assets_dir, state_dir=assets_dir, settings=Settings(language="en"), is_admin=True, run_id="run_nofb")
    qtbot.addWidget(same)
    assert same._storage_fallback is False


def test_action_accessible_name_is_translated(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _TWO_SAFE_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="sk"), is_admin=True, run_id="run_a11y_sk")
    qtbot.addWidget(window)

    name = window._action_checkboxes["first_action"].accessibleName()
    assert "riziko: Bezpečné" in name
    assert "risk:" not in name


def test_batch_summary_dialog_focuses_open_report_button(qtbot, tmp_path):
    # research-accessibility.md Finding 7.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_sum_focus")
    qtbot.addWidget(window)
    window._batch_results = [("hello", 0)]

    window._show_batch_summary(tmp_path / "report.html")

    dialog = window._summary_dialog
    focused = dialog.focusWidget()
    assert focused is not None and focused.text() == window._t("open_report")
    assert focused.isDefault()


def test_batch_progress_is_announced_to_screen_readers(qtbot, tmp_path, monkeypatch):
    # research-accessibility.md Finding 4.
    from portablefix.gui import main_window as mw

    announced = []
    monkeypatch.setattr(mw, "_announce_to_screen_reader", lambda widget, text: announced.append(text))
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_announce")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_dispatch_action", lambda m, a: None)
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()

    assert announced == ["Running 1/1: Greeting"]

    # End of batch: the outcome is announced too, once the report exists.
    from portablefix import report

    monkeypatch.setattr(report, "generate_report", lambda *a, **kw: (tmp_path / "r.html", tmp_path / "r.json"))
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    window._batch_results = [("hello", 0)]
    window._run_next()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)
    assert announced[-1] == window._t("batch_done_message").format(ok=1, failed=0)
    assert window._batch_active is False


def test_announce_to_screen_reader_is_safe_to_call(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_announce2")
    qtbot.addWidget(window)
    sent = []

    class FakeEvent:
        def __init__(self, widget, text):
            sent.append(text)

    class FakeAccessible:
        updateAccessibility = staticmethod(lambda event: sent.append(event))

    # Qt < 6.8 has neither name: mw.QAccessible can be None.
    monkeypatch.setattr(mw, "QAccessibleAnnouncementEvent", FakeEvent)
    monkeypatch.setattr(mw, "QAccessible", FakeAccessible)
    mw._announce_to_screen_reader(window, "text")
    mw._announce_to_screen_reader(window, "")
    assert sent[0] == "text" and isinstance(sent[1], FakeEvent) and len(sent) == 2
    # Qt < 6.8 has no such event: a silent no-op, never an error.
    monkeypatch.setattr(mw, "QAccessibleAnnouncementEvent", None)
    mw._announce_to_screen_reader(window, "text")
    assert len(sent) == 2


def test_announce_to_screen_reader_builds_the_real_qt_event(qtbot, tmp_path, monkeypatch):
    # Qt 6.8 (pinned) ships QAccessibleAnnouncementEvent; the fakes above would
    # not notice a renamed or re-signatured class. Constructing and posting the
    # real one must not raise (no screen reader is attached here, so it is
    # delivered to no one).
    from portablefix.gui import main_window as mw

    assert mw.QAccessibleAnnouncementEvent is not None, "Qt >= 6.8 expected (requirements.txt)"
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_announce3")
    qtbot.addWidget(window)
    posted = []
    real_update = mw.QAccessible.updateAccessibility
    monkeypatch.setattr(mw.QAccessible, "updateAccessibility", staticmethod(lambda event: (posted.append(event), real_update(event))))
    mw._announce_to_screen_reader(window, "Done")
    assert isinstance(posted[0], mw.QAccessibleAnnouncementEvent)


def test_style_muted_text_meets_wcag_aa_contrast():
    # research-accessibility.md §3 (contrast): 9pt muted labels and the idle
    # dashboard count must reach 4.5:1 on the card/button surfaces.
    import re

    from portablefix.gui import style

    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    def contrast(a, b):
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    for selector in ("QLabel#selectionScope", 'QLabel#countPill[state="idle"]', "QLabel#actionDetailLabel"):
        block = style.STYLE.split(selector + " {", 1)[1].split("}", 1)[0]
        color = re.search(r"\bcolor:\s*(#[0-9a-fA-F]{6})", block).group(1)
        for surface in (style.PALETTES["dark"][name] for name in ("surface", "control", "bg")):
            assert contrast(color, surface) >= 4.5, (selector, color, surface)
    assert "QToolButton:focus" in style.STYLE
    assert 'QFrame#actionCard[tile="true"]:focus' in style.STYLE


def _report_window(qtbot, tmp_path, monkeypatch, run_id):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id=run_id)
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_take_snapshot", lambda: {})
    # What run_selected_actions leaves behind right before the last action ends.
    window._batch_active = True
    window.run_button.setEnabled(False)
    window._queue = []
    window._batch_results = [("hello", 0)]
    return window


def test_batch_end_report_is_generated_off_the_gui_thread_then_summary_follows(qtbot, tmp_path, monkeypatch):
    # research-app-performance.md 4.3: the report used to be written on the
    # GUI thread, freezing the window at every batch end.
    import threading

    from portablefix import report

    window = _report_window(qtbot, tmp_path, monkeypatch, "run_report_thread")
    release = threading.Event()
    report_threads = []
    order = []

    def slow_generate_report(*args, **kwargs):
        report_threads.append(threading.current_thread())
        release.wait(5)
        return tmp_path / "r.html", tmp_path / "r.json"

    monkeypatch.setattr(report, "generate_report", slow_generate_report)
    real_refresh = window._refresh_dashboard
    monkeypatch.setattr(window, "_refresh_dashboard", lambda: order.append("dashboard") or real_refresh())
    monkeypatch.setattr(window, "_notify_batch_finished", lambda: order.append("notify"))
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: order.append(("summary", path)))

    window._run_next()

    # _run_next returned while the report is still being written - the GUI
    # thread is free, and nothing that needs the report has happened yet.
    assert window._batch_active is False
    assert order == []
    assert window.run_button.isEnabled() is False
    release.set()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)

    assert report_threads and report_threads[0] is not threading.main_thread()
    assert order == ["dashboard", "notify", ("summary", tmp_path / "r.html")]
    assert not window._batch_start_blocked()


def test_batch_end_report_write_failure_still_finishes_the_batch(qtbot, tmp_path, monkeypatch):
    from portablefix import report

    window = _report_window(qtbot, tmp_path, monkeypatch, "run_report_oserror")
    order = []

    def failing_generate_report(*args, **kwargs):
        raise OSError("USB unplugged")

    monkeypatch.setattr(report, "generate_report", failing_generate_report)
    monkeypatch.setattr(window, "_notify_batch_finished", lambda: order.append("notify"))
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: order.append("summary"))

    window._run_next()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)

    assert window.console.toPlainText().count(window._t("disk_write_failed")) == 1
    # No report, so no "report is ready" summary - but the batch still ends.
    assert order == ["notify"]
    assert not window._batch_start_blocked()


def test_new_batch_is_refused_while_previous_report_is_being_written(qtbot, tmp_path, monkeypatch):
    # A second batch would append to the audit log the report thread is
    # reading and race it for the same report files.
    window = _report_window(qtbot, tmp_path, monkeypatch, "run_report_busy")
    window._batch_active = False
    window._report_runner = object()
    window._action_checkboxes["hello"].setChecked(True)

    window.run_selected_actions()
    window._on_run_shortcut()

    assert window._batch_active is False
    assert window._queue == []
    window._report_runner = None


def test_close_event_waits_for_an_in_flight_report_runner(qtbot, tmp_path, monkeypatch):
    import threading
    import time

    from portablefix import report

    window = _report_window(qtbot, tmp_path, monkeypatch, "run_report_close")
    started = threading.Event()
    done = threading.Event()

    def slow_generate_report(*args, **kwargs):
        started.set()
        time.sleep(0.5)
        done.set()
        return tmp_path / "r.html", tmp_path / "r.json"

    monkeypatch.setattr(report, "generate_report", slow_generate_report)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: pytest.fail("summary after close"))
    window._run_next()
    assert started.wait(5)

    window.close()

    # closeEvent returned only once the thread finished (Qt aborts the
    # process if a running QThread is destroyed with its parent).
    assert done.is_set()
    qtbot.waitUntil(lambda: window._report_runner is None, timeout=10000)


def test_batch_ending_after_close_writes_the_report_without_a_thread(qtbot, tmp_path, monkeypatch):
    # closeEvent has already waited on every runner by then - a new thread
    # could outlive the window.
    import threading

    from portablefix import report

    window = _report_window(qtbot, tmp_path, monkeypatch, "run_report_closed")
    calls = []
    monkeypatch.setattr(
        report, "generate_report",
        lambda *a, **kw: calls.append(threading.current_thread()) or (tmp_path / "r.html", tmp_path / "r.json"),
    )
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: pytest.fail("summary after close"))
    window._closed = True

    window._run_next()

    assert calls == [threading.main_thread()]
    assert window._report_runner is None


_UNDO_PAIR_YAML = """
module_id: m05_windows_update
category: REPAIR
actions:
  - id: step_one
    label_sk: "X"
    label_en: "X"
    risk: SAFE
    command: "Write-Output 'one'"
    undo_command: "Write-Output 'undo-one'"
  - id: step_two
    label_sk: "Y"
    label_en: "Y"
    risk: SAFE
    command: "Write-Output 'two'"
    undo_command: "Write-Output 'undo-two'"
"""


def test_undo_script_is_only_rewritten_when_its_content_changes(qtbot, tmp_path, monkeypatch):
    # research-app-performance.md 4.2: every later batch's pre-restore-point
    # write used to rewrite an identical undo.ps1.
    from types import SimpleNamespace

    from portablefix import undo

    module_dir = tmp_path / "Modules" / "m05_windows_update"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(_UNDO_PAIR_YAML, encoding="utf-8")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False), is_admin=True, run_id="run_undo_cheap")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_run_next", lambda: None)
    writes = []
    real_create = undo.create_undo_script
    monkeypatch.setattr(undo, "create_undo_script", lambda *a, **kw: writes.append(1) or real_create(*a, **kw))
    undo_path = tmp_path / "Backups" / "run_undo_cheap" / "undo.ps1"
    runner = SimpleNamespace(captured_output=[])

    window._write_undo_script()
    window._write_undo_script()
    assert len(writes) == 1 and undo_path.exists()

    # Still written after every successful action, newest step first, so a
    # crash mid-batch leaves a correct script.
    window._on_action_finished("m05_windows_update", "step_one", "cmd", 0, runner)
    assert len(writes) == 2
    assert "Write-Output 'undo-one'" in undo_path.read_text(encoding="utf-8-sig")
    window._on_action_finished("m05_windows_update", "step_two", "cmd", 0, runner)
    content = undo_path.read_text(encoding="utf-8-sig")
    assert content.index("Write-Output 'undo-two'") < content.index("Write-Output 'undo-one'")
    assert content.startswith("# PortableFix undo script")
    assert "# full report:" in content

    window._write_undo_script()  # nothing new
    assert len(writes) == 3  # unchanged -> skipped

    undo_path.unlink()
    window._write_undo_script()
    assert len(writes) == 4 and undo_path.exists()


def test_close_event_waits_long_enough_for_a_running_restore_point(qtbot, tmp_path):
    from portablefix import restore_point

    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(), is_admin=True, run_id="run_rp_close")
    qtbot.addWidget(window)
    waits = []

    class _FakeRunner:
        def wait(self, timeout_ms):
            waits.append(timeout_ms)
            return True

    window._pending_restore_point_runner = _FakeRunner()
    window.close()
    assert waits == [restore_point.RESTORE_POINT_TIMEOUT_SEC * 1000 + 5_000]


def _fake_running_rp_runner():
    from PySide6.QtCore import QObject, Signal

    class _Runner(QObject):
        finished = Signal()

        def __init__(self):
            super().__init__()
            self.running = True
            self.waits = []
            self.cancelled = False

        def isRunning(self):
            return self.running

        def request_cancel(self):
            self.cancelled = True

        def wait(self, timeout_ms):
            self.waits.append(timeout_ms)
            return True

    return _Runner()


def test_close_while_restore_point_runs_waits_without_blocking_then_closes(qtbot, tmp_path):
    # Blocking closeEvent for up to ~5 min froze the window; instead the
    # close is deferred, the batch cancelled, and the window closes itself
    # once the restore point has finished.
    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_rp_defer")
    qtbot.addWidget(window)
    window.show()
    runner = _fake_running_rp_runner()
    window._pending_restore_point_runner = runner
    window._queue = ["one", "two"]

    window.close()

    assert window.isVisible()
    assert window._cancel_requested is True
    assert window._queue == []
    assert "restore point" in window.statusBar().currentMessage()
    assert runner.cancelled  # REVIEW_GUI G7: the checkpoint is killed, not waited out

    runner.running = False
    runner.finished.emit()

    assert not window.isVisible()
    assert window._closed is True


def test_restore_point_result_after_close_never_dispatches_the_guarded_action(qtbot, tmp_path, monkeypatch):
    # Regression: closing during Checkpoint-Computer used to let the
    # restore point's result dispatch the guarded repair action with no
    # window left - unlogged, outliving the app.
    base_dir = _two_action_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_rp_after_close")
    qtbot.addWidget(window)
    window.show()
    monkeypatch.setattr(window, "_dispatch_action", lambda *a, **k: pytest.fail("dispatched after close"))
    questions = []
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: questions.append(a) or QMessageBox.StandardButton.Yes)
    )
    runner = _fake_running_rp_runner()
    window._pending_restore_point_runner = runner
    window._batch_active = True
    window._queue = ["two"]
    module, action = window._find_action("one")

    window.close()  # deferred: batch cancelled
    window._on_restore_point_checked(True, "", module, action)
    runner.running = False
    runner.finished.emit()

    _wait_batch_idle(qtbot, window)
    assert not window.isVisible()
    # Asked once ("batch running, close anyway?"), not again on the real close.
    assert len(questions) == 1


def _handoff_buttons(container):
    from PySide6.QtWidgets import QPushButton

    return [b for b in container.findChildren(QPushButton) if b.text() == "Save client package"]


def test_batch_summary_handoff_button_saves_client_package(qtbot, tmp_path, monkeypatch):
    import socket
    import zipfile

    from PySide6.QtWidgets import QDialog

    from portablefix.gui.mw_reports import PackageDialog

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_handoff")
    qtbot.addWidget(window)
    window._action_checkboxes["hello"].setChecked(True)
    window.run_selected_actions()
    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=15000)
    _wait_batch_idle(qtbot, window)

    buttons = _handoff_buttons(window._summary_dialog)
    assert len(buttons) == 1
    offered = []
    dest = tmp_path / "out" / "package.zip"

    def _fake_package_dialog(dialog):
        offered.append(dialog.path_edit.text())
        dialog.path_edit.setText(str(dest))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PackageDialog, "exec", _fake_package_dialog)
    buttons[0].click()

    expected_name = f"PortableFix_{socket.gethostname()}_run_handoff.zip"
    assert offered == [str(base_dir / "Reports" / expected_name)]
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
    assert {"README.txt", "report.html", "report.json", "audit_log.jsonl"} <= names
    # isHidden, not isVisible - the main window itself is never shown here.
    assert not window._handoff_folder_button.isHidden()
    assert window._handoff_folder_button.property("folder") == str(dest.parent)
    assert "package.zip" in window.statusBar().currentMessage()

    from PySide6.QtGui import QDesktopServices

    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    window._handoff_folder_button.click()
    # QUrl.toLocalFile() uses forward slashes on Windows - compare as paths.
    assert [Path(p) for p in opened] == [dest.parent]
    assert window._handoff_folder_button.isHidden()


def test_dashboard_history_row_has_handoff_button(qtbot, tmp_path, monkeypatch):
    import socket
    import zipfile

    base_dir = _two_action_base_dir(tmp_path)
    run_id = "20260924T100000-abcd"
    host = socket.gethostname()
    reports = base_dir / "Reports"
    reports.mkdir()
    data = {"run_id": run_id, "generated_at": "2026-09-24T10:00:00+00:00", "actions": [{"exit_code": 0, "dry_run": False}]}
    (reports / f"{host}_{run_id}.json").write_text(json.dumps(data), encoding="utf-8")
    (reports / f"{host}_{run_id}.html").write_text("<html></html>", encoding="utf-8")
    (base_dir / "Logs").mkdir(exist_ok=True)
    (base_dir / "Logs" / f"{run_id}.jsonl").write_text("{}\n", encoding="utf-8")
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_hist_handoff")
    qtbot.addWidget(window)
    from PySide6.QtWidgets import QDialog

    from portablefix.gui.mw_reports import PackageDialog
    from reports_page import reports_buttons, reports_page

    assert reports_page(window).keys() == [(host, run_id)]
    monkeypatch.setattr(PackageDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    reports_buttons(window)["Save client package"].click()

    package = reports / f"PortableFix_{host}_{run_id}.zip"
    with zipfile.ZipFile(package) as zf:
        assert sorted(zf.namelist()) == ["README.txt", "audit_log.jsonl", "report.html", "report.json"]


def test_handoff_cancelled_save_dialog_writes_nothing(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_handoff_cancel")
    qtbot.addWidget(window)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: ("", ""))
    assert window._save_handoff_package("run_handoff_cancel") is None
    assert not list(base_dir.rglob("*.zip"))


def test_handoff_write_failure_shows_disk_write_message(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from portablefix import handoff

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_handoff_fail")
    qtbot.addWidget(window)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "x.zip"), ""))

    def _boom(*args, **kwargs):
        raise OSError("USB gone")

    monkeypatch.setattr(handoff, "build_handoff_zip", _boom)
    warnings = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: warnings.append((box.text(), box.detailedText())))

    assert window._save_handoff_package("run_handoff_fail") is None
    # Next step in the text, the raw exception only under "Show Details".
    assert warnings == [(window._t("handoff_failed_dialog"), "USB gone")]
    assert window._t("handoff_failed") in window.console.toPlainText()
    assert not (tmp_path / "x.zip").exists()


def _fake_installed_program(name, quiet=None, plain="uninst.exe /x", location=None, registry_path=None):
    from portablefix import uninstaller

    return uninstaller.InstalledProgram(
        name=name, publisher="", version="1.0", estimated_size_kb=None, install_location=location,
        install_date=None, uninstall_string=plain, quiet_uninstall_string=quiet, display_icon=None,
        registry_hive=uninstaller.winreg.HKEY_LOCAL_MACHINE,
        registry_path=registry_path or rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{name}",
    )


def _uninstaller_window(qtbot, tmp_path, monkeypatch, run_id, programs, dry_run, orphans=(), is_admin=True):
    # The card reads the registry once, when it is built - fake it first.
    # No real winget scan either: on a Windows runner that takes seconds.
    from portablefix import uninstaller, winget_updates
    from portablefix.models import ModuleCategory

    from portablefix.gui import mw_uninstaller

    monkeypatch.setattr(uninstaller, "list_installed_programs", lambda *a, **k: list(programs))
    monkeypatch.setattr(uninstaller, "find_orphaned_uninstall_entries", lambda *a, **k: list(orphans))
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])
    # The panel's plain-text box (tested on its own below) answers through
    # the static QMessageBox.warning/information the tests patch.
    monkeypatch.setattr(mw_uninstaller, "_plain_box", lambda parent, icon, title, text, *a: (
        QMessageBox.information if icon == QMessageBox.Information else QMessageBox.warning
    )(parent, title, text, *a))
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=dry_run),
        is_admin=is_admin, run_id=run_id,
    )
    qtbot.addWidget(window)
    return window, window._category_groups[ModuleCategory.UNINSTALLER]


class _MenuEntry:
    """A "More" menu entry, clicked like the button it used to be."""

    def __init__(self, action):
        self.click = action.trigger
        self.isEnabled = action.isEnabled


def _panel_button(container, text):
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QPushButton

    for button in container.findChildren(QPushButton):
        if button.text() == text:
            return button
    return _MenuEntry(next(a for a in container.findChildren(QAction) if a.text() == text))


class _Row:
    """A row of a tool page's list, with the calls the tests make on a tick box."""

    def __init__(self, item):
        self._item = item

    def text(self):
        return "  ".join(filter(None, (self._item.text(c) for c in range(self._item.columnCount()))))

    def toolTip(self):
        return self._item.toolTip(0)

    def isChecked(self):
        return self._item.checkState(0) == Qt.CheckState.Checked

    def setChecked(self, checked):
        self._item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def isEnabled(self):
        return bool(self._item.flags() & Qt.ItemFlag.ItemIsUserCheckable)


def _panel_rows(container):
    """The list rows of a tool page, then the plain tick boxes beside it."""
    from PySide6.QtWidgets import QCheckBox, QTreeWidget

    rows = [
        _Row(tree.topLevelItem(i)) for tree in container.findChildren(QTreeWidget)
        for i in range(tree.topLevelItemCount())
    ]
    return rows + container.findChildren(QCheckBox)


def _tool_page(card):
    from portablefix.gui.tool_page import ToolPage

    return card if isinstance(card, ToolPage) else card.findChild(ToolPage)


def _primary_button(card):
    return _tool_page(card).primary_button


def _panel_checkbox(container, prefix):
    return next(cb for cb in _panel_rows(container) if cb.text().startswith(prefix))


def _panel_console_text(container) -> str:
    from PySide6.QtWidgets import QPlainTextEdit

    return "\n".join(w.toPlainText() for w in container.findChildren(QPlainTextEdit) if w.objectName() == "console")


def _refuse_runner(label):
    def _raise(*args, **kwargs):
        raise AssertionError(f"{label} must not be started")

    return _raise


def test_uninstaller_dry_run_previews_the_command_and_logs_without_uninstalling(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    program = _fake_installed_program("Ghost Tool", quiet="ghost-uninst.exe /S")
    calls = []
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: calls.append(p) or (True, ""))
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_dry", [program], dry_run=True)

    _panel_checkbox(card, "Ghost Tool").setChecked(True)
    _primary_button(card).click()

    assert calls == []
    console_text = _panel_console_text(card)
    assert "[DRY-RUN]" in console_text and "ghost-uninst.exe /S" in console_text
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_uninst_dry")) if e["module_id"] == "_uninstaller"]
    assert len(entries) == 1
    assert entries[0]["dry_run"] is True
    assert entries[0]["action_id"] == "Ghost Tool"
    assert entries[0]["command"] == "ghost-uninst.exe /S"
    assert entries[0]["risk"] == "DESTRUCTIVE"
    # Nothing was uninstalled, so the row stays.
    assert _panel_checkbox(card, "Ghost Tool").isChecked()


def test_uninstaller_two_entries_with_one_name_each_get_their_own_row(qtbot, tmp_path, monkeypatch):
    # C2-9: rows were keyed by DisplayName - ticking the first of two
    # same-named entries did nothing.

    from portablefix import uninstaller

    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    first = _fake_installed_program("7-Zip", quiet="first.exe /S", registry_path=base + r"\7-Zip")
    second = _fake_installed_program("7-Zip", quiet="second.exe /S", registry_path=base + r"\7-Zip-copy")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_twins", [first, second], dry_run=True)

    boxes = [cb for cb in _panel_rows(card) if cb.text().startswith("7-Zip")]
    assert len(boxes) == 2
    boxes[0].setChecked(True)
    _primary_button(card).click()

    console_text = _panel_console_text(card)
    assert "first.exe /S" in console_text and "second.exe /S" not in console_text


def test_uninstaller_declined_confirmation_uninstalls_nothing_and_logs_the_decline(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    silent = _fake_installed_program("Silent App", quiet="silent.exe /S")
    loud = _fake_installed_program("Loud App")
    calls = []
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: calls.append(p) or (True, ""))
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_no", [silent, loud], dry_run=False)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: shown.append(text) or QMessageBox.No)

    _panel_checkbox(card, "Silent App").setChecked(True)
    _panel_checkbox(card, "Loud App").setChecked(True)
    _primary_button(card).click()

    assert calls == []
    assert len(shown) == 1
    # The dialog says which uninstall runs silently (no uninstaller window).
    marker = window._t("uninstaller_confirm_silent_marker")
    lines = shown[0].splitlines()
    assert any("Silent App" in line and marker in line for line in lines)
    assert any("Loud App" in line and marker not in line for line in lines)
    log_path = audit_log_path(tmp_path, "run_uninst_no")
    declined = _system_events(log_path, "risk_declined")
    assert sorted(e["subject"] for e in declined) == ["_uninstaller/Loud App", "_uninstaller/Silent App"]
    assert all(
        e["decision"] == "declined" and e["warned"] is True and e["warning_text"] == shown[0] and e["risk"] == "DESTRUCTIVE"
        for e in declined
    )
    assert not [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]


def test_uninstaller_confirmed_run_logs_each_program_as_warned_and_irreversible(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller
    from portablefix.gui.main_window import _thread_running

    from portablefix import restore_point

    # G01: the real run makes a restore point first - never a real one here.
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    program = _fake_installed_program("Real App", plain="realapp-uninst.exe")
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_yes", [program], dry_run=False)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)

    _panel_checkbox(card, "Real App").setChecked(True)
    button = _primary_button(card)
    button.click()

    log_path = audit_log_path(tmp_path, "run_uninst_yes")

    # Idle again. Not the primary button: with nothing left ticked it stays disabled.
    idle = _tool_page(card).select_shown_button

    def uninstall_logged() -> bool:
        return idle.isEnabled() and any(e["module_id"] == "_uninstaller" for e in _audit_entries(log_path))

    qtbot.waitUntil(uninstall_logged, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    entries = [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["action_id"] == "Real App"
    assert entry["command"] == "realapp-uninst.exe"
    assert entry["exit_code"] == 0
    assert entry["warned"] is True and entry["warning_text"] == shown[0]
    assert entry["dry_run"] is False and entry["risk"] == "DESTRUCTIVE"
    undo_text = (tmp_path / "Backups" / "run_uninst_yes" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "NOT reversible" in undo_text and "Real App" in undo_text


def test_uninstaller_per_user_entry_is_marked_and_needs_its_own_confirmation(qtbot, tmp_path, monkeypatch):
    # K2: an entry from the client's hive (HKEY_USERS\<sid>) may have been
    # planted by any of their processes and would run elevated.
    import dataclasses

    from portablefix import uninstaller

    entry = dataclasses.replace(
        _fake_installed_program("Client App", quiet="C:\\Users\\c\\AppData\\client-uninst.exe /S"),
        registry_hive=uninstaller.winreg.HKEY_USERS,
        registry_path=r"S-1-5-21-1-2-3-1002\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Client App",
    )
    monkeypatch.setattr(uninstaller, "uninstall_program", _refuse_runner("uninstall_program"))
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_user", [entry], dry_run=False)
    checkbox = _panel_checkbox(card, "Client App")
    assert window._t("uninstaller_user_entry_marker") in checkbox.text()
    shown = []

    def answer(parent, title, text, buttons, default):
        shown.append((text, default))
        # Yes to the batch dialog, No to the per-entry one.
        return QMessageBox.Yes if len(shown) == 1 else QMessageBox.No

    monkeypatch.setattr(QMessageBox, "warning", answer)
    checkbox.setChecked(True)
    _primary_button(card).click()

    assert len(shown) == 2
    text, default = shown[1]
    # The exact command, even though it is in the silent queue; default No.
    assert "C:\\Users\\c\\AppData\\client-uninst.exe /S" in text and default == QMessageBox.No
    declined = _system_events(audit_log_path(tmp_path, "run_uninst_user"), "risk_declined")
    assert [(e["subject"], e["warning_text"]) for e in declined] == [("_uninstaller/Client App", text)]


def test_uninstaller_dry_run_names_a_refused_per_user_entry(qtbot, tmp_path, monkeypatch):
    import dataclasses

    from portablefix import uninstaller

    entry = dataclasses.replace(
        _fake_installed_program("Planted", quiet="cmd.exe /c whoami"),
        registry_hive=uninstaller.winreg.HKEY_USERS, registry_path=r"S-1-5-21-1-2-3-1002\SOFTWARE\Planted",
    )
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_uninst_planted", [entry], dry_run=True)
    _panel_checkbox(card, "Planted").setChecked(True)
    _primary_button(card).click()
    assert f"[DRY-RUN] Planted: {window._t('uninstaller_user_entry_refused')}" in _panel_console_text(card)


def test_uninstaller_dialogs_render_registry_text_as_plain_text(qtbot, monkeypatch):
    # K2: names and commands come from a registry a client process can
    # write - "<a href=...>" must show as text, never as a link.
    from portablefix.gui import mw_uninstaller

    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append(
        (box.textFormat(), box.text(), box.defaultButton() == box.button(QMessageBox.No))
    ) or QMessageBox.No)
    text = "<b>App</b>\n<a href='x'>run</a>"
    assert mw_uninstaller._plain_box(None, QMessageBox.Warning, "t", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.No
    assert seen == [(Qt.PlainText, text, True)]


def test_uninstall_without_admin_is_refused_before_any_confirmation(qtbot, tmp_path, monkeypatch):
    # A real uninstall (and the restore point it makes first) needs admin -
    # this panel runs outside the batch queue's preflight, so it must check
    # is_admin itself instead of failing confusingly further down.
    from portablefix import restore_point, uninstaller

    monkeypatch.setattr(restore_point, "create_restore_point", _refuse_runner("create_restore_point"))
    monkeypatch.setattr(uninstaller, "uninstall_program", _refuse_runner("uninstall_program"))
    monkeypatch.setattr(QMessageBox, "warning", _refuse_runner("QMessageBox.warning"))
    program = _fake_installed_program("Real App", plain="realapp-uninst.exe")
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_uninst_noadmin", [program], dry_run=False, is_admin=False,
    )

    _panel_checkbox(card, "Real App").setChecked(True)
    _primary_button(card).click()

    assert window._t("panel_needs_admin") in _panel_console_text(card)
    assert _audit_entries(audit_log_path(tmp_path, "run_uninst_noadmin")) == []


def test_orphan_cleanup_dry_run_starts_unchecked_and_deletes_nothing(qtbot, tmp_path, monkeypatch):

    from portablefix import uninstaller

    program = _fake_installed_program("Some App", quiet="someapp.exe /S")
    # Same DisplayName in HKLM and WOW6432Node: the rows must be keyed by
    # registry location (the dataclass itself is unhashable - TypeError).
    orphans = [
        _fake_installed_program("Old Tool", location=r"C:\Gone\OldTool"),
        _fake_installed_program(
            "Old Tool", location=r"C:\Gone\OldTool",
            registry_path=r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Old Tool",
        ),
    ]
    removed, backed_up = [], []
    monkeypatch.setattr(uninstaller, "remove_registry_key", lambda *a: removed.append(a) or True)
    monkeypatch.setattr(uninstaller, "backup_registry_key", lambda *a, **k: backed_up.append(a) or True)
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_orphan_dry", [program], dry_run=True, orphans=orphans,
    )

    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()

    orphan_boxes = [cb for cb in _panel_rows(card) if cb.text() == "Old Tool"]
    assert len(orphan_boxes) == 2
    assert not any(cb.isChecked() for cb in orphan_boxes)
    clean_button = _panel_button(card, window._t("uninstaller_clean_leftovers_button"))
    log_path = audit_log_path(tmp_path, "run_orphan_dry")

    clean_button.click()  # nothing ticked - nothing happens
    assert not [e for e in _audit_entries(log_path) if e["action_id"].startswith("orphan_cleanup:")]

    orphan_boxes[0].setChecked(True)
    clean_button.click()

    assert removed == [] and backed_up == []
    assert "[DRY-RUN] reg delete" in _panel_console_text(card)
    entries = [e for e in _audit_entries(log_path) if e["action_id"] == "orphan_cleanup:Old Tool"]
    assert len(entries) == 1
    assert entries[0]["module_id"] == "_uninstaller" and entries[0]["dry_run"] is True


def test_orphan_tooltip_with_a_planted_install_location_is_shown_as_text(qtbot, tmp_path, monkeypatch):
    # InstallLocation is registry text any process of the client could write.
    planted = "C:\\Gone\\<img src='file://evil/x.png'>"
    orphan = _fake_installed_program("Old Tool", location=planted)
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_orphan_tip", [_fake_installed_program("Some App")], dry_run=True,
        orphans=[orphan],
    )
    # The leftovers are listed after a run (here a preview: nothing changes).
    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()
    [box] = [cb for cb in _panel_rows(card) if cb.text() == "Old Tool"]
    assert "<img" not in box.toolTip() and "&lt;img" in box.toolTip()
    # A screen reader gets the text as it is.
    assert box.accessibleDescription().startswith(planted + "\n")


def test_orphan_cleanup_deletes_only_entries_whose_registry_backup_succeeded(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, uninstaller

    # G01: the real cleanup makes a restore point first - never a real one here.
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    program = _fake_installed_program("Some App", quiet="someapp.exe /S")
    orphans = [
        _fake_installed_program("Tool Unbackupable", location=r"C:\Gone\A"),
        _fake_installed_program("Tool Backed Up", location=r"C:\Gone\B"),
    ]
    removed = []

    def fake_backup(hive, path, dest_file):
        if "Unbackupable" in path:
            return False
        Path(dest_file).parent.mkdir(parents=True, exist_ok=True)
        Path(dest_file).write_text("REGEDIT", encoding="utf-8")
        return True

    monkeypatch.setattr(backup_acl, "secured_backup_dir", lambda: tmp_path / "Secured")
    monkeypatch.setattr(uninstaller, "backup_registry_key", fake_backup)
    monkeypatch.setattr(uninstaller, "remove_registry_key", lambda hive, path: removed.append(path) or True)
    # Reach the leftover panel through a DRY-RUN preview, then switch
    # DRY-RUN off like the technician would before cleaning for real.
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_orphan_real", [program], dry_run=True, orphans=orphans,
    )
    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()
    window.mode_live_button.click()
    assert window.settings.dry_run is False
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)
    _panel_checkbox(card, "Tool Unbackupable").setChecked(True)
    _panel_checkbox(card, "Tool Backed Up").setChecked(True)

    _panel_button(card, window._t("uninstaller_clean_leftovers_button")).click()

    # The deletes run once the restore point is settled (asynchronously).
    qtbot.waitUntil(lambda: removed == [orphans[1].registry_path], timeout=10000)
    assert len(shown) == 1 and "Tool Unbackupable" in shown[0] and "Tool Backed Up" in shown[0]
    assert removed == [orphans[1].registry_path]
    backup_file = tmp_path / "Secured" / "run_orphan_real" / "uninstall_Tool_Backed_Up.reg"
    assert backup_file.is_file()
    assert window._t("uninstaller_orphan_backup_failed").format(name="Tool Unbackupable") in _panel_console_text(card)
    entries = {
        e["action_id"]: e for e in _audit_entries(audit_log_path(tmp_path, "run_orphan_real"))
        if e["action_id"].startswith("orphan_cleanup:") and e["dry_run"] is False
    }
    assert entries["orphan_cleanup:Tool Unbackupable"]["exit_code"] == 1
    assert entries["orphan_cleanup:Tool Backed Up"]["exit_code"] == 0
    assert str(backup_file) in entries["orphan_cleanup:Tool Backed Up"]["output"]
    assert all(e["warned"] is True and e["warning_text"] == shown[0] for e in entries.values())
    # The backup makes the deletion reversible - undo.ps1 re-imports it.
    undo_text = (tmp_path / "Backups" / "run_orphan_real" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert f"reg import '{backup_file}'" in undo_text


def test_orphan_cleanup_without_admin_is_refused_before_any_confirmation(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, uninstaller

    monkeypatch.setattr(restore_point, "create_restore_point", _refuse_runner("create_restore_point"))
    monkeypatch.setattr(uninstaller, "remove_registry_key", _refuse_runner("remove_registry_key"))
    program = _fake_installed_program("Some App", quiet="someapp.exe /S")
    orphan = _fake_installed_program("Tool Gone", location=r"C:\Gone\A")
    # Reach the leftover panel through a DRY-RUN preview (as a real
    # technician would), then switch DRY-RUN off before the refused click.
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_orphan_noadmin", [program], dry_run=True, orphans=[orphan], is_admin=False,
    )
    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()
    window.mode_live_button.click()
    monkeypatch.setattr(QMessageBox, "warning", _refuse_runner("QMessageBox.warning"))
    _panel_checkbox(card, "Tool Gone").setChecked(True)

    _panel_button(card, window._t("uninstaller_clean_leftovers_button")).click()

    assert window._t("panel_needs_admin") in _panel_console_text(card)
    assert [
        e for e in _audit_entries(audit_log_path(tmp_path, "run_orphan_noadmin")) if e["action_id"].startswith("orphan_cleanup:")
    ] == []


def _winget_window(qtbot, tmp_path, monkeypatch, run_id, dry_run, package, is_admin=True, **settings):

    from portablefix import winget_updates
    from portablefix.models import ModuleCategory

    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [package])
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=dry_run, **settings),
        is_admin=is_admin, run_id=run_id,
    )
    qtbot.addWidget(window)
    card = window._category_groups[ModuleCategory.WINGET]

    def package_row():
        return next((cb for cb in _panel_rows(card) if cb.toolTip() == package.id), None)

    qtbot.waitUntil(lambda: package_row() is not None, timeout=10000)
    return window, card, package_row()


def _wait_winget_scan_shown(qtbot, window, card):
    """Refresh is off from a scan's start until its result is in the list. The
    scan's thread is over earlier, with the result still queued: a Refresh
    click then does nothing, and rows read then are about to be rebuilt."""
    qtbot.waitUntil(_panel_button(card, window._t("winget_refresh_button")).isEnabled, timeout=10000)


def _fake_outdated_package():
    from portablefix import winget_updates

    return winget_updates.OutdatedPackage(
        name="Fake Editor", id="Fake.Editor", installed_version="1.0", available_version="2.0", source="winget",
    )


def test_winget_export_to_an_unwritable_path_shows_a_warning_not_a_traceback(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QLabel

    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_export_fail", True, _fake_outdated_package())
    missing = tmp_path / "no_such_dir" / "list.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(missing), ""))

    _panel_button(card, window._t("winget_export_button")).click()

    label = next(lb for lb in card.findChildren(QLabel) if lb.text() == window._t("winget_export_failed"))
    assert label.property("state") == "warn" and label.toolTip()


def test_winget_update_dry_run_starts_no_runner_and_logs_each_package(qtbot, tmp_path, monkeypatch):
    from portablefix import winget_updates

    updated = []
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: updated.append(p) or (True, "", 0))
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_dry", True, _fake_outdated_package())

    row.setChecked(True)
    _primary_button(card).click()

    assert updated == [] and window._winget_update_runner is None
    assert "[DRY-RUN] winget upgrade --id Fake.Editor" in _panel_console_text(card)
    # The console starts folded: the preview must unfold it, not write into a hidden panel.
    assert window._console_collapsed is False
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_winget_dry")) if e["module_id"] == "_winget"]
    assert len(entries) == 1
    assert entries[0]["action_id"] == "Fake.Editor" and entries[0]["dry_run"] is True
    assert entries[0]["command"].startswith("winget upgrade --id Fake.Editor")


def test_winget_update_declined_confirmation_starts_no_runner_and_logs_the_decline(qtbot, tmp_path, monkeypatch):
    from portablefix import winget_updates

    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_no", False, _fake_outdated_package())
    shown = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a: shown.append(text) or QMessageBox.No)

    row.setChecked(True)
    _primary_button(card).click()

    assert len(shown) == 1 and "Fake Editor" in shown[0]
    assert window._winget_update_runner is None
    declined = _system_events(audit_log_path(tmp_path, "run_winget_no"), "risk_declined")
    assert [e["subject"] for e in declined] == ["_winget/Fake.Editor"]
    assert declined[0]["decision"] == "declined" and declined[0]["warning_text"] == shown[0]


def test_winget_update_confirmed_logs_each_package_result(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, winget_updates
    from portablefix.gui.main_window import _thread_running

    # G01: the real update makes a restore point first - never a real one here.
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))

    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: (True, "Successfully installed", 0))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_yes", False, _fake_outdated_package())
    shown = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)

    row.setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_winget_yes")
    qtbot.waitUntil(lambda: any(e["module_id"] == "_winget" for e in _audit_entries(log_path)), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    entries = [e for e in _audit_entries(log_path) if e["module_id"] == "_winget"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["action_id"] == "Fake.Editor" and entry["exit_code"] == 0 and entry["dry_run"] is False
    assert entry["warned"] is True and entry["warning_text"] == shown[0]
    assert entry["output"] == "Successfully installed"
    undo_text = (tmp_path / "Backups" / "run_winget_yes" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "NOT reversible" in undo_text and "Fake.Editor" in undo_text
    # Exit 0 but winget still reads the old version: the row must say so.
    _wait_winget_scan_shown(qtbot, window, card)
    qtbot.waitUntil(lambda: any(
        cb.toolTip() == "Fake.Editor" and cb.text().endswith(window._t("winget_row_still_old"))
        for cb in _panel_rows(card)
    ), timeout=10000)


def test_winget_update_run_survives_a_failed_package_and_says_how_it_ended(qtbot, tmp_path, monkeypatch):
    # The maintainer's run: 10 packages, 7 failed, the last output line was
    # one installer's "exit code: 1" - then a rescan silently rebuilt the
    # same list with nothing checked, which read as a queue that had hung.
    from PySide6.QtWidgets import QPushButton

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    failing = _fake_outdated_package()
    unknown = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="Unknown", available_version="2.0", source="winget",
    )
    results = {
        "Fake.Editor": (False, "No applicable upgrade found.", 0x8A15002B),
        "Fake.Launcher": (True, "Successfully installed", 0),
    }
    attempted = []
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: attempted.append(p.id) or results[p.id])
    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_mixed", False, failing)
    # winget keeps offering both afterwards: one failed, the other has no readable installed version.
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [failing, unknown])

    def rows():
        return {cb.toolTip(): cb for cb in _panel_rows(card) if cb.toolTip() in results}

    _panel_button(card, window._t("winget_refresh_button")).click()
    qtbot.waitUntil(lambda: len(rows()) == 2, timeout=10000)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    for checkbox in rows().values():
        checkbox.setChecked(True)
    update_btn = _primary_button(card)
    update_btn.click()

    qtbot.waitUntil(lambda: len(attempted) == 2, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    summary = window._t("winget_update_summary").format(ok=1, failed=1)
    qtbot.waitUntil(lambda: summary in _panel_console_text(card), timeout=10000)
    _wait_winget_scan_shown(qtbot, window, card)

    assert attempted == ["Fake.Editor", "Fake.Launcher"]
    console_text = _panel_console_text(card)
    assert window._t("winget_fail_not_applicable") in console_text and "0x8A15002B" in console_text
    assert window._t("winget_unknown_hidden").format(count=1) in console_text
    assert window.settings.winget_updated_unknown == {"Fake.Launcher": "2.0"}
    # The launcher's installed version is "Unknown": winget lists it again,
    # but it was just installed, so the row stays hidden.
    after = rows()
    assert list(after) == ["Fake.Editor"]
    assert after["Fake.Editor"].text().endswith(window._t("winget_row_failed"))
    # The manual-update button outlives the rescan, for the failed package only
    # (waited for: the pre-rescan row and its button go through deleteLater).
    qtbot.waitUntil(lambda: len([
        b for b in card.findChildren(QPushButton) if b.text() == window._t("winget_manual_update_button")
    ]) == 1, timeout=10000)
    # Nothing is checked after the rescan, so Update is off - but selecting re-arms it.
    assert not update_btn.isEnabled()
    after["Fake.Editor"].setChecked(True)
    assert update_btn.isEnabled()
    codes = {e["action_id"]: e["exit_code"] for e in _audit_entries(audit_log_path(tmp_path, "run_winget_mixed"))
             if e["module_id"] == "_winget"}
    assert codes == {"Fake.Editor": 0x8A15002B, "Fake.Launcher": 0}


def test_winget_unknown_version_package_stays_hidden_until_a_newer_version_is_offered(qtbot, tmp_path, monkeypatch):
    # Battle.net / FiveM: installed fine, but winget cannot read the installed
    # version and offered the same update again on every scan.

    from portablefix import winget_updates
    from portablefix.settings import load_settings

    _stub_restore_point(monkeypatch)
    unknown = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="Unknown", available_version="2.0", source="winget",
    )
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: (True, "Successfully installed", 0))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_unknown", False, unknown)

    def rows():
        return [cb for cb in _panel_rows(card) if cb.toolTip() == "Fake.Launcher"]

    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    row.setChecked(True)
    _primary_button(card).click()
    summary = window._t("winget_update_summary").format(ok=1, failed=0)
    qtbot.waitUntil(lambda: summary in _panel_console_text(card), timeout=10000)
    _wait_winget_scan_shown(qtbot, window, card)
    assert not rows()
    assert window._t("winget_unknown_hidden").format(count=1) in _panel_console_text(card)
    assert load_settings(tmp_path).winget_updated_unknown == {"Fake.Launcher": "2.0"}
    assert window.settings.winget_ignored_ids == []

    # A refresh that offers the same version keeps it hidden; a newer one shows it.
    _panel_button(card, window._t("winget_refresh_button")).click()
    _wait_winget_scan_shown(qtbot, window, card)
    assert not rows()
    newer = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="Unknown", available_version="3.0", source="winget",
    )
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [newer])
    _panel_button(card, window._t("winget_refresh_button")).click()
    qtbot.waitUntil(lambda: bool(rows()), timeout=10000)
    assert "3.0" in rows()[0].text()


def test_winget_refresh_comes_back_when_the_rescan_ends_before_the_update_thread(qtbot, tmp_path, monkeypatch):
    # The update thread is still winding down when the rescan's result arrives:
    # Refresh and the tabs then stayed off.
    import threading

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    release = threading.Event()

    class _SlowToEnd(winget_updates.WingetUpdateRunner):
        def run(self):
            super().run()
            release.wait(30)

    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _SlowToEnd)
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: (True, "Successfully installed", 0))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_slow_end", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    row.setChecked(True)
    try:
        _primary_button(card).click()
        summary = window._t("winget_update_summary").format(ok=1, failed=0)
        qtbot.waitUntil(lambda: summary in _panel_console_text(card), timeout=10000)
        _wait_winget_scan_shown(qtbot, window, card)
        assert _tool_page(card).tabs.isEnabled()
        assert _thread_running(window._winget_update_runner)
    finally:
        release.set()
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)


def test_winget_failed_unknown_version_package_is_not_hidden(qtbot, tmp_path, monkeypatch):

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    unknown = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="Unknown", available_version="2.0", source="winget",
    )
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: (False, "installer failed", 1603))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_unknown_fail", False, unknown)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    row.setChecked(True)
    _primary_button(card).click()
    summary = window._t("winget_update_summary").format(ok=0, failed=1)
    qtbot.waitUntil(lambda: summary in _panel_console_text(card), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    qtbot.waitUntil(
        lambda: any(cb.toolTip() == "Fake.Launcher" and cb.text().endswith(window._t("winget_row_failed")) for cb in _panel_rows(card)),
        timeout=10000,
    )
    assert window.settings.winget_updated_unknown == {}


def test_winget_update_without_admin_is_refused_before_any_confirmation(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, winget_updates

    monkeypatch.setattr(restore_point, "create_restore_point", _refuse_runner("create_restore_point"))
    monkeypatch.setattr(winget_updates, "update_package", _refuse_runner("update_package"))
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    monkeypatch.setattr(QMessageBox, "question", _refuse_runner("QMessageBox.question"))
    window, card, row = _winget_window(
        qtbot, tmp_path, monkeypatch, "run_winget_noadmin", False, _fake_outdated_package(), is_admin=False,
    )

    row.setChecked(True)
    _primary_button(card).click()

    assert window._t("panel_needs_admin") in _panel_console_text(card)
    assert window._winget_update_runner is None
    assert [e for e in _audit_entries(audit_log_path(tmp_path, "run_winget_noadmin")) if e["module_id"] == "_winget"] == []


def _winget_failed_window(qtbot, tmp_path, monkeypatch, run_id, error, ignored_ids=()):
    from PySide6.QtWidgets import QLabel

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running
    from portablefix.models import ModuleCategory

    def failing_scan(**_):
        raise error

    monkeypatch.setattr(winget_updates, "list_outdated_packages", failing_scan)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir,
        settings=Settings(language="en", dry_run=True, winget_ignored_ids=list(ignored_ids)),
        is_admin=True, run_id=run_id,
    )
    qtbot.addWidget(window)
    card = window._category_groups[ModuleCategory.WINGET]
    banner = next(label for label in card.findChildren(QLabel) if label.objectName() == "wingetBanner")
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    qtbot.waitUntil(lambda: banner.text() != window._t("winget_scanning"), timeout=10000)
    return window, card, banner


def test_winget_panel_says_winget_is_missing_instead_of_no_updates(qtbot, tmp_path, monkeypatch):
    # A PC without App Installer used to show "No winget updates found." -
    # a false all-clear that ended up in the technician's handover.
    from portablefix.winget_updates import WingetScanError

    window, card, banner = _winget_failed_window(
        qtbot, tmp_path, monkeypatch, "run_winget_missing", WingetScanError("unavailable", "not_found"),
    )
    assert banner.text() == window._t("winget_unavailable_not_found")
    assert banner.property("state") == "warn"
    assert window._t("winget_no_updates") not in banner.text()
    # Refresh stays reachable to re-check once App Installer is fixed.
    assert _panel_button(card, window._t("winget_refresh_button")).isVisibleTo(card)


def test_winget_panel_shows_a_failed_scan_with_its_hex_exit_code(qtbot, tmp_path, monkeypatch):
    from portablefix.winget_updates import WingetScanError

    error = WingetScanError("error", "sources", exit_code=0x8A15004B, detail="Zlyhanie pri otváraní zdrojov.")
    window, card, banner = _winget_failed_window(qtbot, tmp_path, monkeypatch, "run_winget_failed", error)
    assert "0x8A15004B" in banner.text()
    assert window._t("winget_scan_hint_sources") in banner.text()
    assert banner.toolTip() == "Zlyhanie pri otváraní zdrojov."


def test_winget_panel_keeps_rows_listed_before_a_failure(qtbot, tmp_path, monkeypatch):

    from portablefix.winget_updates import WingetScanError

    error = WingetScanError("error", "failed", exit_code=0x8A150001, packages=[_fake_outdated_package()])
    window, card, banner = _winget_failed_window(qtbot, tmp_path, monkeypatch, "run_winget_partial", error)
    assert any(cb.toolTip() == "Fake.Editor" for cb in _panel_rows(card))
    assert "0x8A150001" in banner.text() and window._t("winget_scan_partial") in banner.text()


def test_winget_panel_does_not_point_at_a_list_it_hides(qtbot, tmp_path, monkeypatch):
    # Every partial row is ignored, so no list is shown - the banner must
    # not refer to "the list below".
    from portablefix.winget_updates import WingetScanError

    error = WingetScanError("error", "failed", exit_code=0x8A150001, packages=[_fake_outdated_package()])
    window, card, banner = _winget_failed_window(
        qtbot, tmp_path, monkeypatch, "run_winget_partial_ignored", error, ignored_ids=["Fake.Editor"],
    )
    assert "0x8A150001" in banner.text()
    assert window._t("winget_scan_partial") not in banner.text()


def test_winget_panel_says_which_rows_were_unreadable(qtbot, tmp_path, monkeypatch):

    from portablefix.winget_updates import WingetScanError

    error = WingetScanError("error", "unparsed", packages=[_fake_outdated_package()])
    window, card, banner = _winget_failed_window(qtbot, tmp_path, monkeypatch, "run_winget_unreadable_rows", error)
    assert any(cb.toolTip() == "Fake.Editor" for cb in _panel_rows(card))
    assert banner.text().startswith(window._t("winget_scan_unparsed_rows"))
    assert window._t("winget_scan_unparsed") not in banner.text()


def test_panel_confirmation_list_is_capped(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_confirm_cap")
    qtbot.addWidget(window)

    text = window._panel_confirm_list([f"Program {i}" for i in range(25)])

    lines = text.splitlines()
    assert len(lines) == 21
    assert lines[0] == "• Program 0" and lines[19] == "• Program 19"
    assert lines[20] == window._t("uninstaller_and_more").format(count=5)
    assert window._panel_confirm_list(["Only one"]) == "• Only one"


SLOW_AND_QUICK_ACTIONS_YAML = """
module_id: m01_diagnostics
actions:
  - id: slow_one
    label_sk: "Pomalá"
    label_en: "Slow one"
    risk: SAFE
    command: "Start-Sleep -Seconds 2; Write-Output 'slow-done'"
  - id: quick_one
    label_sk: "Rýchla"
    label_en: "Quick one"
    risk: SAFE
    command: "Write-Output 'quick-done'"
"""


def _checked_ids(window) -> set[str]:
    return {aid for aid, cb in window._action_checkboxes.items() if cb.isChecked()}


def test_dashboard_analyze_is_ignored_and_disabled_mid_batch(qtbot, tmp_path, monkeypatch):
    # Analyze applies a preset and starts a batch. Mid-batch it used to stay
    # clickable: it wiped the checkbox selection, overwrote the running
    # _queue and started a second ActionRunner next to the first one.
    import threading

    from portablefix import report
    from portablefix.gui.main_window import PRESETS

    monkeypatch.setitem(PRESETS, "full_diagnostic", ["quick_one"])
    release_report = threading.Event()
    real_generate_report = report.generate_report

    def gated_generate_report(*args, **kwargs):
        release_report.wait(10)
        return real_generate_report(*args, **kwargs)

    monkeypatch.setattr(report, "generate_report", gated_generate_report)
    base_dir = _make_base_dir(tmp_path, SLOW_AND_QUICK_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_analyze_mid_batch")
    qtbot.addWidget(window)
    assert window.dashboard_analyze_button.isEnabled() is True
    window._action_checkboxes["slow_one"].setChecked(True)

    window.run_selected_actions()
    assert window._batch_active is True
    runner = window._runner
    assert runner is not None
    queue = list(window._queue)
    checked = _checked_ids(window)
    assert window.dashboard_analyze_button.isEnabled() is False

    window._run_dashboard_analysis()
    window.dashboard_analyze_button.click()

    assert window._runner is runner
    assert window._queue == queue
    assert _checked_ids(window) == checked

    # Still locked after the batch while its report is being written...
    qtbot.waitUntil(lambda: not window._batch_active, timeout=BATCH_TIMEOUT_MS)
    assert window._report_runner is not None
    assert window.dashboard_analyze_button.isEnabled() is False
    release_report.set()
    _wait_batch_idle(qtbot, window)
    # ...and unlocked once it is written (Run itself stays neutral: the batch
    # cleared the selection).
    assert window.dashboard_analyze_button.isEnabled() is True
    assert not window._batch_start_blocked()
    assert "slow-done" in window.console.toPlainText()
    assert "quick-done" not in window.console.toPlainText()


def test_analyze_button_disabled_after_language_toggle_mid_report(qtbot, tmp_path):
    # A toggle mid-batch does nothing at all (test_language_toggle_mid_batch_does_nothing);
    # while the batch's report is still written it rebuilds, and the fresh
    # dashboard must not hand back an enabled Analyze button.
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_analyze_toggle_mid_batch")
    qtbot.addWidget(window)
    window._report_runner = object()
    _toggle_language(qtbot, window)
    assert window.dashboard_analyze_button.isEnabled() is False

    window._report_runner = None
    _toggle_language(qtbot, window)
    assert window.dashboard_analyze_button.isEnabled() is True


def test_analyze_button_unlocks_when_update_download_spanning_a_language_toggle_ends(qtbot, tmp_path):
    # The language button stays usable during an update download, and the
    # rebuilt dashboard locks Analyze for it - the download's end must
    # unlock it again, or it stays dead until some later batch finishes.
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_analyze_toggle_mid_dl")
    qtbot.addWidget(window)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))
    window._update_in_progress = True
    window.update_button.setEnabled(False)
    window.update_dismiss_button.setEnabled(False)

    _toggle_language(qtbot, window)
    assert window.dashboard_analyze_button.isEnabled() is False

    window._on_update_download_finished(None, "network down")
    assert window.dashboard_analyze_button.isEnabled() is True


def test_cancel_then_analyze_during_restore_point_does_not_uncancel(qtbot, tmp_path, monkeypatch):
    # Cancel clicked while Checkpoint-Computer runs, then Analyze (or any
    # other path into run_selected_actions): the re-entry used to reset
    # _cancel_requested, so the restore point's result then dispatched the
    # DESTRUCTIVE action the technician had just cancelled.
    import time

    from portablefix import restore_point
    from portablefix.gui.main_window import PRESETS

    def slow_create_restore_point(description):
        time.sleep(0.4)
        return True, ""

    monkeypatch.setattr(restore_point, "create_restore_point", slow_create_restore_point)
    monkeypatch.setitem(PRESETS, "full_diagnostic", ["risky_thing"])
    dispatched = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: dispatched.append(a) or QMessageBox.Yes))
    reviews = _answer_review(monkeypatch)  # G12: the first batch is confirmed on the review screen
    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False), is_admin=True, run_id="run_cancel_analyze_rp")
    qtbot.addWidget(window)
    window._action_checkboxes["risky_thing"].setChecked(True)

    window.run_selected_actions()
    rp_runner = window._pending_restore_point_runner
    assert rp_runner is not None
    window._on_cancel_clicked()
    assert window._batch_active is True
    assert window._cancel_requested is True

    window.run_selected_actions()
    window._run_dashboard_analysis()

    assert window._cancel_requested is True
    assert window._queue == []
    assert window._pending_restore_point_runner is rp_runner
    _wait_batch_idle(qtbot, window)
    assert dispatched == []
    assert len(reviews) == 1  # the blocked re-entries never reached the review
    assert "destructive-ran" not in window.console.toPlainText()
    assert "risky_thing" not in _executed_action_ids(audit_log_path(base_dir, "run_cancel_analyze_rp"))


def _write_module_with_excluded_risk_actions(base_dir):
    module_dir = base_dir / "Modules" / "m08_security"
    module_dir.mkdir(parents=True)
    actions = [
        ("safe_normal", "SAFE", False),
        ("safe_excluded", "SAFE", True),
        ("mod_normal", "MODERATE", False),
        ("mod_excluded", "MODERATE", True),
        ("reboot_normal", "REQUIRES_REBOOT", False),
        ("reboot_excluded", "REQUIRES_REBOOT", True),
    ]
    lines = ["module_id: m08_security", "category: SECURITY", "actions:"]
    for action_id, risk, excluded in actions:
        lines += [
            f"  - id: {action_id}",
            "    label_sk: \"Akcia\"",
            f"    label_en: \"{action_id}\"",
            f"    risk: {risk}",
            "    command: \"Write-Output 'x'\"",
        ]
        if excluded:
            lines.append("    exclude_from_select_all: true")
    (module_dir / "actions.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return base_dir


def test_global_risk_buttons_skip_excluded_actions(qtbot, tmp_path):
    # "Select MODERATE only" used to sweep in hard_disable_rdp,
    # drv_restore_backup, backup_restore_latest and crash_dumps, and
    # "REQUIRES_REBOOT only" hard_lsa_protection_enable - the opt-out
    # applied to "select all" alone.
    from portablefix.models import ModuleCategory

    base_dir = _write_module_with_excluded_risk_actions(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_risk_excl")
    qtbot.addWidget(window)

    window.global_select_moderate_button.trigger()
    assert _checked_ids(window) == {"mod_normal"}

    window.global_select_reboot_button.trigger()
    assert _checked_ids(window) == {"reboot_normal"}

    window.global_select_safe_button.trigger()
    assert _checked_ids(window) == {"safe_normal"}

    window.global_select_none_button.trigger()
    _page_select(window, ModuleCategory.SECURITY, "safe")
    assert _checked_ids(window) == {"safe_normal"}

    # Deliberate selection still works.
    window._action_checkboxes["mod_excluded"].setChecked(True)
    window._action_checkboxes["reboot_excluded"].setChecked(True)
    assert _checked_ids(window) == {"safe_normal", "mod_excluded", "reboot_excluded"}


def test_custom_preset_restores_excluded_action(qtbot, tmp_path, monkeypatch):
    # A custom preset is saved from boxes checked by hand, opt-out actions
    # included - applying it used to go through the "select all" path,
    # which silently dropped exactly those.
    from portablefix.gui.main_window import PRESETS

    _write_module_with_excluded_action(tmp_path, "m10_drivers", "DRIVER_UPDATES", "drv_safe", "drv_restore_backup")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True, run_id="run_custom_excl")
    qtbot.addWidget(window)
    saved = ["drv_safe", "drv_restore_backup"]
    assert window._save_custom_preset("Obnova ovládačov", saved) is True
    # An id that has since left the catalog is skipped, not an error.
    window.settings.custom_presets["Obnova ovládačov"].append("gone_from_catalog")
    window._apply_selection(list(window._action_checkboxes), "none")
    assert _checked_ids(window) == set()

    window._preset_buttons["custom:Obnova ovládačov"].click()

    assert _checked_ids(window) == set(saved)
    assert window._preset_buttons["custom:Obnova ovládačov"].isChecked() is True

    # Built-in presets keep the bulk path and its opt-out.
    monkeypatch.setitem(PRESETS, "_test_builtin_excl", saved)
    window._apply_preset("_test_builtin_excl")
    assert _checked_ids(window) == {"drv_safe"}


# --- In-app update: stage, confirm, guard, hand-off, close ---


def _update_window(qtbot, tmp_path, run_id, language="en", **settings):
    from portablefix.updater import UpdateInfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language=language, **settings),
        is_admin=True, run_id=run_id,
    )
    qtbot.addWidget(window)
    window.show()
    # The winget panel starts a real scan with the window; where winget
    # exists (the Windows runner) closing for the update waits for it, so
    # let it finish first instead of racing the tests' 5 s waits.
    from portablefix.gui.main_window import _thread_running

    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=90_000)
    window._on_update_check_finished(UpdateInfo(version="9.9.9", package_url="https://x", sha256_url=None, notes=""))
    return window


def test_update_handshake_ok_closes_the_window_for_the_updater(qtbot, tmp_path, monkeypatch):
    from portablefix.updater import LaunchResult

    questions = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda p, t, text, *a, **k: questions.append(text) or QMessageBox.Yes))
    calls = _patch_update_flow(monkeypatch, tmp_path, [LaunchResult(ok=True, route="direct")])
    window = _update_window(qtbot, tmp_path, "run_update_handoff")

    window.update_button.click()

    qtbot.waitUntil(lambda: not window.isVisible(), timeout=5000)
    assert window._closing_for_update is True
    assert calls["launch"] == 1
    assert len(questions) == 2 and "9.9.9" in questions[1]


def test_close_for_update_skips_the_batch_prompt(qtbot, tmp_path):
    # The updater is already waiting for this process: a "close anyway?"
    # question nobody answers would leave it to time out and give up.
    window = _update_window(qtbot, tmp_path, "run_update_close_no_prompt")
    window._closing_for_update = True
    window._batch_active = True

    # conftest turns any QMessageBox.question into a test failure.
    window.close()

    assert not window.isVisible()
    window._batch_active = False


def test_update_launch_failure_stays_open_explains_and_retries_without_a_new_download(qtbot, tmp_path, monkeypatch):
    from portablefix import i18n, updater
    from portablefix.updater import LaunchResult

    questions, warnings = [], []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda p, t, text, *a, **k: questions.append(text) or QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda p, t, text, *a, **k: warnings.append(text)))
    failure = LaunchResult(
        ok=False, reason=updater.REASON_EXITED, exit_code=1,
        detail="exit code 0x00000001: ParserError: Unexpected token", log_dir=tmp_path / "logs",
    )
    calls = _patch_update_flow(monkeypatch, tmp_path, [failure, LaunchResult(ok=True)])
    window = _update_window(qtbot, tmp_path, "run_update_launch_fail")

    window.update_button.click()
    qtbot.waitUntil(lambda: len(warnings) == 1, timeout=5000)

    assert window.isVisible() and window._closing_for_update is False
    text = warnings[0]
    assert i18n.translate("update_reason_exited", "en") in text
    assert "0x00000001" in text and "ParserError" in text
    assert str(tmp_path / "logs") in text
    assert updater.RELEASES_PAGE_URL in text
    assert window.update_banner_label.text() == i18n.translate("update_apply_failed", "en")
    assert window.update_button.isEnabled() and window.progress_bar.isVisibleTo(window) is False

    # The verified stage is reused: straight to the restart question.
    window.update_button.click()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=5000)
    assert calls["download"] == 1 and calls["stage"] == 1 and calls["launch"] == 2
    assert len(questions) == 3
    assert questions[1] == questions[2] == i18n.translate("update_confirm_restart", "en").format(version="9.9.9")


def test_update_is_staged_again_when_the_kept_stage_disappeared(qtbot, tmp_path, monkeypatch):
    import shutil as shutil_module

    from portablefix import updater
    from portablefix.updater import LaunchResult

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    failure = LaunchResult(ok=False, reason=updater.REASON_TIMEOUT, detail="no response")
    calls = _patch_update_flow(monkeypatch, tmp_path, [failure, LaunchResult(ok=True)])
    window = _update_window(qtbot, tmp_path, "run_update_stage_gone")

    window.update_button.click()
    qtbot.waitUntil(lambda: calls["launch"] == 1 and window.update_button.isEnabled(), timeout=5000)
    shutil_module.rmtree(tmp_path / "_update_stage")

    window.update_button.click()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=5000)
    assert calls["download"] == 2 and calls["stage"] == 2


def test_update_hand_off_is_refused_while_a_winget_update_runs(qtbot, tmp_path, monkeypatch):
    from portablefix import i18n

    class _BusyRunner:
        def isRunning(self):
            return True

        def request_stop(self):
            pass

        def wait(self, *args):
            return True

    warnings = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda p, t, text, *a, **k: warnings.append(text)))
    calls = _patch_update_flow(monkeypatch, tmp_path, [])
    window = _update_window(qtbot, tmp_path, "run_update_busy")
    window._winget_update_runner = _BusyRunner()

    window.update_button.click()
    qtbot.waitUntil(lambda: len(warnings) == 1, timeout=5000)

    assert i18n.translate("update_busy_winget_update", "en") in warnings[0]
    assert calls["launch"] == 0
    assert window._staged_update is not None
    assert window.update_banner_label.text() == "Version 9.9.9 is available"
    assert window.update_button.isEnabled()
    window._winget_update_runner = None


def test_long_running_tasks_names_each_kind_of_work(qtbot, tmp_path):
    window = _update_window(qtbot, tmp_path, "run_update_tasks")
    assert window._long_running_tasks() == []

    window._batch_active = True
    window._report_runner = object()
    window._speed_test_busy = True
    assert window._long_running_tasks() == [
        window._t("update_busy_batch"), window._t("update_busy_report"), window._t("update_busy_speed_test"),
    ]
    window._batch_active = False
    window._report_runner = None
    window._speed_test_busy = False


def test_long_running_tasks_names_an_uninstall_in_progress(qtbot, tmp_path):
    # An uninstaller can wait minutes for the user - the updater would give
    # up waiting for this process to exit.
    class _Running:
        def isRunning(self):
            return True

    window = _update_window(qtbot, tmp_path, "run_update_tasks_uninstall")
    window._uninstall_runner = _Running()
    try:
        assert window._long_running_tasks() == [window._t("update_busy_uninstall")]
    finally:
        window._uninstall_runner = None


def test_long_running_tasks_ignore_the_automatic_winget_scan(qtbot, tmp_path):
    # The panel starts a read-only scan with the window; on a PC with winget
    # it was still running when the technician clicked "Update" right after
    # start, and the update was refused for no reason.
    class _Running:
        def isRunning(self):
            return True

    window = _update_window(qtbot, tmp_path, "run_update_tasks_scan")
    window._winget_scan_runner = _Running()
    try:
        assert window._long_running_tasks() == []
    finally:
        window._winget_scan_runner = None


def test_closing_during_an_uninstall_waits_for_the_running_one_and_skips_the_rest(qtbot, tmp_path, monkeypatch):
    # Not waited for, the uninstall's QThread was destroyed with the window
    # and the process aborted.
    import threading

    from portablefix import uninstaller

    started = threading.Event()
    release = threading.Event()
    ran = []

    def fake_uninstall(program, *a, **k):
        ran.append(program.name)
        started.set()
        release.wait(10)
        return True, "", 0

    waits = []

    class _RecordingRunner(uninstaller.UninstallRunner):
        def wait(self, *args):
            waits.append(args)
            return super().wait(*args)

    monkeypatch.setattr(uninstaller, "uninstall_program", fake_uninstall)
    window = _update_window(qtbot, tmp_path, "run_close_mid_uninstall")
    programs = [_fake_installed_program(name, plain=f"{name}.exe") for name in ("One", "Two", "Three")]
    runner = _RecordingRunner(programs, parent=window)
    window._uninstall_runner = runner
    finished = []
    runner.finished.connect(lambda: finished.append(True))
    runner.start()
    assert started.wait(5)
    threading.Timer(0.5, release.set).start()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)

    window.close()

    # Non-blocking (GUI review A7): an interactive uninstaller has no timeout,
    # so the window stays up, says why, and closes once the runner is done -
    # it is never waited for with a cap that could destroy the live QThread.
    assert window.isVisible()
    assert window.statusBar().currentMessage() == window._t("closing_waiting_uninstall")
    assert waits == []
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10_000)
    assert finished == [True]
    assert ran == ["One"]


def test_closing_during_a_winget_update_waits_without_blocking(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import winget_updates

    release = threading.Event()
    started = threading.Event()

    def fake_update(package, *a, **k):
        started.set()
        release.wait(10)
        return True, "", 0

    monkeypatch.setattr(winget_updates, "update_package", fake_update, raising=False)
    window = _update_window(qtbot, tmp_path, "run_close_mid_winget")
    runner = winget_updates.WingetUpdateRunner([_fake_outdated_package()], parent=window)
    window._winget_update_runner = runner
    finished = []
    runner.finished.connect(lambda: finished.append(True))
    runner.start()
    qtbot.waitUntil(lambda: runner.isRunning(), timeout=5000)
    threading.Timer(0.5, release.set).start()

    window.close()

    assert window.isVisible()
    assert window.statusBar().currentMessage() == window._t("closing_waiting_winget")
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10_000)
    assert finished == [True]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows session messages")
def test_restart_manager_query_is_refused_only_while_something_runs(qtbot, tmp_path, monkeypatch):
    import ctypes
    import threading
    from ctypes import wintypes

    from PySide6.QtCore import QByteArray

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    release = threading.Event()

    def fake_update(package, *a, **k):
        release.wait(10)
        return True, "", 0

    monkeypatch.setattr(winget_updates, "update_package", fake_update, raising=False)
    window = _update_window(qtbot, tmp_path, "run_session_end")

    def ask(lparam):
        msg = wintypes.MSG(message=0x0011, lParam=lparam)
        return window.nativeEvent(QByteArray(b"windows_generic_MSG"), ctypes.addressof(msg))

    assert ask(1) == (False, 0)
    runner = winget_updates.WingetUpdateRunner([_fake_outdated_package()], parent=window)
    window._winget_update_runner = runner
    runner.start()
    qtbot.waitUntil(lambda: _thread_running(runner), timeout=5000)

    assert ask(1) == (True, 0)
    assert ask(0) == (False, 0)  # a real shutdown is not held up

    release.set()
    qtbot.waitUntil(lambda: not _thread_running(runner), timeout=10_000)


def test_closing_mid_winget_run_asks_and_records_the_packages_it_skips(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    first = _fake_outdated_package()
    second = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="1.0", available_version="2.0", source="winget",
    )
    started, release = threading.Event(), threading.Event()

    def fake_update(package, *a, **k):
        started.set()
        release.wait(20)
        return True, "", 0

    monkeypatch.setattr(winget_updates, "update_package", fake_update)
    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_close_queue", False, first)
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [first, second])
    _panel_button(card, window._t("winget_refresh_button")).click()

    def rows():
        return [cb for cb in _panel_rows(card) if cb.toolTip() in (first.id, second.id)]

    qtbot.waitUntil(lambda: len(rows()) == 2, timeout=10000)
    answers = [QMessageBox.Yes, QMessageBox.No, QMessageBox.Yes]  # update; keep running; close
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answers.pop(0))
    for checkbox in rows():
        checkbox.setChecked(True)
    _primary_button(card).click()
    qtbot.waitUntil(started.is_set, timeout=10000)
    runner = window._winget_update_runner
    window.show()

    assert not window.close()
    assert not runner._stop_requested
    assert not window.close()
    release.set()
    qtbot.waitUntil(lambda: window._closed, timeout=20000)

    assert not _thread_running(runner) and not answers
    entries = [
        json.loads(line)
        for line in audit_log_path(window.state_dir, "run_close_queue").read_text(encoding="utf-8").splitlines()
    ]
    skipped = [e for e in entries if e["action_id"] == "not_run_closing"]
    assert len(skipped) == 1 and "Fake.Launcher" in json.dumps(skipped[0])


@pytest.mark.skipif(sys.platform != "win32", reason="Restart Manager")
def test_restart_manager_cannot_close_a_window_that_refuses():
    # The real API an installer uses, against a child process of this test.
    import ctypes
    from ctypes import wintypes

    script = textwrap.dedent("""
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QWidget
        from portablefix import session_end

        class Window(QWidget):
            def nativeEvent(self, event_type, message):
                if session_end.is_restart_manager_query(event_type, message):
                    print("asked", flush=True)
                    return True, 0
                return False, 0

            def closeEvent(self, event):
                print("close", flush=True)
                event.ignore()

        app = QApplication([])
        window = Window()
        window.show()
        QTimer.singleShot(90_000, app.quit)
        QTimer.singleShot(0, lambda: print("ready", flush=True))
        app.exec()
    """)

    class UniqueProcess(ctypes.Structure):
        _fields_ = [("pid", wintypes.DWORD), ("started", wintypes.FILETIME)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    restart_manager = ctypes.WinDLL("rstrtmgr")
    child = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        cwd=Path(__file__).parents[1], env={**os.environ, "QT_QPA_PLATFORM": "windows"},
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        process = UniqueProcess(pid=child.pid)
        handle = kernel32.OpenProcess(0x1000, False, child.pid)  # QUERY_LIMITED_INFORMATION
        unused = wintypes.FILETIME()
        assert kernel32.GetProcessTimes(handle, process.started, unused, unused, unused)
        kernel32.CloseHandle(handle)
        session, key = wintypes.DWORD(), ctypes.create_unicode_buffer(33)
        assert restart_manager.RmStartSession(ctypes.byref(session), 0, key) == 0
        try:
            assert restart_manager.RmRegisterResources(session, 0, None, 1, ctypes.byref(process), 0, None) == 0
            result = restart_manager.RmShutdown(session, 0, None)
        finally:
            restart_manager.RmEndSession(session)
        alive = child.poll() is None
    finally:
        child.kill()
        output = child.communicate(timeout=30)[0]
    assert alive and result != 0, (result, output)
    assert output.split() == ["asked"], output


def test_winget_update_says_why_it_does_nothing_while_the_app_update_starts(qtbot, tmp_path, monkeypatch):
    from portablefix import winget_updates

    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_app_update", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: pytest.fail("no confirmation while the update starts"))
    window._update_phase = "launch"

    row.setChecked(True)
    _primary_button(card).click()

    assert window._winget_update_runner is None
    assert window.statusBar().currentMessage() == window._t("winget_update_blocked_by_app_update")
    window._update_phase = None


def test_closing_during_an_update_download_stops_it_cleanly(qtbot, tmp_path, monkeypatch):
    import threading
    import time

    from portablefix import updater

    started = threading.Event()

    def slow_download(info, dest, on_progress=None, should_stop=None):
        partial = dest / "PortableFix-update.zip"
        partial.write_bytes(b"partial")
        started.set()
        deadline = time.monotonic() + 20
        while not should_stop() and time.monotonic() < deadline:
            time.sleep(0.01)
        partial.unlink()
        raise updater.UpdateDownloadCancelled()

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(updater, "download_update", slow_download)
    window = _update_window(qtbot, tmp_path, "run_update_close_mid_download")

    window.update_button.click()
    assert started.wait(5)
    runner = window._update_download_runner
    download_dir = window._update_download_dir
    began = time.monotonic()

    window.close()

    # Returned because the download stopped, not because a wait ran out -
    # a still-running QThread destroyed with the window aborts the process.
    assert time.monotonic() - began < 10
    assert runner.isFinished()
    assert not download_dir.exists()
    # The queued "download finished" signal must not act on a closed window.
    qtbot.wait(100)


def test_language_toggle_during_staging_keeps_the_progress_bar_and_step_text(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import i18n, updater

    release = threading.Event()

    def slow_stage(zip_path, install_dir, should_stop=None, progress=None, version=None):
        progress(5, 10)
        release.wait(10)
        raise updater.UpdateStageError("SHA256 mismatch: App/python312.dll")

    warnings = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda p, t, text, *a, **k: warnings.append(text)))
    _patch_update_flow(monkeypatch, tmp_path, [])
    monkeypatch.setattr(updater, "stage_update", slow_stage)
    window = _update_window(qtbot, tmp_path, "run_update_toggle_stage")

    window.update_button.click()
    qtbot.waitUntil(lambda: window._update_phase == "stage" and window.progress_bar.maximum() == 10, timeout=5000)
    _toggle_language(qtbot, window)

    # The shown window shows its rebuilt widgets on the next event loop pass
    # - unless one was hidden explicitly, which is the bug this guards.
    qtbot.waitUntil(lambda: window.progress_bar.isVisibleTo(window), timeout=2000)
    assert (window.progress_bar.value(), window.progress_bar.maximum()) == (5, 10)
    assert window.update_banner_label.text() == i18n.translate("update_preparing", "sk")
    assert window.update_button.isEnabled() is False

    release.set()
    qtbot.waitUntil(lambda: len(warnings) == 1, timeout=5000)
    assert "SHA256 mismatch: App/python312.dll" in warnings[0]
    assert updater.RELEASES_PAGE_URL in warnings[0]
    assert window.update_banner_label.text() == i18n.translate("update_stage_failed", "sk")
    assert window.progress_bar.isVisibleTo(window) is False
    assert window.update_button.isEnabled() is True
    assert window._update_download_dir is None


def test_winget_auto_check_interval_is_saved_at_once(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QComboBox

    from portablefix.settings import load_settings

    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_persist", True, _fake_outdated_package())
    checkbox = next(cb for cb in _panel_rows(card) if cb.text() == window._t("winget_auto_check_label"))
    combo = next(c for c in card.findChildren(QComboBox) if c.itemData(0) == 15)

    checkbox.setChecked(True)
    combo.setCurrentIndex(2)

    assert load_settings(window.state_dir).winget_auto_check_minutes == 60


def test_job_and_summary_dialogs_delete_themselves_on_close(qtbot, tmp_path):
    from PySide6.QtCore import Qt

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_dialog_delete")
    qtbot.addWidget(window)
    window._open_job_dialog()
    window._open_forms_dialog()
    for dialog in (window._job_dialog, window._forms_dialog):
        assert dialog.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.close()


def test_winget_auto_check_skips_while_the_app_updates(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer

    from portablefix import winget_updates

    window, card, _row = _winget_window(
        qtbot, tmp_path, monkeypatch, "run_update_winget_tick", False, _fake_outdated_package(),
        winget_auto_check_minutes=15,
    )
    timers = [t for t in card.findChildren(QTimer) if t.isActive() and t.interval() == 15 * 60_000]
    assert len(timers) == 1
    started = []

    class _RecordingScan:
        def __init__(self, parent=None):
            started.append(True)
            self.scan_finished = self
            self.scan_failed = self

        def connect(self, slot):
            pass

        def start(self):
            pass

    monkeypatch.setattr(winget_updates, "WingetScanRunner", _RecordingScan)
    window._update_in_progress = True
    timers[0].timeout.emit()
    assert started == []

    window._update_in_progress = False
    window._closing_for_update = True
    timers[0].timeout.emit()
    assert started == []

    window._closing_for_update = False
    timers[0].timeout.emit()
    assert started == [True]
    window._winget_scan_runner = None


def test_dev_update_switch_runs_a_local_zip_through_the_same_flow(qtbot, tmp_path, monkeypatch):
    import hashlib

    from portablefix import updater

    source = tmp_path / "PortableFix-Portable.zip"
    source.write_bytes(b"local release")
    staged_from = []
    questions = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda p, t, text, *a, **k: questions.append(text) or QMessageBox.No))
    calls = _patch_update_flow(monkeypatch, tmp_path, [])

    def record_stage(zip_path, install_dir, should_stop=None, progress=None, version=None):
        staged_from.append(zip_path.read_bytes())
        return _fake_staged(tmp_path, version)

    monkeypatch.setattr(updater, "stage_update", record_stage)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_dev_update")
    qtbot.addWidget(window)

    window.start_local_update(source, hashlib.sha256(b"local release").hexdigest())

    qtbot.waitUntil(lambda: len(questions) == 1, timeout=5000)
    # No download question, the real copy-and-verify, then the usual
    # restart question; declining it launches nothing.
    assert staged_from == [b"local release"]
    assert "PortableFix-Portable.zip (dev)" in questions[0]
    assert source.exists()
    assert calls["download"] == 0 and calls["launch"] == 0


def test_a_late_release_check_does_not_replace_the_update_in_progress(qtbot, tmp_path):
    from portablefix.updater import UpdateInfo

    window = _update_window(qtbot, tmp_path, "run_update_late_check")
    local = window._pending_update_info
    window._update_in_progress = True

    window._on_update_check_finished(UpdateInfo(version="10.0.0", package_url="https://y", sha256_url=None, notes=""))

    assert window._pending_update_info is local
    window._update_in_progress = False


# --- G11/G12: pre-flight check and the one batch review screen -------------


def _answer_review(monkeypatch, accept=True, tick=True, override=False):
    """Stands in for the modal BatchReviewDialog.exec: drives the real
    dialog's widgets the way a technician would and returns the list of
    dialogs shown (their .review holds what was on screen)."""
    from portablefix.gui.batch_review import BatchReviewDialog

    shown = []

    def fake_exec(self):
        shown.append(self)
        for checkbox in self.destructive_checkboxes.values():
            checkbox.setChecked(tick)
        if override and self.override_checkbox is not None:
            self.override_checkbox.setChecked(True)
        if accept and self.confirm_button.isEnabled():
            self.confirm_button.click()
        else:
            self.cancel_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", fake_exec)
    return shown


REVIEW_BATCH_YAML = """
module_id: m02_cleanup
category: CLEANUP
actions:
  - id: wipe_thing
    label_sk: "Zmazat vec"
    label_en: "Wipe thing"
    risk: DESTRUCTIVE
    command: "Write-Output 'wipe-ran'"
    preview_command: "Write-Output 'wipe-preview'"
  - id: tweak_one
    label_sk: "Uprava 1"
    label_en: "Tweak one"
    risk: MODERATE
    command: "Write-Output 'tweak-one-ran'"
    undo_command: "Write-Output 'undo-one'"
  - id: tweak_two
    label_sk: "Uprava 2"
    label_en: "Tweak two"
    risk: MODERATE
    command: "Write-Output 'tweak-two-ran'"
  - id: reboot_thing
    label_sk: "Restart vec"
    label_en: "Reboot thing"
    risk: REQUIRES_REBOOT
    command: "Write-Output 'reboot-ran'"
  - id: look_thing
    label_sk: "Pozriet"
    label_en: "Look thing"
    risk: SAFE
    command: "Write-Output 'look-ran'"
  - id: rescue_thing
    label_sk: "Zachrana"
    label_en: "Rescue thing"
    risk: MODERATE
    command: "Write-Output 'rescue-ran'"
    exclude_from_select_all: true
"""


def _review_window(qtbot, tmp_path, monkeypatch, run_id, dry_run=False, is_admin=True, probes=None, yaml=REVIEW_BATCH_YAML):
    from portablefix import preflight, restore_point

    module_dir = tmp_path / "Modules" / "m02_cleanup"
    # exist_ok: a resume test opens a second window on the same folder.
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / "actions.yaml").write_text(yaml, encoding="utf-8")
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=dry_run),
        is_admin=is_admin, run_id=run_id,
    )
    qtbot.addWidget(window)
    # A healthy PC unless the test says otherwise - never the real machine.
    healthy = preflight.Probes(
        power=lambda: preflight.PowerStatus(on_battery=False, percent=100),
        pending_reboot=lambda: [],
        system_free_bytes=lambda: 100 * 1024**3,
        is_admin=lambda: window.is_admin,
        busy_tasks=lambda: [],
    )
    monkeypatch.setattr(window, "_preflight_probes", lambda: probes or healthy)
    return window


def _check(window, *action_ids):
    for action_id in action_ids:
        window._action_checkboxes[action_id].setChecked(True)


def test_batch_review_is_one_screen_for_all_risky_actions_and_quotes_it_in_the_audit(qtbot, tmp_path, monkeypatch):
    # conftest turns every QMessageBox into a failure: the old one-box-per-
    # action flow would fail here four times over.
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_one")
    reviews = _answer_review(monkeypatch)
    _check(window, "look_thing", "tweak_one", "wipe_thing", "tweak_two", "reboot_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert len(reviews) == 1
    review = reviews[0].review
    # Every selected action, most dangerous first, with its risk tier.
    assert [(i.action_id, i.risk.value) for i in review.items] == [
        ("wipe_thing", "DESTRUCTIVE"), ("reboot_thing", "REQUIRES_REBOOT"),
        ("tweak_one", "MODERATE"), ("tweak_two", "MODERATE"), ("look_thing", "SAFE"),
    ]
    assert review.restore_point_planned is True  # DESTRUCTIVE needs one
    assert {i.action_id for i in review.items if i.irreversible} == {"wipe_thing", "tweak_two", "reboot_thing"}
    assert [i.action_id for i in review.items if i.needs_reboot] == ["reboot_thing"]
    shown = {i.action_id: i.warning_text for i in review.items}
    assert shown["look_thing"] == ""
    assert "Wipe thing" in shown["wipe_thing"] and "[Irreversible]" in shown["wipe_thing"]

    log_path = audit_log_path(tmp_path, "run_review_one")
    entries = {e["action_id"]: e for e in _audit_entries(log_path) if e["module_id"] != "_system"}
    assert set(entries) == {"look_thing", "tweak_one", "wipe_thing", "tweak_two", "reboot_thing"}
    for action_id, entry in entries.items():
        # warned/warning_text: exactly the row text the technician confirmed.
        assert entry["warning_text"] == shown[action_id]
        assert entry["warned"] is bool(shown[action_id])
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "confirmed" and event["warned"] is False
    assert _system_events(log_path, "risk_declined") == []
    assert len(_system_events(log_path, "restore_point")) == 1


def test_batch_review_lists_restore_point_irreversible_and_reboot_on_screen(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel

    from portablefix import i18n
    from portablefix.gui.batch_review import BatchReviewDialog

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_text")
    texts = []

    def capture(self):
        # Unticked, the DESTRUCTIVE action will not run - and it was the
        # only one that needed a restore point.
        texts.append(self.restore_point_label.text())
        self.destructive_checkboxes["wipe_thing"].setChecked(True)
        texts.extend(label.text() for label in self.findChildren(QLabel))
        self.cancel_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", capture)
    _check(window, "wipe_thing", "reboot_thing", "tweak_one")
    window.run_selected_actions()

    # G24: the MODERATE and REQUIRES_REBOOT actions change the system too,
    # so the restore point stays planned with the DESTRUCTIVE one unticked.
    assert texts[0] == i18n.translate("review_restore_point_yes", "en")
    assert i18n.translate("review_restore_point_yes", "en") in texts[1:]
    # Counts in the facts line; each row carries its own markers.
    assert "Cannot be undone through PortableFix: 2  |  Needs a restart to finish: 1" in texts
    assert texts.count(i18n.translate("review_marker_no_undo", "en")) == 2
    assert texts.count(i18n.translate("review_marker_restart", "en")) == 1
    assert "Tweak one" in texts and i18n.risk_text("MODERATE", "en") in texts


def test_batch_review_cancel_runs_nothing_and_logs_every_decline(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_cancel")
    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: pytest.fail("no restore point for a cancelled batch"))
    reviews = _answer_review(monkeypatch, accept=False)
    _check(window, "tweak_one", "wipe_thing", "look_thing")

    window.run_selected_actions()

    assert window._batch_active is False and window._queue == []
    assert window.run_button.isEnabled()
    log_path = audit_log_path(tmp_path, "run_review_cancel")
    assert _executed_action_ids(log_path) == []
    shown = {i.subject: i.warning_text for i in reviews[0].review.items if i.warning_text}
    declined = _system_events(log_path, "risk_declined")
    assert {e["subject"]: e["warning_text"] for e in declined} == shown
    assert set(shown) == {"m02_cleanup/tweak_one", "m02_cleanup/wipe_thing"}
    assert all(e["warned"] is True and e["decision"] == "declined" for e in declined)
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "cancelled"
    assert "look-ran" not in window.console.toPlainText()


def test_batch_review_unticked_destructive_is_declined_rest_runs(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_untick")
    reviews = _answer_review(monkeypatch, tick=False)
    _check(window, "wipe_thing", "tweak_one")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_review_untick")
    assert _executed_action_ids(log_path) == ["tweak_one"]
    [declined] = _system_events(log_path, "risk_declined")
    wipe = next(i for i in reviews[0].review.items if i.action_id == "wipe_thing")
    assert declined["subject"] == "m02_cleanup/wipe_thing" and declined["warning_text"] == wipe.warning_text
    # G24: the MODERATE change that did run still got its restore point.
    [rp] = _system_events(log_path, "restore_point")
    assert rp["subject"] == "m02_cleanup/tweak_one"


def test_batch_review_of_only_destructive_actions_needs_a_tick_to_confirm(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight
    from portablefix.gui.batch_review import BatchReviewDialog, build_review

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_tick")
    items = [window._find_action("wipe_thing")]
    dialog = BatchReviewDialog(build_review(items, preflight.PreflightResult(), "en"), parent=window)
    # Unticked, "confirm" would mean running nothing - not a confirmation.
    assert not dialog.confirm_button.isEnabled()
    # Enter must never confirm by accident.
    assert dialog.cancel_button.isDefault()
    dialog.destructive_checkboxes["wipe_thing"].setChecked(True)
    assert dialog.confirm_button.isEnabled()
    dialog.confirm_button.click()
    decision = dialog.decision()
    assert decision.confirmed and [i.action_id for i in decision.accepted] == ["wipe_thing"]


def test_batch_review_enter_confirms_only_on_the_focused_confirm_button(qtbot, tmp_path, monkeypatch):
    # G2-7: Enter on the focused Confirm clicked the default Cancel instead.
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog

    from portablefix import preflight
    from portablefix.gui.batch_review import BatchReviewDialog, build_review

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_enter")
    review = build_review([window._find_action("wipe_thing")], preflight.PreflightResult(), "en")
    for focus_confirm, expected in ((False, QDialog.DialogCode.Rejected), (True, QDialog.DialogCode.Accepted)):
        dialog = BatchReviewDialog(review, parent=window)
        dialog.show()
        qtbot.waitExposed(dialog)
        checkbox = dialog.destructive_checkboxes["wipe_thing"]
        checkbox.setChecked(True)
        target = dialog.confirm_button if focus_confirm else checkbox
        target.setFocus()
        qtbot.keyClick(target, Qt.Key.Key_Return)
        assert dialog.result() == expected
        dialog.deleteLater()


def test_dry_run_shows_no_review_no_confirmation_and_makes_no_restore_point(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel

    from portablefix import preflight, restore_point
    from portablefix.gui.batch_review import BatchReviewDialog

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_dry", dry_run=True)
    monkeypatch.setattr(BatchReviewDialog, "exec", lambda self: pytest.fail("no review in DRY-RUN"))
    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: pytest.fail("no restore point in DRY-RUN"))
    # Pre-flight never gates a preview; its summary only tells what the live
    # run will ask (F7), and never waits for the slow disk probe.
    asked_while_active = []

    def probes():
        asked_while_active.append(bool(window._queue))
        return preflight.Probes(is_admin=lambda: False, disk_health=lambda: pytest.fail("disk probe in DRY-RUN"))

    monkeypatch.setattr(window, "_preflight_probes", probes)
    _check(window, "wipe_thing", "tweak_one", "reboot_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert "wipe-preview" in window.console.toPlainText()
    assert "wipe-ran" not in window.console.toPlainText()
    log_path = audit_log_path(tmp_path, "run_review_dry")
    assert sorted(_executed_action_ids(log_path)) == ["reboot_thing", "tweak_one", "wipe_thing"]
    assert _system_events(log_path, "batch_review") == []
    assert _system_events(log_path, "restore_point") == []
    assert asked_while_active == [False]
    asks = window._summary_dialog.findChild(QLabel, "summaryLiveRunAsks").text()
    assert asks.startswith(window._t("live_run_asks_title"))
    assert preflight.Issue("no_admin", preflight.BLOCKER).text("en") in asks
    assert window._t("review_restore_point_yes") in asks
    assert "Cannot be undone through PortableFix: " in asks and "Wipe thing" in asks


def test_live_batch_summary_has_no_live_run_block(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_live_summary")
    _answer_review(monkeypatch)
    _check(window, "tweak_one")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=10000)
    assert window._summary_dialog.findChild(QLabel, "summaryLiveRunAsks") is None


def test_every_non_safe_row_says_whether_it_can_be_undone(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_chips")
    kinds = {}
    for action_id, checkbox in window._action_checkboxes.items():
        _, action = window._find_action(action_id)
        found = [c for c in checkbox.parentWidget().findChildren(QLabel) if c.property("risk") in ("UNDO", "NOUNDO")]
        kinds[action_id] = [c.property("risk") for c in found]
        if action.risk.value == "SAFE":
            assert found == [] and "undo" not in checkbox.accessibleName()
        else:
            assert kinds[action_id] == ["UNDO" if action.has_undo else "NOUNDO"]
            assert ("no undo script" in checkbox.accessibleName()) is not action.has_undo
            assert "undo script" in checkbox.accessibleName()
    assert kinds["tweak_one"] == ["UNDO"] and kinds["tweak_two"] == ["NOUNDO"]


def test_safe_only_batch_starts_without_review_or_preflight(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight
    from portablefix.gui.batch_review import BatchReviewDialog

    # Even a PC every check would flag: a SAFE batch changes nothing.
    bad = preflight.Probes(
        power=lambda: preflight.PowerStatus(True, 1), pending_reboot=lambda: ["cbs"],
        system_free_bytes=lambda: 1, is_admin=lambda: False, busy_tasks=lambda: ["x"],
    )
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_safe", probes=bad)
    monkeypatch.setattr(BatchReviewDialog, "exec", lambda self: pytest.fail("nothing to review"))
    _check(window, "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_review_safe")
    assert _executed_action_ids(log_path) == ["look_thing"]
    assert _system_events(log_path, "batch_review") == []


def test_preflight_blocker_disables_confirm_until_overridden_and_logs_the_override(qtbot, tmp_path, monkeypatch):
    from portablefix import i18n, preflight
    from portablefix.gui.batch_review import BatchReviewDialog

    low_disk = preflight.Probes(system_free_bytes=lambda: 2 * 1024**3, is_admin=lambda: True)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_override", probes=low_disk)
    enabled_before = []

    def technician(self):
        enabled_before.append(self.confirm_button.isEnabled())
        self.override_checkbox.setChecked(True)
        self.confirm_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", technician)
    _check(window, "tweak_one")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert enabled_before == [False]
    log_path = audit_log_path(tmp_path, "run_review_override")
    assert _executed_action_ids(log_path) == ["tweak_one"]
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "override" and event["warned"] is True
    assert "low_disk" in event["output"]
    assert event["warning_text"] == i18n.translate("preflight_low_disk", "en").format(free_gb="2.0", min_gb=5)


def test_failing_disk_blocks_a_disk_stressing_batch_until_overridden_probe_off_gui_thread(qtbot, tmp_path, monkeypatch):
    # G13 end to end: a stresses_disk action + a FAILING system disk puts
    # the disk_failing blocker on the review screen, the override tick is
    # the only way past it and the audit event says so. The probe (a
    # PowerShell launch of up to 20 s) runs on a worker thread behind a
    # busy dialog, never on the GUI thread.
    from portablefix import disk_health, preflight
    from portablefix.gui.batch_review import BatchReviewDialog

    stressing_yaml = REVIEW_BATCH_YAML + """
  - id: defrag_thing
    label_sk: "Defrag vec"
    label_en: "Defrag thing"
    risk: MODERATE
    command: "Write-Output 'defrag-ran'"
    stresses_disk: true
"""
    import threading

    from PySide6.QtWidgets import QProgressDialog

    from portablefix import i18n

    threads = []

    def failing_disk():
        threads.append(threading.current_thread() is threading.main_thread())
        return [disk_health.DiskVerdict("0", disk_health.FAILING, ("predict_failure",), "WDC X", system=True)]

    probes = preflight.Probes(is_admin=lambda: True, pending_reboot=lambda: [], disk_health=failing_disk)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_disk", probes=probes, yaml=stressing_yaml)
    shown = []

    def technician(self):
        shown.append(([i.code for i in self.review.preflight.blockers], self.confirm_button.isEnabled()))
        self.override_checkbox.setChecked(True)
        self.confirm_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", technician)
    dialogs = []
    real_show = QProgressDialog.show
    monkeypatch.setattr(QProgressDialog, "show", lambda self: (dialogs.append(self.labelText()), real_show(self)))
    _check(window, "defrag_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert shown == [(["disk_failing"], False)]
    assert threads == [False]
    assert dialogs == [i18n.translate("preflight_disk_probe_running", "en").format(seconds=20)]
    assert not any(d.isVisible() for d in window.findChildren(QProgressDialog))
    log_path = audit_log_path(tmp_path, "run_review_disk")
    assert _executed_action_ids(log_path) == ["defrag_thing"]
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "override"
    assert "disk_failing" in event["output"] and "WDC X" in event["warning_text"]


def test_batch_without_disk_stressing_action_never_asks_disk_health(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight

    probes = preflight.Probes(is_admin=lambda: True, pending_reboot=lambda: [],
                              disk_health=lambda: pytest.fail("disk probe for a non-stressing batch"))
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_nodisk", probes=probes)
    _answer_review(monkeypatch)
    _check(window, "tweak_one")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert QApplication.overrideCursor() is None
    assert _executed_action_ids(audit_log_path(tmp_path, "run_review_nodisk")) == ["tweak_one"]


def test_preflight_blocker_without_override_cannot_start_the_batch(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight

    pending = preflight.Probes(pending_reboot=lambda: ["cbs"], is_admin=lambda: True)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_blocked", probes=pending)
    reviews = _answer_review(monkeypatch)  # tries to confirm, never overrides
    _check(window, "reboot_thing")

    window.run_selected_actions()

    assert [i.code for i in reviews[0].review.preflight.blockers] == ["pending_reboot"]
    log_path = audit_log_path(tmp_path, "run_review_blocked")
    assert _executed_action_ids(log_path) == []
    assert window._batch_active is False
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "cancelled"
    assert [e["subject"] for e in _system_events(log_path, "risk_declined")] == ["m02_cleanup/reboot_thing"]


def test_busy_job_blocker_cannot_be_overridden(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight

    busy = preflight.Probes(busy_tasks=lambda: ["winget"], is_admin=lambda: True)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_busy", probes=busy)
    reviews = _answer_review(monkeypatch, override=True)
    _check(window, "tweak_one")

    window.run_selected_actions()

    assert reviews[0].override_checkbox is None
    assert not reviews[0].confirm_button.isEnabled()
    assert _executed_action_ids(audit_log_path(tmp_path, "run_review_busy")) == []


def test_real_preflight_probes_use_the_window_elevation_and_jobs(qtbot, tmp_path):
    from portablefix import preflight

    base_dir = _make_base_dir(tmp_path, MODERATE_ACTIONS_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False), is_admin=False, run_id="run_review_admin")
    qtbot.addWidget(window)

    probes = window._preflight_probes()
    assert probes.is_admin() is False
    assert probes.busy_tasks() == []
    result = preflight.run_preflight(preflight.profile_for([window._find_action("risky")]), probes)
    assert "no_admin" in [i.code for i in result.blockers]


def test_warning_only_preflight_still_shows_review_for_a_safe_repair_batch(qtbot, tmp_path, monkeypatch):
    # A SAFE action that declares changes_system gets a restore point (G24) -
    # it changes the system, so a pre-flight warning (battery) is worth one look.
    from portablefix import preflight, restore_point

    module_dir = tmp_path / "Modules" / "m03_disk"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m03_disk\ncategory: REPAIR\nactions:\n"
        "  - id: scan_disk\n    label_sk: \"Sken\"\n    label_en: \"Scan\"\n    risk: SAFE\n"
        "    changes_system: true\n"
        "    command: \"Write-Output 'scan-ran'\"\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False), is_admin=True, run_id="run_review_warn")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_preflight_probes", lambda: preflight.Probes(power=lambda: preflight.PowerStatus(True, 80)))
    reviews = _answer_review(monkeypatch)
    _check(window, "scan_disk")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert [i.code for i in reviews[0].review.preflight.warnings] == ["on_battery"]
    log_path = audit_log_path(tmp_path, "run_review_warn")
    assert _executed_action_ids(log_path) == ["scan_disk"]
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "confirmed" and "on_battery" in event["output"]


def test_select_all_keeps_excluded_actions_out_of_the_review(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_exclude")
    reviews = _answer_review(monkeypatch, accept=False)
    window._apply_selection(list(window._action_checkboxes), "all")

    window.run_selected_actions()

    ids = [i.action_id for i in reviews[0].review.items]
    assert "rescue_thing" not in ids
    assert set(ids) == {"wipe_thing", "tweak_one", "tweak_two", "reboot_thing", "look_thing"}


def test_review_confirmation_never_carries_over_to_a_later_dispatch(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_carry")
    _answer_review(monkeypatch)
    _check(window, "tweak_one")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    assert window._reviewed_warnings == {}

    # A dispatch outside a reviewed batch falls back to its own question.
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda p, t, text, *a, **k: asked.append(text) or QMessageBox.No))
    module, action = window._find_action("tweak_one")
    window._dispatch_action(module, action)
    assert len(asked) == 1 and "Tweak one" in asked[0]
    declined = _system_events(audit_log_path(tmp_path, "run_review_carry"), "risk_declined")
    assert declined[-1]["warning_text"] == asked[0]


def test_batch_review_never_calls_a_destructive_action_with_undo_irreversible(qtbot, tmp_path, monkeypatch):
    from portablefix import i18n, preflight
    from portablefix.gui.batch_review import BatchReviewDialog, build_review
    from portablefix.models import ActionDef, ModuleDef, RiskLevel

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_undo_destructive")
    action = ActionDef(
        id="salvage", label_sk="S", label_en="Salvage", risk=RiskLevel.DESTRUCTIVE,
        command="x", undo_command="y",
    )
    review = build_review([(ModuleDef("m04_integrity", [action]), action)], preflight.PreflightResult(), "en")
    [item] = review.items
    assert item.irreversible is False
    assert i18n.translate("review_note_destructive_undo", "en") in item.warning_text
    assert i18n.translate("review_note_destructive", "en") not in item.warning_text
    dialog = BatchReviewDialog(review, parent=window)
    assert dialog.destructive_checkboxes["salvage"].text() == i18n.translate("review_destructive_undo_tick", "en")


def test_batch_review_confirmed_after_the_window_closed_starts_nothing(qtbot, tmp_path, monkeypatch):
    from portablefix.gui.batch_review import BatchReviewDialog

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_closed")

    def close_then_confirm(self):
        window._closed = True
        self.confirm_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", close_then_confirm)
    _check(window, "tweak_one")

    window.run_selected_actions()
    window._closed = False  # let qtbot's teardown close it normally

    assert window._batch_active is False
    log_path = audit_log_path(tmp_path, "run_review_closed")
    assert _executed_action_ids(log_path) == []
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "cancelled"
    assert [e["subject"] for e in _system_events(log_path, "risk_declined")] == ["m02_cleanup/tweak_one"]


class _FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


def _recording_runner(log: list, name: str, *signal_names: str):
    """A stand-in for a network QThread runner: records each creation and
    never touches the network or starts a thread."""

    class _Runner:
        def __init__(self, *args, **kwargs):
            for signal_name in signal_names:
                setattr(self, signal_name, _FakeSignal())
            log.append((name, self))

        def start(self):
            pass

        def isRunning(self):
            return False

        def wait(self, *_args):
            return True

    return _Runner


def _patch_network_runners(monkeypatch, frozen: bool = True) -> list:
    """Replaces every runner that reaches the network - ping, VPN check,
    GitHub update check, winget scan - with recording fakes; frozen makes
    the update check at start a real candidate, as in PortableFix.exe."""
    import sys as sys_module

    from portablefix import sysinfo, updater, winget_updates

    log = []
    monkeypatch.setattr(sysinfo, "PingRunner", _recording_runner(log, "ping", "ping_ready"))
    monkeypatch.setattr(sysinfo, "VpnStatusRunner", _recording_runner(log, "vpn", "vpn_status_ready"))
    monkeypatch.setattr(updater, "UpdateCheckRunner", _recording_runner(log, "update", "check_finished"))
    monkeypatch.setattr(
        winget_updates, "WingetScanRunner", _recording_runner(log, "winget", "scan_finished", "scan_failed")
    )
    if frozen:
        from portablefix import module_engine

        monkeypatch.setattr(sys_module, "frozen", True, raising=False)
        # The test tree has no signed Data/SHA256SUMS: frozen, load_catalog
        # would block every module (research G32, tested in test_module_engine).
        monkeypatch.setattr(module_engine, "blocked_module_dirs", lambda base_dir: set())
        monkeypatch.setattr(module_engine.elevation, "is_admin", lambda: False)  # CI runs elevated (S6)
    else:
        monkeypatch.delattr(sys_module, "frozen", raising=False)
    return log


def _names(log: list) -> list[str]:
    return [name for name, _runner in log]


def test_quiet_mode_starts_nothing_network_related_at_window_creation(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer

    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir,
        settings=Settings(language="en", quiet_mode=True, winget_auto_check_minutes=15),
        is_admin=True, run_id="run_quiet_start",
    )
    qtbot.addWidget(window)
    qtbot.wait(50)

    assert log == []
    assert not window._ping_timer.isActive()
    assert not window._vpn_timer.isActive()
    # Local-only polling (CPU, RAM, sensors) keeps running.
    assert window._sysinfo_timer.isActive()
    assert window._hw_sensor_timer.isActive()
    # The saved winget auto-check interval is kept but its timer never runs.
    assert not [t for t in window.findChildren(QTimer) if t.isActive() and t.interval() == 15 * 60_000]
    assert window.settings.quiet_mode
    assert window._sysinfo_labels["ping"].text() == translate("quiet_mode_value", "en")
    assert window._sysinfo_labels["vpn"].text() == translate("quiet_mode_value", "en")
    assert window._quiet_status_label.text() == translate("quiet_mode_status_on", "en")
    assert not window.check_network_button.isHidden()
    assert not window.check_updates_button.isHidden()
    # The status bar has nothing "below" it - it gets its own tooltip.
    assert window._quiet_status_label.toolTip() == translate("quiet_mode_status_tooltip", "en")


def test_default_mode_still_polls_and_checks_for_updates_at_start(qtbot, tmp_path, monkeypatch):
    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_loud",
    )
    qtbot.addWidget(window)

    assert sorted(set(_names(log))) == ["ping", "update", "vpn", "winget"]
    assert window._ping_timer.isActive() and window._ping_timer.interval() == 4000
    assert window._vpn_timer.isActive() and window._vpn_timer.interval() == 60_000
    assert not window.settings.quiet_mode
    assert window._quiet_status_label.text() == translate("quiet_mode_status_off", "en")
    assert window.check_network_button.isHidden()
    assert window.check_updates_button.isHidden()


def test_quiet_mode_toggle_stops_and_restarts_network_timers_and_persists(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer

    from portablefix import winget_updates
    from portablefix.settings import load_settings

    log = _patch_network_runners(monkeypatch)
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", winget_auto_check_minutes=15),
        is_admin=True, run_id="run_quiet_toggle",
    )
    qtbot.addWidget(window)

    def auto_check_timers():
        return [t for t in window.findChildren(QTimer) if t.isActive() and t.interval() == 15 * 60_000]

    assert len(auto_check_timers()) == 1
    # Let the first ping/VPN answers land so the busy flags clear.
    for name, runner in log:
        if name == "ping":
            runner.ping_ready.emit(12.0)
        elif name == "vpn":
            runner.vpn_status_ready.emit("")
    log.clear()

    window._on_quiet_mode_toggled(True)
    assert window.settings.quiet_mode is True
    assert load_settings(base_dir).quiet_mode is True
    assert not window._ping_timer.isActive()
    assert not window._vpn_timer.isActive()
    assert auto_check_timers() == []
    assert window.settings.winget_auto_check_minutes == 15
    assert log == []

    window._on_quiet_mode_toggled(False)
    assert load_settings(base_dir).quiet_mode is False
    assert window._ping_timer.isActive()
    assert window._vpn_timer.isActive()
    assert len(auto_check_timers()) == 1
    # Switching back refreshes right away rather than one interval late.
    assert sorted(_names(log)) == ["ping", "vpn"]


def test_leaving_quiet_mode_runs_the_skipped_winget_scan_once(qtbot, tmp_path, monkeypatch):
    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", quiet_mode=True),
        is_admin=True, run_id="run_quiet_leave",
    )
    qtbot.addWidget(window)
    assert log == []

    window._on_quiet_mode_toggled(False)
    # The update check skipped at start runs too: loud mode has no button.
    assert sorted(_names(log)) == ["ping", "update", "vpn", "winget"]
    window._winget_scan_runner = None
    log.clear()

    # Only once: another quiet on/off round doesn't repeat it.
    window._on_quiet_mode_toggled(True)
    window._on_quiet_mode_toggled(False)
    assert "update" not in _names(log)


def test_leaving_quiet_mode_after_a_manual_update_check_does_not_repeat_it(qtbot, tmp_path, monkeypatch):
    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", quiet_mode=True),
        is_admin=True, run_id="run_quiet_manual_then_leave",
    )
    qtbot.addWidget(window)
    window.check_updates_button.click()
    assert _names(log) == ["update"]
    log[0][1].check_finished.emit(None)
    log.clear()

    window._on_quiet_mode_toggled(False)
    assert "update" not in _names(log)
    window._winget_scan_runner = None


def test_manual_update_click_during_the_start_up_check_reports_its_answer(qtbot, tmp_path, monkeypatch):
    from portablefix import updater
    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch)
    # Still running at close: the window orphans it (setParent, finished).
    running = _recording_runner(log, "update", "check_finished", "finished")
    running.isRunning = lambda self: True
    running.setParent = lambda self, parent: None
    monkeypatch.setattr(updater, "UpdateCheckRunner", running)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_upd_twice",
    )
    qtbot.addWidget(window)
    startup = [runner for name, runner in log if name == "update"]
    assert len(startup) == 1

    window._on_check_updates_clicked()
    # No second request while the first is out; its answer is reported.
    assert len([name for name in _names(log) if name == "update"]) == 1
    startup[0].check_finished.emit(None)
    assert window.statusBar().currentMessage() == translate("update_check_none", "en")


def test_quiet_mode_manual_buttons_still_reach_the_network(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", quiet_mode=True),
        is_admin=True, run_id="run_quiet_manual",
    )
    qtbot.addWidget(window)
    assert log == []

    window.check_network_button.click()
    assert sorted(_names(log)) == ["ping", "vpn"]
    runners = dict(log)
    runners["ping"].ping_ready.emit(23.0)
    runners["vpn"].vpn_status_ready.emit("Corp VPN")
    assert window._sysinfo_labels["ping"].text() == "23 ms"
    assert "Corp VPN" in window._sysinfo_labels["vpn"].text()
    # Still quiet: one answer per click, no timer came back.
    assert not window._ping_timer.isActive()
    assert not window._vpn_timer.isActive()
    log.clear()

    window.check_updates_button.click()
    assert _names(log) == ["update"]
    assert window.statusBar().currentMessage() == translate("update_check_running", "en")
    log[0][1].check_finished.emit(None)
    assert window.statusBar().currentMessage() == translate("update_check_none", "en")
    log.clear()

    refresh = next(
        b for b in window.findChildren(QPushButton) if b.text() == translate("winget_refresh_button", "en")
    )
    refresh.click()
    assert _names(log) == ["winget"]
    window._winget_scan_runner = None


def test_manual_update_check_from_source_says_it_needs_the_packaged_build(qtbot, tmp_path, monkeypatch):
    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch, frozen=False)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", quiet_mode=True),
        is_admin=True, run_id="run_quiet_dev",
    )
    qtbot.addWidget(window)
    window.check_updates_button.click()
    assert log == []
    assert window.statusBar().currentMessage() == translate("update_check_dev_build", "en")


def test_minimized_window_pauses_all_polling_and_resumes_on_restore(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt, QTimer

    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", winget_auto_check_minutes=15),
        is_admin=True, run_id="run_minimized",
    )
    qtbot.addWidget(window)

    def auto_check_timers():
        return [t for t in window.findChildren(QTimer) if t.isActive() and t.interval() == 15 * 60_000]

    assert len(auto_check_timers()) == 1
    window._winget_scan_runner = None
    for name, runner in log:
        if name == "ping":
            runner.ping_ready.emit(None)
        elif name == "vpn":
            runner.vpn_status_ready.emit(None)
    timers = (window._sysinfo_timer, window._hw_sensor_timer, window._ping_timer, window._vpn_timer)
    assert all(t.isActive() for t in timers)
    log.clear()

    window.setWindowState(Qt.WindowState.WindowMinimized)
    assert not any(t.isActive() for t in timers)
    # The winget auto-check (network + winget.exe) pauses too.
    assert auto_check_timers() == []
    # The interval is kept for when the window comes back.
    assert window.settings.winget_auto_check_minutes == 15

    window.setWindowState(Qt.WindowState.WindowNoState)
    assert all(t.isActive() for t in timers)
    assert len(auto_check_timers()) == 1
    assert sorted(_names(log)) == ["ping", "vpn"]

    # Restoring a quiet-mode window brings back only the local polling.
    window._on_quiet_mode_toggled(True)
    window.setWindowState(Qt.WindowState.WindowMinimized)
    window.setWindowState(Qt.WindowState.WindowNoState)
    assert window._sysinfo_timer.isActive() and window._hw_sensor_timer.isActive()
    assert not window._ping_timer.isActive() and not window._vpn_timer.isActive()


def test_quiet_mode_survives_a_language_toggle(qtbot, tmp_path, monkeypatch):
    from portablefix.i18n import translate

    log = _patch_network_runners(monkeypatch)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", quiet_mode=True),
        is_admin=True, run_id="run_quiet_lang",
    )
    qtbot.addWidget(window)
    _toggle_language(qtbot, window)
    assert log == []
    assert window.settings.quiet_mode
    assert window._sysinfo_labels["ping"].text() == translate("quiet_mode_value", "sk")
    assert window._quiet_status_label.text() == translate("quiet_mode_status_on", "sk")
    assert not window._ping_timer.isActive()


# --- G24: restore point by effect, optional full registry hive backup ---


def _fake_save_hives(calls, success=True, log_path=None):
    """Stands in for hive_backup.save_hives: records the call and, when a log
    path is given, which real action entries were already logged by then."""
    from portablefix import hive_backup

    def fake(dest_dir, run=None):
        executed_before = _executed_action_ids(log_path) if log_path is not None else []
        calls.append((Path(dest_dir), executed_before))
        if not success:
            return hive_backup.HiveBackupResult(False, "reg save HKLM\\SOFTWARE failed (exit 1).", Path(dest_dir))
        Path(dest_dir).mkdir(parents=True, exist_ok=True)
        files = []
        for hive in hive_backup.HIVES:
            target = Path(dest_dir) / f"{hive}{hive_backup.HIVE_FILE_SUFFIX}"
            target.write_bytes(b"regf")
            files.append(target)
        return hive_backup.HiveBackupResult(True, "", Path(dest_dir), files)

    return fake


def _answer_review_with_hive_backup(monkeypatch, hive=True):
    from portablefix.gui.batch_review import BatchReviewDialog

    shown = []

    def fake_exec(self):
        shown.append(self)
        for checkbox in self.destructive_checkboxes.values():
            checkbox.setChecked(True)
        if hive and self.hive_backup_checkbox is not None:
            self.hive_backup_checkbox.setChecked(True)
        self.confirm_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", fake_exec)
    return shown


def test_read_only_safe_action_in_repair_no_longer_creates_a_restore_point(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: pytest.fail("read-only check made a restore point"))
    _write_module(tmp_path, "m04_integrity", "REPAIR", "read_only_check")
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False),
        is_admin=True, run_id="run_g24_readonly",
    )
    qtbot.addWidget(window)
    window._action_checkboxes["read_only_check"].setChecked(True)

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_g24_readonly")
    assert _executed_action_ids(log_path) == ["read_only_check"]
    assert _system_events(log_path, "restore_point") == []


def test_moderate_change_outside_repair_categories_now_gets_a_restore_point_first(qtbot, tmp_path, monkeypatch):
    # The m13 debloat gap: MODERATE registry changes in a CLEANUP module ran
    # with no restore point under the old category rule.
    from portablefix import restore_point

    calls = []
    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: calls.append(d) or (True, ""))
    module_dir = tmp_path / "Modules" / "m13_debloat"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m13_debloat\ncategory: CLEANUP\nactions:\n"
        "  - id: debloat_tweak\n    label_sk: \"X\"\n    label_en: \"X\"\n    risk: MODERATE\n"
        "    command: \"Write-Output 'tweak-ran'\"\n"
        "  - id: cache_sweep\n    label_sk: \"Y\"\n    label_en: \"Y\"\n    risk: MODERATE\n"
        "    changes_system: false\n    command: \"Write-Output 'sweep-ran'\"\n",
        encoding="utf-8",
    )
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False),
        is_admin=True, run_id="run_g24_debloat",
    )
    qtbot.addWidget(window)
    reviews = _answer_review(monkeypatch)
    window._action_checkboxes["debloat_tweak"].setChecked(True)

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert len(calls) == 1
    assert reviews[0].review.restore_point_planned is True
    log_path = audit_log_path(tmp_path, "run_g24_debloat")
    [event] = _system_events(log_path, "restore_point")
    assert event["subject"] == "m13_debloat/debloat_tweak"


def test_changes_system_false_action_runs_without_a_restore_point(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: pytest.fail("no restore point expected"))
    module_dir = tmp_path / "Modules" / "m02_cleanup"
    module_dir.mkdir(parents=True)
    (module_dir / "actions.yaml").write_text(
        "module_id: m02_cleanup\ncategory: CLEANUP\nactions:\n"
        "  - id: cache_sweep\n    label_sk: \"Y\"\n    label_en: \"Y\"\n    risk: MODERATE\n"
        "    changes_system: false\n    command: \"Write-Output 'sweep-ran'\"\n",
        encoding="utf-8",
    )
    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=False),
        is_admin=True, run_id="run_g24_cache",
    )
    qtbot.addWidget(window)
    reviews = _answer_review(monkeypatch)
    window._action_checkboxes["cache_sweep"].setChecked(True)

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert reviews[0].review.restore_point_planned is False
    assert _executed_action_ids(audit_log_path(tmp_path, "run_g24_cache")) == ["cache_sweep"]


def test_hive_backup_is_offered_unticked_only_for_a_destructive_batch(qtbot, tmp_path, monkeypatch):
    from portablefix.gui.batch_review import BatchReviewDialog

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_offer")
    seen = []

    def capture(self):
        box = self.hive_backup_checkbox
        seen.append((self.review.offers_hive_backup, None if box is None else (box.isChecked(), box.isEnabled())))
        self.cancel_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", capture)
    _check(window, "tweak_one")
    window.run_selected_actions()
    window._action_checkboxes["tweak_one"].setChecked(False)
    _check(window, "wipe_thing")
    window.run_selected_actions()

    # MODERATE only: nothing offered. DESTRUCTIVE: offered, unticked, and
    # disabled while the DESTRUCTIVE action itself is not ticked.
    assert seen == [(False, None), (True, (False, False))]


def test_hive_backup_checkbox_follows_the_destructive_tick_and_shows_the_size(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight
    from portablefix.gui.batch_review import BatchReviewDialog, build_review
    from portablefix.models import ActionDef, ModuleDef, RiskLevel

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_size")
    action = ActionDef(id="wipe", label_sk="W", label_en="Wipe", risk=RiskLevel.DESTRUCTIVE, command="x")
    review = build_review(
        [(ModuleDef("m02_cleanup", [action]), action)], preflight.PreflightResult(), "en",
        hive_backup_bytes=250 * 1024**2,
    )
    dialog = BatchReviewDialog(review, parent=window)
    assert "250 MB" in dialog.hive_backup_checkbox.accessibleName()
    assert not dialog.hive_backup_checkbox.isEnabled()
    dialog.destructive_checkboxes["wipe"].setChecked(True)
    assert dialog.hive_backup_checkbox.isEnabled() and not dialog.hive_backup_checkbox.isChecked()
    dialog.hive_backup_checkbox.setChecked(True)
    dialog.confirm_button.click()
    assert dialog.decision().hive_backup is True


def test_requested_hive_backup_is_written_before_the_first_destructive_action_and_named_in_undo(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_yes")
    log_path = audit_log_path(tmp_path, "run_hive_yes")
    calls = []
    monkeypatch.setattr(hive_backup, "save_hives", _fake_save_hives(calls, log_path=log_path))
    _answer_review_with_hive_backup(monkeypatch)
    _check(window, "tweak_one", "wipe_thing", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    [(dest, executed_before)] = calls
    assert dest.parent == tmp_path / "Backups" / "run_hive_yes" and dest.name.startswith("hives-")
    # Right before the DESTRUCTIVE action - after the restore point, and
    # nothing DESTRUCTIVE had run yet.
    assert "wipe_thing" not in executed_before
    assert "wipe_thing" in _executed_action_ids(log_path)
    [event] = _system_events(log_path, "hive_backup")
    assert event["exit_code"] == 0 and event["subject"] == "m02_cleanup/wipe_thing"
    assert str(dest) in event["output"] and "reg save HKLM\\SOFTWARE" in event["command"]
    kinds = [e["action_id"] for e in _audit_entries(log_path)]
    assert kinds.index("restore_point") < kinds.index("hive_backup") < kinds.index("wipe_thing")
    [review_event] = _system_events(log_path, "batch_review")
    assert "hive backup requested" in review_event["output"]
    undo_text = (tmp_path / "Backups" / "run_hive_yes" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert str(dest) in undo_text and "manual restore only" in undo_text
    assert all(line.startswith("#") for line in undo_text.splitlines() if str(dest) in line)


def test_unticked_hive_backup_makes_none(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_no")
    monkeypatch.setattr(hive_backup, "save_hives", lambda *a, **k: pytest.fail("hive backup not requested"))
    _answer_review_with_hive_backup(monkeypatch, hive=False)
    _check(window, "wipe_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_hive_no")
    assert "wipe_thing" in _executed_action_ids(log_path)
    assert _system_events(log_path, "hive_backup") == []
    assert not list((tmp_path / "Backups" / "run_hive_no").glob("hives-*"))


def test_failed_hive_backup_declined_skips_only_the_destructive_actions(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_fail")
    monkeypatch.setattr(hive_backup, "save_hives", _fake_save_hives([], success=False))
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: asked.append(text) or QMessageBox.No)
    _answer_review_with_hive_backup(monkeypatch)
    _check(window, "wipe_thing", "tweak_one")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_hive_fail")
    assert asked == [window._t("hive_backup_failed_confirm")]
    assert _executed_action_ids(log_path) == ["tweak_one"]
    [event] = _system_events(log_path, "hive_backup")
    assert event["exit_code"] == 1 and "exit 1" in event["output"]
    [decision] = _system_events(log_path, "hive_backup_decision")
    assert decision["decision"] == "skip" and decision["warned"] is True
    undo_path = tmp_path / "Backups" / "run_hive_fail" / "undo.ps1"
    assert not undo_path.exists() or "HIVE BACKUP" not in undo_path.read_text(encoding="utf-8-sig")


def test_failed_hive_backup_proceed_runs_the_destructive_action(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_proceed")
    monkeypatch.setattr(hive_backup, "save_hives", _fake_save_hives([], success=False))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    _answer_review_with_hive_backup(monkeypatch)
    _check(window, "wipe_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_hive_proceed")
    assert _executed_action_ids(log_path) == ["wipe_thing"]
    [decision] = _system_events(log_path, "hive_backup_decision")
    assert decision["decision"] == "proceed"


def test_dry_run_destructive_batch_never_makes_a_hive_backup(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_hive_dry", dry_run=True)
    monkeypatch.setattr(hive_backup, "save_hives", lambda *a, **k: pytest.fail("DRY-RUN made a hive backup"))
    _check(window, "wipe_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert not (tmp_path / "Backups").exists()


# --- G01: restore point, protected programs and running programs in the panels ---


def _stub_restore_point(monkeypatch, success=True):
    from portablefix import restore_point

    calls = []
    monkeypatch.setattr(
        restore_point, "create_restore_point",
        lambda description: calls.append(description) or ((True, "") if success else (False, "System Protection is off")),
    )
    return calls


def test_uninstall_creates_a_restore_point_before_running(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller
    from portablefix.gui.main_window import _thread_running

    rp_calls = _stub_restore_point(monkeypatch)
    program = _fake_installed_program("Real App", plain="realapp-uninst.exe")
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_uninst_rp", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)

    _panel_checkbox(card, "Real App").setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_g01_uninst_rp")
    qtbot.waitUntil(lambda: any(e["module_id"] == "_uninstaller" for e in _audit_entries(log_path)), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    assert rp_calls == ["PortableFix run_g01_uninst_rp"]
    kinds = [(e["module_id"], e["action_id"]) for e in _audit_entries(log_path)]
    assert kinds.index(("_system", "restore_point")) < kinds.index(("_uninstaller", "Real App"))
    [event] = _system_events(log_path, "restore_point")
    assert event["exit_code"] == 0 and event["subject"] == "_uninstaller/Real App"
    assert event["subjects"] == []


def test_uninstall_of_several_programs_logs_every_program_its_restore_point_guarded(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller
    from portablefix.gui.main_window import _thread_running

    rp_calls = _stub_restore_point(monkeypatch)
    programs = [_fake_installed_program("Real App"), _fake_installed_program("Other App")]
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_uninst_multi", programs, dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)

    _panel_checkbox(card, "Real App").setChecked(True)
    _panel_checkbox(card, "Other App").setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_g01_uninst_multi")
    qtbot.waitUntil(
        lambda: len([e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]) == 2, timeout=10000,
    )
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    # One restore point for both - and the log names both, not just the first.
    assert len(rp_calls) == 1
    [event] = _system_events(log_path, "restore_point")
    assert event["subject"] in ("_uninstaller/Real App", "_uninstaller/Other App")
    assert sorted(event["subjects"]) == ["_uninstaller/Other App", "_uninstaller/Real App"]
    assert event["subject"] == event["subjects"][0]


@pytest.mark.parametrize("risk", ["DESTRUCTIVE", "MODERATE"])
def test_batch_path_confirmations_default_to_no(qtbot, tmp_path, monkeypatch, risk):
    base_dir = _make_base_dir(tmp_path, MODERATE_ACTIONS_YAML.replace("MODERATE", risk))
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False), is_admin=True, run_id=f"run_default_no_{risk}")
    qtbot.addWidget(window)
    module, action = window._find_action("risky")
    window._run_next = lambda: None
    window._batch_dry_run = False
    window._reviewed_warnings = {}
    seen = []
    for name in ("warning", "question"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: seen.append(a) or QMessageBox.No)

    window._dispatch_action(module, action)
    window._on_restore_point_checked(False, "off", module, action)

    # (parent, title, text, buttons, defaultButton) - Enter must mean "No".
    assert len(seen) == 2
    assert all(len(args) == 5 and args[4] == QMessageBox.No for args in seen)


def test_uninstall_with_failed_restore_point_declined_uninstalls_nothing(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    _stub_restore_point(monkeypatch, success=False)
    program = _fake_installed_program("Real App")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_uninst_rp_no", [program], dry_run=False)
    answers = iter([QMessageBox.Yes, QMessageBox.No])  # confirm the uninstall, then decline "continue without?"
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: asked.append(text) or next(answers))

    _panel_checkbox(card, "Real App").setChecked(True)
    button = _primary_button(card)
    button.click()

    log_path = audit_log_path(tmp_path, "run_g01_uninst_rp_no")
    qtbot.waitUntil(lambda: bool(_system_events(log_path, "restore_point_decision")), timeout=10000)
    assert asked[1] == window._restore_point_failed_text()
    assert asked[1].endswith(window._t("restore_point_failed_confirm"))
    [event] = _system_events(log_path, "restore_point")
    assert event["exit_code"] == 1 and "System Protection is off" in event["output"]
    [decision] = _system_events(log_path, "restore_point_decision")
    assert decision["decision"] == "skip" and decision["subject"] == "_uninstaller/Real App"
    assert not [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]
    assert button.isEnabled()
    assert window._t("panel_cancelled_no_restore_point") in _panel_console_text(card)


def test_protected_program_cannot_be_ticked_and_is_refused_even_if_forced(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    rp_calls = _stub_restore_point(monkeypatch)
    driver = _fake_installed_program(
        "NVIDIA Grafiktreiber 546.33",
        registry_path=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{B2FE1952-0186-46C3-BAEC-A80AA35AC5B8}_Display.Driver",
    )
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_protected", [driver], dry_run=False)
    informed = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text, *a: informed.append(text))

    box = _panel_checkbox(card, "NVIDIA Grafiktreiber")
    assert not box.isEnabled()
    assert window._t("uninstaller_protected_marker") in box.text()
    assert window._t("uninstaller_protected_gpu_driver") in box.toolTip()
    _panel_button(card, window._t("select_all")).click()
    assert not box.isChecked()

    box.setChecked(True)  # programmatically - the refusal must still hold
    _primary_button(card).click()

    assert rp_calls == []
    assert len(informed) == 1 and "NVIDIA Grafiktreiber" in informed[0]
    log_path = audit_log_path(tmp_path, "run_g01_protected")
    [event] = _system_events(log_path, "protected_program")
    assert event["subject"] == "_uninstaller/NVIDIA Grafiktreiber 546.33" and "gpu_driver" in event["output"]
    assert not [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]


def test_protected_program_in_dry_run_is_only_noted_in_the_console(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    store = _fake_installed_program("Microsoft Store")
    ordinary = _fake_installed_program("Ordinary App", plain="ordinary-uninst.exe")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_protected_dry", [store, ordinary], dry_run=True)

    _panel_checkbox(card, "Microsoft Store").setChecked(True)
    _panel_checkbox(card, "Ordinary App").setChecked(True)
    _primary_button(card).click()

    console = _panel_console_text(card)
    assert "Microsoft Store" in console and "[DRY-RUN] Ordinary App" in console
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_g01_protected_dry")) if e["module_id"] == "_uninstaller"]
    assert [e["action_id"] for e in entries] == ["Ordinary App"]


def test_running_program_cancel_stops_the_uninstall_and_logs_every_decline(qtbot, tmp_path, monkeypatch):
    from portablefix import panel_safety, uninstaller

    rp_calls = _stub_restore_point(monkeypatch)
    app = _fake_installed_program("Busy App", location=r"D:\Apps\BusyApp")
    other = _fake_installed_program("Idle App")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    monkeypatch.setattr(
        panel_safety, "list_processes", lambda: [panel_safety.RunningProcess(4321, r"D:\Apps\BusyApp\busy.exe")],
    )
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_running", [app, other], dry_run=False)
    asked = []

    def warning(parent, title, text, buttons=None, default=None):
        asked.append(text)
        return QMessageBox.Yes if len(asked) == 1 else QMessageBox.Cancel

    monkeypatch.setattr(QMessageBox, "warning", warning)
    _panel_checkbox(card, "Busy App").setChecked(True)
    _panel_checkbox(card, "Idle App").setChecked(True)
    _primary_button(card).click()

    assert rp_calls == []
    assert "Busy App: busy.exe (PID 4321)" in asked[1] and "Idle App" not in asked[1]
    log_path = audit_log_path(tmp_path, "run_g01_running")
    declined = _system_events(log_path, "risk_declined")
    assert sorted(e["subject"] for e in declined) == ["_uninstaller/Busy App", "_uninstaller/Idle App"]
    assert all(e["warning_text"] == asked[1] and e["decision"] == "declined" for e in declined)


def test_running_program_retry_rechecks_and_continues_once_it_is_closed(qtbot, tmp_path, monkeypatch):
    from portablefix import panel_safety, uninstaller
    from portablefix.gui.main_window import _thread_running

    rp_calls = _stub_restore_point(monkeypatch)
    app = _fake_installed_program("Busy App", location=r"D:\Apps\BusyApp")
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    snapshots = [[panel_safety.RunningProcess(4321, r"D:\Apps\BusyApp\busy.exe")], []]
    monkeypatch.setattr(panel_safety, "list_processes", lambda: snapshots.pop(0) if snapshots else [])
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_retry", [app], dry_run=False)
    answers = iter([QMessageBox.Yes, QMessageBox.Retry])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: next(answers))

    _panel_checkbox(card, "Busy App").setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_g01_retry")
    qtbot.waitUntil(lambda: any(e["module_id"] == "_uninstaller" for e in _audit_entries(log_path)), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    assert len(rp_calls) == 1
    assert _system_events(log_path, "running_programs_decision") == []


def test_running_program_ignore_is_logged_and_the_uninstall_goes_ahead(qtbot, tmp_path, monkeypatch):
    from portablefix import panel_safety, uninstaller
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    app = _fake_installed_program("Busy App", location=r"D:\Apps\BusyApp")
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    monkeypatch.setattr(
        panel_safety, "list_processes", lambda: [panel_safety.RunningProcess(4321, r"D:\Apps\BusyApp\busy.exe")],
    )
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_ignore", [app], dry_run=False)
    answers = iter([QMessageBox.Yes, QMessageBox.Ignore])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: next(answers))

    _panel_checkbox(card, "Busy App").setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_g01_ignore")
    qtbot.waitUntil(lambda: any(e["module_id"] == "_uninstaller" for e in _audit_entries(log_path)), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    [decision] = _system_events(log_path, "running_programs_decision")
    assert decision["decision"] == "proceed" and decision["subject"] == "_uninstaller/Busy App"
    assert "busy.exe" in decision["warning_text"]


def test_orphan_cleanup_creates_a_restore_point_before_deleting(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    rp_calls = _stub_restore_point(monkeypatch)
    program = _fake_installed_program("Some App", quiet="someapp.exe /S")
    orphans = [_fake_installed_program("Tool Backed Up", location=r"C:\Gone\B")]
    removed = []

    def fake_backup(hive, path, dest_file):
        Path(dest_file).parent.mkdir(parents=True, exist_ok=True)
        Path(dest_file).write_text("REGEDIT", encoding="utf-8")
        return True

    monkeypatch.setattr(backup_acl, "secured_backup_dir", lambda: tmp_path / "Secured")
    monkeypatch.setattr(uninstaller, "backup_registry_key", fake_backup)
    monkeypatch.setattr(uninstaller, "remove_registry_key", lambda hive, path: removed.append(path) or True)
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_g01_orphan_rp", [program], dry_run=True, orphans=orphans,
    )
    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()
    assert rp_calls == []  # the DRY-RUN preview made none
    window.mode_live_button.click()
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    _panel_checkbox(card, "Tool Backed Up").setChecked(True)

    _panel_button(card, window._t("uninstaller_clean_leftovers_button")).click()

    qtbot.waitUntil(lambda: removed == [orphans[0].registry_path], timeout=10000)
    assert len(rp_calls) == 1
    log_path = audit_log_path(tmp_path, "run_g01_orphan_rp")
    kinds = [e["action_id"] for e in _audit_entries(log_path)]
    assert kinds.index("restore_point") < kinds.index("orphan_cleanup:Tool Backed Up")
    [event] = _system_events(log_path, "restore_point")
    assert event["subject"] == "_uninstaller/orphan_cleanup:Tool Backed Up"


def test_winget_update_creates_a_restore_point_and_warns_about_the_running_program(qtbot, tmp_path, monkeypatch):
    from portablefix import panel_safety, uninstaller, winget_updates
    from portablefix.gui.main_window import _thread_running

    rp_calls = _stub_restore_point(monkeypatch)
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: (True, "Successfully installed", 0))
    installed = _fake_installed_program("Fake Editor", location=r"C:\Tools\FakeEditor")
    monkeypatch.setattr(uninstaller, "list_installed_programs", lambda *a, **k: [installed])
    monkeypatch.setattr(
        panel_safety, "list_processes", lambda: [panel_safety.RunningProcess(77, r"C:\Tools\FakeEditor\editor.exe")],
    )
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_g01_winget", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: warned.append(text) or QMessageBox.Ignore)

    row.setChecked(True)
    _primary_button(card).click()

    log_path = audit_log_path(tmp_path, "run_g01_winget")
    qtbot.waitUntil(lambda: any(e["module_id"] == "_winget" for e in _audit_entries(log_path)), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    assert len(warned) == 1 and "Fake Editor: editor.exe (PID 77)" in warned[0]
    assert len(rp_calls) == 1
    kinds = [(e["module_id"], e["action_id"]) for e in _audit_entries(log_path)]
    assert kinds.index(("_system", "running_programs_decision")) < kinds.index(("_system", "restore_point"))
    assert kinds.index(("_system", "restore_point")) < kinds.index(("_winget", "Fake.Editor"))
    [event] = _system_events(log_path, "restore_point")
    assert event["subject"] == "_winget/Fake.Editor"


def test_winget_dry_run_never_creates_a_restore_point(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, winget_updates

    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: pytest.fail("DRY-RUN made a restore point"))
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_g01_winget_dry", True, _fake_outdated_package())

    row.setChecked(True)
    _primary_button(card).click()

    assert window._pending_restore_point_runner is None
    assert window._pending_panel_restore_point_runner is None
    assert _system_events(audit_log_path(tmp_path, "run_g01_winget_dry"), "restore_point") == []


def test_panel_restore_point_is_refused_while_another_one_is_being_made(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    rp_calls = _stub_restore_point(monkeypatch)
    program = _fake_installed_program("Real App")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_busy", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)

    class _Busy:
        def isRunning(self):
            return True

    window._pending_panel_restore_point_runner = _Busy()
    _panel_checkbox(card, "Real App").setChecked(True)
    button = _primary_button(card)
    button.click()
    window._pending_panel_restore_point_runner = None

    assert rp_calls == []
    assert button.isEnabled()
    assert window.statusBar().currentMessage() == window._t("panel_restore_point_busy")


def test_panel_refuses_a_restore_point_and_uninstall_while_a_batch_runs(qtbot, tmp_path, monkeypatch):
    # A batch that started with a long SAFE scan reaches its own restore
    # point later - a panel's Checkpoint-Computer running then would
    # overlap it and could leave the 24h throttle disabled for good.
    from portablefix import uninstaller

    rp_calls = _stub_restore_point(monkeypatch)
    program = _fake_installed_program("Real App")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_batch_busy", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)

    window._batch_active = True
    _panel_checkbox(card, "Real App").setChecked(True)
    button = _primary_button(card)
    button.click()
    window._batch_active = False

    assert rp_calls == []
    assert window._pending_panel_restore_point_runner is None
    assert button.isEnabled()
    assert window.statusBar().currentMessage() == window._t("panel_blocked_by_batch")


def test_batch_restore_point_waits_for_a_running_panel_restore_point(qtbot, tmp_path, monkeypatch):
    # The last line behind pre-flight and the panel refusal: the batch never
    # starts a second checkpoint while a panel's is still being made, and
    # the panel's runner stays tracked (close waits for it).
    import threading

    from portablefix import restore_point, uninstaller
    from portablefix.gui.main_window import _thread_running

    gate = threading.Event()
    in_flight = []
    overlaps = []

    def fake_create(description):
        in_flight.append(description)
        if len(in_flight) > 1:
            overlaps.append(len(in_flight))
        if len(in_flight) == 1 and not gate.is_set():
            gate.wait(10)
        in_flight.pop()
        return True, ""

    monkeypatch.setattr(restore_point, "create_restore_point", fake_create)
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: (True, "ok"))
    program = _fake_installed_program("Real App")
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_rp_overlap", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    # The batch's action itself is not the point here - only its restore point.
    monkeypatch.setattr(window, "_dispatch_action", lambda module, action: window._run_next())
    _panel_checkbox(card, "Real App").setChecked(True)
    _primary_button(card).click()
    panel_runner = window._pending_panel_restore_point_runner
    assert _thread_running(panel_runner)

    # A batch already in progress (its SAFE scans done) reaches its first
    # MODERATE action now.
    from portablefix.models import ActionDef, ModuleCategory, ModuleDef, RiskLevel

    action = ActionDef(id="mod_x", label_sk="x", label_en="x", risk=RiskLevel.MODERATE, command="Write-Output 'x'")
    window.modules.append(ModuleDef(module_id="m99", actions=[action], category=ModuleCategory.CLEANUP))
    window._queue = [action.id]
    window._queue_total = 1
    window._batch_active = True
    window._run_next()

    assert window._pending_restore_point_runner is None
    assert window._queue == [action.id]
    gate.set()
    qtbot.waitUntil(lambda: window._restore_point_attempted, timeout=10000)
    assert window._pending_panel_restore_point_runner is panel_runner
    qtbot.waitUntil(lambda: not _thread_running(window._pending_restore_point_runner), timeout=10000)
    _wait_batch_idle(qtbot, window)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    assert overlaps == []


def test_panel_uninstall_is_dropped_when_dry_run_is_switched_on_during_the_restore_point(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import restore_point, uninstaller
    from portablefix.gui.main_window import _thread_running

    gate = threading.Event()
    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: gate.wait(10) and (True, ""))
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    program = _fake_installed_program("Real App")
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_rp_dry", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    _panel_checkbox(card, "Real App").setChecked(True)
    button = _primary_button(card)
    button.click()
    runner = window._pending_panel_restore_point_runner
    assert _thread_running(runner)

    window._on_dry_run_toggled(True)
    gate.set()

    log_path = audit_log_path(tmp_path, "run_g01_rp_dry")
    qtbot.waitUntil(lambda: bool(_system_events(log_path, "risk_declined")), timeout=10000)
    [declined] = _system_events(log_path, "risk_declined")
    assert declined["subject"] == "_uninstaller/Real App" and declined["decision"] == "declined"
    assert not [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]
    assert button.isEnabled()
    qtbot.waitUntil(lambda: not _thread_running(runner), timeout=10000)


def test_close_waits_for_a_running_panel_restore_point(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import restore_point, uninstaller
    from portablefix.gui.main_window import _thread_running

    gate = threading.Event()
    monkeypatch.setattr(restore_point, "create_restore_point", lambda d: gate.wait(10) and (True, ""))
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    program = _fake_installed_program("Real App")
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g01_rp_close", [program], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    _panel_checkbox(card, "Real App").setChecked(True)
    _primary_button(card).click()
    runner = window._pending_panel_restore_point_runner
    assert _thread_running(runner)

    window.close()
    assert window._close_after_restore_point is True
    assert window._closed is False
    assert window.statusBar().currentMessage() == window._t("closing_waiting_restore_point")
    gate.set()
    qtbot.waitUntil(lambda: window._closed, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(runner), timeout=10000)
    # The uninstall it guarded never started once the window was closing.
    assert not [e for e in _audit_entries(audit_log_path(tmp_path, "run_g01_rp_close")) if e["module_id"] == "_uninstaller"]


def test_review_restore_point_label_follows_the_only_destructive_tick(qtbot, tmp_path, monkeypatch):
    from portablefix import i18n
    from portablefix.gui.batch_review import BatchReviewDialog

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_rp_flip")
    texts = []

    def capture(self):
        # With a read-only SAFE check beside it, the DESTRUCTIVE action is the
        # only reason for a restore point - unticked, none is planned.
        texts.append(self.restore_point_label.text())
        self.destructive_checkboxes["wipe_thing"].setChecked(True)
        texts.append(self.restore_point_label.text())
        self.cancel_button.click()
        return self.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", capture)
    _check(window, "wipe_thing", "look_thing")
    window.run_selected_actions()

    assert texts == [
        i18n.translate("review_restore_point_no", "en"), i18n.translate("review_restore_point_yes", "en"),
    ]


STRESSING_REVIEW_YAML = REVIEW_BATCH_YAML + """
  - id: defrag_thing
    label_sk: "Defrag vec"
    label_en: "Defrag thing"
    risk: MODERATE
    command: "Write-Output 'defrag-ran'"
    stresses_disk: true
"""


def _cancel_a_hung_disk_probe(qtbot, tmp_path, monkeypatch, how, release_on_close=False):
    # A hung storage stack: the probe blocks until released. The GUI event
    # loop keeps running (the busy dialog's Cancel is clickable), Cancel
    # aborts the batch before the review screen and says so in the audit
    # log, and the abandoned worker is still waited for on close.
    import threading

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QProgressDialog, QPushButton

    from portablefix import preflight
    from portablefix.gui.main_window import _thread_running

    release = threading.Event()
    started = threading.Event()

    def hung_disk():
        started.set()
        release.wait(30)
        return []

    probes = preflight.Probes(is_admin=lambda: True, pending_reboot=lambda: [], disk_health=hung_disk)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_disk_cancel", probes=probes,
                            yaml=STRESSING_REVIEW_YAML)
    monkeypatch.setattr(window, "_ask_batch_review", lambda review: pytest.fail("no review screen after Cancel"))
    ticks = []

    def click_cancel():
        # Runs on the GUI thread while the probe is still blocked.
        ticks.append(started.is_set())
        [dialog] = [d for d in window.findChildren(QProgressDialog) if d.isVisible()]
        if how == "button":
            dialog.findChild(QPushButton).click()
        else:
            dialog.reject()  # what Esc and the title bar's close do

    QTimer.singleShot(200, click_cancel)
    _check(window, "defrag_thing")

    window.run_selected_actions()

    assert ticks == [True]
    assert not window._batch_active and window._queue == []
    log_path = audit_log_path(tmp_path, "run_review_disk_cancel")
    assert _executed_action_ids(log_path) == []
    [event] = _system_events(log_path, "batch_review")
    assert event["decision"] == "cancelled"
    assert "disk health check cancelled" in event["output"]
    [runner] = window._disk_health_runners
    assert runner.isRunning()
    if release_on_close:
        # closeEvent blocks the GUI thread in QThread.wait(), so the probe
        # is released from a plain thread while close() is already waiting.
        # Let the background info runners (sysinfo, VPN) finish first - their
        # own waits in closeEvent would otherwise outlast the release and
        # hide a missing wait for the probe.
        qtbot.waitUntil(lambda: not any(
            _thread_running(v) for k, v in vars(window).items() if k.endswith("_runner")), timeout=10_000)
        threading.Timer(0.3, release.set).start()
        window.close()
        # Had close() returned without waiting, the runner would still be
        # alive here and Qt would abort on destroying it.
        assert release.is_set()
        assert not _thread_running(runner)
    else:
        release.set()
        qtbot.waitUntil(lambda: not _thread_running(runner), timeout=10_000)


def test_disk_health_probe_keeps_the_gui_responsive_and_cancel_stops_the_batch(qtbot, tmp_path, monkeypatch):
    _cancel_a_hung_disk_probe(qtbot, tmp_path, monkeypatch, "button")


def test_disk_health_probe_dialog_escape_also_stops_the_batch(qtbot, tmp_path, monkeypatch):
    _cancel_a_hung_disk_probe(qtbot, tmp_path, monkeypatch, "escape")


def test_disk_health_probe_that_raises_is_unknown_and_the_batch_runs(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight

    def broken_probe():
        raise RuntimeError("WMI exploded")

    probes = preflight.Probes(is_admin=lambda: True, pending_reboot=lambda: [], disk_health=broken_probe)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_disk_raise", probes=probes,
                            yaml=STRESSING_REVIEW_YAML)
    reviews = _answer_review(monkeypatch)
    _check(window, "defrag_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert [i.code for i in reviews[0].review.preflight.blockers] == []
    assert _executed_action_ids(audit_log_path(tmp_path, "run_review_disk_raise")) == ["defrag_thing"]


def test_close_waits_for_an_abandoned_disk_health_probe(qtbot, tmp_path, monkeypatch):
    # closeEvent must wait for every disk probe thread it may leave behind
    # (Qt aborts the process on a destroyed running QThread).
    _cancel_a_hung_disk_probe(qtbot, tmp_path, monkeypatch, "button", release_on_close=True)


def test_close_waits_long_enough_for_a_killed_disk_health_probe():
    # The wait must cover PowerShell's timeout plus the pipe drain after
    # kill() - too long to exercise for real, so check the budget.
    import inspect

    from portablefix import disk_health

    source = inspect.getsource(MainWindow.closeEvent)
    assert "self._disk_health_runners" in source
    assert "disk_health.PROBE_TIMEOUT_SEC + disk_health.KILL_DRAIN_TIMEOUT_SEC" in source
    assert disk_health.KILL_DRAIN_TIMEOUT_SEC > 0


# --- G03: restart-aware batches ------------------------------------------------

RESTART_YAML = """
module_id: m02_cleanup
category: CLEANUP
actions:
  - id: offline_thing
    label_sk: "Offline sken"
    label_en: "Offline scan"
    risk: REQUIRES_REBOOT
    restarts_pc: true
    changes_system: false
    command: "Write-Output 'offline-ran'"
    preview_command: "Write-Output 'offline-preview'"
  - id: look_thing
    label_sk: "Pozriet"
    label_en: "Look thing"
    risk: SAFE
    command: "Write-Output 'look-ran'"
  - id: sched_thing
    label_sk: "Naplanovat"
    label_en: "Schedule thing"
    risk: REQUIRES_REBOOT
    restart_before_next: true
    changes_system: false
    command: "Write-Output 'sched-ran'"
  - id: tweak_thing
    label_sk: "Uprava"
    label_en: "Tweak thing"
    risk: MODERATE
    changes_system: false
    command: "Write-Output 'tweak-ran'"
    undo_command: "Write-Output 'undo-tweak'"
  - id: late_thing
    label_sk: "Neskor"
    label_en: "Late thing"
    risk: SAFE
    command: "Write-Output 'late-ran'"
"""


class _RecordingKeepAwake:
    def __init__(self):
        self.calls = []
        self.active = False

    def acquire(self):
        if not self.active:
            self.calls.append("acquire")
        self.active = True

    def release(self):
        if self.active:
            self.calls.append("release")
        self.active = False


def _restart_window(qtbot, tmp_path, monkeypatch, run_id, yaml=RESTART_YAML, dry_run=False):
    window = _review_window(qtbot, tmp_path, monkeypatch, run_id, dry_run=dry_run, yaml=yaml)
    window._keep_awake = _RecordingKeepAwake()
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    return window


def test_restarting_action_runs_last_after_the_report_and_undo_are_written(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_restart_last")
    reviews = _answer_review(monkeypatch)
    seen_at_dispatch = {}
    real_dispatch = window._dispatch_action

    def spy(module, action):
        if action.id == "offline_thing" and "offline_thing" in window._pre_restart_prepared:
            seen_at_dispatch["reports"] = sorted(p.name for p in (tmp_path / "Reports").glob("*.html"))
            seen_at_dispatch["undo"] = window._undo_script_path.read_text(encoding="utf-8")
        real_dispatch(module, action)

    monkeypatch.setattr(window, "_dispatch_action", spy)
    # Ticked first in the list, but it must run after everything else.
    _check(window, "offline_thing", "look_thing", "tweak_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_restart_last")
    assert _executed_action_ids(log_path) == ["look_thing", "tweak_thing", "offline_thing"]
    # Report and undo.ps1 existed before the restarting action was started.
    assert len(seen_at_dispatch["reports"]) == 1
    assert "undo-tweak" in seen_at_dispatch["undo"]
    kinds = [(e["module_id"], e["action_id"]) for e in _audit_entries(log_path)]
    assert kinds.index(("_system", "restart_pending")) < kinds.index(("m02_cleanup", "offline_thing"))
    [html] = (tmp_path / "Reports").glob("*.html")
    assert window._t("report_restart_immediate") in html.read_text(encoding="utf-8")
    [pending] = _system_events(log_path, "restart_pending")
    assert pending["subject"] == "m02_cleanup/offline_thing"
    # The review screen said so.
    notes = reviews[0].review.notes
    assert any("Offline scan" in n and "last" in n for n in notes), notes
    assert [label.text() for label in reviews[0].note_labels] == list(notes)
    # Nothing was queued behind it, so there is nothing to continue.
    assert not batch_resume.resume_path(tmp_path).exists()
    assert window._keep_awake.calls == ["acquire", "release"]


def test_restarting_action_in_dry_run_only_moves_last(qtbot, tmp_path, monkeypatch):
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_restart_dry", dry_run=True)
    monkeypatch.setattr(window, "_prepare_for_restart", lambda m, a: pytest.fail("a preview restarts nothing"))
    _check(window, "offline_thing", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_restart_dry")
    assert _executed_action_ids(log_path) == ["look_thing", "offline_thing"]
    assert "offline-preview" in window.console.toPlainText()
    assert _system_events(log_path, "restart_pending") == []


def test_batch_keeps_the_pc_awake_until_its_report_is_written(qtbot, tmp_path, monkeypatch):
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_keep_awake")
    _answer_review(monkeypatch)
    states = []
    real_finished = window._on_action_finished

    def spy(*args, **kwargs):
        states.append(window._keep_awake.active)
        real_finished(*args, **kwargs)

    monkeypatch.setattr(window, "_on_action_finished", spy)
    _check(window, "look_thing", "late_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert states == [True, True]
    assert window._keep_awake.calls == ["acquire", "release"]


def test_close_releases_the_keep_awake(qtbot, tmp_path, monkeypatch):
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_keep_awake_close")
    window._keep_awake.acquire()
    window.close()
    assert window._keep_awake.calls == ["acquire", "release"]


def test_keep_awake_default_calls_set_thread_execution_state(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    calls = []
    monkeypatch.setattr(batch_resume, "_default_execution_state_setter", lambda: calls.append)
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_keep_awake_default")
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    _check(window, "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert calls == [batch_resume.ES_CONTINUOUS | batch_resume.ES_SYSTEM_REQUIRED, batch_resume.ES_CONTINUOUS]


def test_batch_stops_after_a_restart_first_action_and_saves_the_rest(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_restart_split")
    window._job_client = "Klient s.r.o."
    reviews = _answer_review(monkeypatch)
    notified = []
    monkeypatch.setattr(window, "_notify_restart_needed", lambda: notified.append(window._restart_needed_after))
    _check(window, "look_thing", "sched_thing", "tweak_thing", "late_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_restart_split")
    assert _executed_action_ids(log_path) == ["look_thing", "sched_thing"]
    pending = batch_resume.load_pending(tmp_path)
    assert pending.run_id == "run_restart_split" and pending.action_ids == ["tweak_thing", "late_thing"]
    assert pending.restart_after == "sched_thing" and pending.dry_run is False
    assert pending.job["client"] == "Klient s.r.o."
    [event] = _system_events(log_path, "restart_pending")
    assert "tweak_thing, late_thing" in event["output"]
    assert notified == ["sched_thing"]
    # The review listed what waits for the restart.
    waits = [n for n in reviews[0].review.notes if "wait for the restart" in n]
    assert len(waits) == 1 and "Tweak thing, Late thing" in waits[0]
    # The report of the first half is written as usual.
    assert list((tmp_path / "Reports").glob("*run_restart_split.html"))
    assert window._keep_awake.calls == ["acquire", "release"]


def test_restart_needed_notice_names_the_action_and_the_saved_count(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume, i18n

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_restart_notice")
    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(run_id="run_restart_notice", action_ids=["a", "b"]))
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: shown.append(text))
    window._restart_needed_after = "sched_thing"

    window._notify_restart_needed()

    expected = i18n.translate("restart_needed_to_continue", "en").format(action="Schedule thing", count=2)
    assert shown == [expected] and expected in window.console.toPlainText()


def test_failed_restart_first_action_needs_no_restart_and_the_batch_goes_on(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    yaml = RESTART_YAML.replace("\"Write-Output 'sched-ran'\"", "\"Write-Output 'sched-failed'; exit 1\"")
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_restart_split_fail", yaml=yaml)
    _answer_review(monkeypatch)
    monkeypatch.setattr(window, "_notify_restart_needed", lambda: pytest.fail("no restart needed"))
    _check(window, "sched_thing", "late_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert _executed_action_ids(audit_log_path(tmp_path, "run_restart_split_fail")) == ["sched_thing", "late_thing"]
    assert not batch_resume.resume_path(tmp_path).exists()


TWO_RESTARTS_YAML = RESTART_YAML + """
  - id: offline_two
    label_sk: "Offline 2"
    label_en: "Offline two"
    risk: REQUIRES_REBOOT
    restarts_pc: true
    changes_system: false
    command: "Write-Output 'offline-two-ran'"
"""


def test_second_restarting_action_waits_in_the_resume_file(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_two_restarts", yaml=TWO_RESTARTS_YAML)
    _answer_review(monkeypatch)
    _check(window, "offline_two", "offline_thing", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    # Windows went down with the first one: the second never starts here.
    assert _executed_action_ids(audit_log_path(tmp_path, "run_two_restarts")) == ["look_thing", "offline_thing"]
    assert batch_resume.load_pending(tmp_path).action_ids == ["offline_two"]


def test_failed_restarting_action_discards_the_resume_file_and_goes_on(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    yaml = TWO_RESTARTS_YAML.replace("\"Write-Output 'offline-ran'\"", "\"Write-Output 'no-restart'; exit 3\"")
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_two_restarts_fail", yaml=yaml)
    _answer_review(monkeypatch)
    files_at_second = []
    real_prepare = window._prepare_for_restart

    def spy(module, action):
        if action.id == "offline_two":
            files_at_second.append(batch_resume.resume_path(tmp_path).exists())
        real_prepare(module, action)

    monkeypatch.setattr(window, "_prepare_for_restart", spy)
    _check(window, "offline_thing", "offline_two")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window, timeout=30000)

    log_path = audit_log_path(tmp_path, "run_two_restarts_fail")
    assert _executed_action_ids(log_path) == ["offline_thing", "offline_two"]
    # The first one failed, so no restart came: its resume file was gone
    # before the second one started, and nothing is left behind.
    assert files_at_second == [False]
    assert not batch_resume.resume_path(tmp_path).exists()
    assert len(_system_events(log_path, "restart_pending")) == 2


def test_resumed_batch_is_reviewed_again_and_keeps_run_id_and_undo(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(
        run_id="run_resumed", action_ids=["look_thing", "tweak_thing", "gone_thing"], restart_after="sched_thing",
        job={"technician": "Jana", "client": "Novák", "note": ""}, undo_steps=["Write-Output 'undo-first-half'"],
        snapshot_before={"marker": 1},
    ))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resumed")
    reviews = _answer_review(monkeypatch)

    window.resume_batch(batch_resume.load_pending(tmp_path))
    _wait_batch_idle(qtbot, window)

    assert len(reviews) == 1
    assert any("interrupted by a restart" in n for n in reviews[0].review.notes)
    log_path = audit_log_path(tmp_path, "run_resumed")
    assert _executed_action_ids(log_path) == ["look_thing", "tweak_thing"]
    [resumed] = _system_events(log_path, "resumed_after_reboot")
    assert resumed["subject"] == "m02_cleanup/sched_thing"
    [skipped] = _system_events(log_path, "resume_skipped")
    assert "gone_thing" in skipped["output"]
    assert not batch_resume.resume_path(tmp_path).exists()
    undo_text = window._undo_script_path.read_text(encoding="utf-8")
    assert "undo-first-half" in undo_text and "undo-tweak" in undo_text
    # No verified undo.ps1 holds the saved step: it could be planted.
    assert undo.read_run_script(tmp_path, "run_resumed")[1] is None
    assert window._job_client == "Novák" and window._snapshot_before == {"marker": 1}


@pytest.mark.parametrize("why", ["blocked", "unknown_actions"])
def test_a_resume_that_stops_early_keeps_the_first_halfs_undo_steps(qtbot, tmp_path, monkeypatch, why):
    # The window already has the run_id of the first half: a batch started
    # later rewrites that undo.ps1.
    from portablefix import batch_resume

    ids = ["gone_thing"] if why == "unknown_actions" else ["look_thing"]
    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(
        run_id="run_resume_early", action_ids=ids, undo_steps=["Write-Output 'undo-first-half'"],
        irreversible=["first-half irreversible"],
    ))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_early")
    _answer_review(monkeypatch)
    with monkeypatch.context() as m:
        if why == "blocked":
            m.setattr(window, "_batch_start_blocked", lambda: True)
        window.resume_batch(batch_resume.load_pending(tmp_path))
    assert not window._batch_active

    _check(window, "tweak_thing")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    text = window._undo_script_path.read_text(encoding="utf-8")
    assert "undo-first-half" in text and "undo-tweak" in text and "first-half irreversible" in text


def test_resumed_safe_only_batch_still_shows_the_review(qtbot, tmp_path, monkeypatch):
    # A SAFE-only batch normally starts without a review screen - after a
    # restart it never starts unasked.
    from portablefix import batch_resume

    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(run_id="run_resume_safe", action_ids=["look_thing"]))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_safe")
    reviews = _answer_review(monkeypatch, accept=False)

    window.resume_batch(batch_resume.load_pending(tmp_path))

    assert len(reviews) == 1 and not window._batch_active
    assert _executed_action_ids(audit_log_path(tmp_path, "run_resume_safe")) == []
    # Cancelled on review: kept for another try (until it goes stale).
    assert batch_resume.resume_path(tmp_path).exists()
    assert window._action_checkboxes["look_thing"].isChecked()
    assert window._resuming is None and window._keep_awake.calls == []


UNDO_AFTER_SAVE_YAML = RESTART_YAML + """
  - id: tweak2
    label_sk: "Uprava 2"
    label_en: "Tweak two"
    risk: MODERATE
    changes_system: false
    command: "Write-Output 'tweak2-ran'"
    undo_command: "Write-Output 'undo-tweak2'"
"""


def _second_window(qtbot, tmp_path, monkeypatch, run_id, dry_run=False):
    # The next start of PortableFix on the same stick: modules already there.
    from portablefix import preflight

    window = MainWindow(
        assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=dry_run),
        is_admin=True, run_id=run_id,
    )
    qtbot.addWidget(window)
    healthy = preflight.Probes(
        power=lambda: preflight.PowerStatus(on_battery=False, percent=100),
        pending_reboot=lambda: [],
        system_free_bytes=lambda: 100 * 1024**3,
        is_admin=lambda: True,
        busy_tasks=lambda: [],
    )
    monkeypatch.setattr(window, "_preflight_probes", lambda: healthy)
    window._keep_awake = _RecordingKeepAwake()
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    return window


def test_undo_steps_added_after_the_resume_save_survive_the_resume(qtbot, tmp_path, monkeypatch):
    # The window that saved the rest of a batch runs another batch under the
    # same run_id before the restart: its undo steps must reach the resume
    # file, or the continued batch rewrites undo.ps1 without them.
    from portablefix import batch_resume

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_undo_sync", yaml=UNDO_AFTER_SAVE_YAML)
    _answer_review(monkeypatch)
    monkeypatch.setattr(window, "_notify_restart_needed", lambda: None)
    _check(window, "sched_thing", "tweak2")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    assert batch_resume.load_pending(tmp_path).action_ids == ["tweak2"]

    window._apply_selection(list(window._action_checkboxes), "none")
    _check(window, "tweak_thing")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    assert "undo-tweak" in window._undo_script_path.read_text(encoding="utf-8")
    assert batch_resume.load_pending(tmp_path).undo_steps == ["Write-Output 'undo-tweak'"]

    second = _second_window(qtbot, tmp_path, monkeypatch, "run_undo_sync")
    second.resume_batch(batch_resume.load_pending(tmp_path))
    _wait_batch_idle(qtbot, second)

    text = second._undo_script_path.read_text(encoding="utf-8")
    assert "undo-tweak2" in text and "'undo-tweak'" in text
    # The saved steps are those of the verified script, so the new one is too.
    assert undo.read_run_script(tmp_path, "run_undo_sync")[1]


def test_resume_that_switches_dry_run_says_so_on_the_review(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume, i18n

    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(run_id="run_resume_mode", action_ids=["look_thing"]))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_mode", dry_run=True)
    reviews = _answer_review(monkeypatch, accept=False)

    window.resume_batch(batch_resume.load_pending(tmp_path))

    note = i18n.translate("review_note_resumed_real_run", "en")
    assert note in reviews[0].review.notes
    assert note in window.console.toPlainText()
    assert window.settings.dry_run is False
    assert window._resume_mode_note == ""


def test_resume_in_the_same_mode_adds_no_mode_note(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume, i18n

    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(run_id="run_resume_same", action_ids=["look_thing"]))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_same")
    reviews = _answer_review(monkeypatch, accept=False)

    window.resume_batch(batch_resume.load_pending(tmp_path))

    assert i18n.translate("review_note_resumed_real_run", "en") not in reviews[0].review.notes


def test_resume_rebases_hive_backups_and_reports_a_missing_one(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume, i18n

    present = tmp_path / "Backups" / "run_resume_hive" / "hives-1"
    present.mkdir(parents=True)
    batch_resume.save_pending(tmp_path, batch_resume.PendingBatch(
        run_id="run_resume_hive", action_ids=["look_thing"],
        hive_backups=[str(Path("Backups") / "run_resume_hive" / "hives-1"), str(Path("Backups") / "run_resume_hive" / "hives-2")],
    ))
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_hive")
    _answer_review(monkeypatch, accept=False)

    window.resume_batch(batch_resume.load_pending(tmp_path))

    gone = tmp_path / "Backups" / "run_resume_hive" / "hives-2"
    assert window._hive_backups == [present, gone]
    [event] = _system_events(audit_log_path(tmp_path, "run_resume_hive"), "resume_hive_backup_missing")
    assert str(gone) in event["output"] and str(present) not in event["output"]
    assert i18n.translate("resume_hive_backup_missing", "en").format(paths=str(gone)) in window.console.toPlainText()


# --- G10: declarative ops actions --------------------------------------------

OPS_YAML = r"""
module_id: m02_cleanup
category: REPAIR
actions:
  - id: ops_tweak
    label_sk: "Uprava registra"
    label_en: "Registry tweak"
    risk: MODERATE
    ops:
      - reg_set: {path: 'HKLM\SOFTWARE\PortableFixTest', name: Level, type: DWord, value: 2}
"""


def _ops_window(qtbot, tmp_path, monkeypatch, run_id, state: str | None, exit_code: int = 0):
    """An ops action whose command stands in for the generated one (which
    would read the real registry): it saves `state` where the executor's
    $__pfOpsState prefix says, then exits with `exit_code`."""
    window = _review_window(qtbot, tmp_path, monkeypatch, run_id, yaml=OPS_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    _, action = window._find_action("ops_tweak")
    # pfx.exe reads the action from its file and would not see the stand-in
    # (ops in Rust: the differential tests of pfx-core).
    monkeypatch.setattr(window, "_engine_job", lambda *args, **kwargs: None)
    save = ""
    if state is not None:
        source = tmp_path / "prepared_state.json"
        source.write_text(state, encoding="utf-8")
        quoted = str(source).replace("'", "''")
        save = (
            "[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($__pfOpsState)); "
            f"[IO.File]::Copy('{quoted}', $__pfOpsState); "
        )
    action.command = f"if (-not $__pfOpsState) {{ exit 42 }}; {save}Write-Output 'ops-ran'; exit {exit_code}"
    return window, action


def _ops_state(existed: bool, value=None) -> str:
    return json.dumps({
        "version": 1, "action": "ops_tweak", "user": None, "sid": None,
        "entries": [{
            "i": 0, "op": "reg_set", "key": "HKLM\\SOFTWARE\\PortableFixTest", "name": "Level", "existed": existed,
            "kind": "DWord" if existed else None, "value": value, "missing_from": None,
        }],
    })


def test_ops_action_undo_is_generated_from_the_state_it_captured(qtbot, tmp_path, monkeypatch):
    window, action = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_undo", _ops_state(True, 7))
    reviews = _answer_review(monkeypatch)
    _check(window, "ops_tweak")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert "ops-ran" in window.console.toPlainText()
    # Not "no undo" on the review screen: the undo is made after the run.
    [item] = reviews[0].review.items
    assert item.irreversible is False
    state_path = tmp_path / "Backups" / "run_ops_undo" / "state" / "ops_tweak.json"
    assert state_path.is_file()
    undo_text = (tmp_path / "Backups" / "run_ops_undo" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert f"# ops_tweak: restores the state captured just before it ran ({state_path})" in undo_text
    assert "-Name 'Level' -Value ([int32]'7') -PropertyType DWord" in undo_text
    assert "NOT reversible" not in undo_text
    assert window._ops_state_paths == {}


def test_ops_action_run_twice_keeps_both_captures_newest_undo_first(qtbot, tmp_path, monkeypatch):
    window, action = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_twice", _ops_state(True, 7))
    _answer_review(monkeypatch)
    for _ in range(2):
        _check(window, "ops_tweak")
        window.run_selected_actions()
        _wait_batch_idle(qtbot, window)
    state_dir = tmp_path / "Backups" / "run_ops_twice" / "state"
    assert sorted(p.name for p in state_dir.iterdir()) == ["ops_tweak-2.json", "ops_tweak.json"]
    undo_text = (tmp_path / "Backups" / "run_ops_twice" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert undo_text.index("ops_tweak-2.json") < undo_text.index("ops_tweak.json)")


def test_ops_action_refused_before_capturing_adds_no_undo_and_no_irreversible_note(qtbot, tmp_path, monkeypatch):
    window, _ = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_refused", None, exit_code=1)
    _answer_review(monkeypatch)
    _check(window, "ops_tweak")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert window._undo_steps == [] and window._irreversible_actions == []


def test_ops_action_failing_after_the_capture_still_gets_its_undo(qtbot, tmp_path, monkeypatch):
    window, _ = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_partial", _ops_state(False), exit_code=1)
    _answer_review(monkeypatch)
    _check(window, "ops_tweak")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    [step] = window._undo_steps
    assert "Remove-ItemProperty -LiteralPath 'Registry::HKEY_LOCAL_MACHINE\\SOFTWARE\\PortableFixTest' -Name 'Level'" in step
    assert window._irreversible_actions == []


def test_ops_action_with_an_unusable_state_is_listed_as_not_reversible(qtbot, tmp_path, monkeypatch):
    window, _ = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_broken", "{not json")
    _answer_review(monkeypatch)
    _check(window, "ops_tweak")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert window._undo_steps == []
    undo_text = (tmp_path / "Backups" / "run_ops_broken" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "NOT reversible" in undo_text and "Registry tweak (ops_tweak)" in undo_text
    assert "could not be read" in undo_text


def test_ops_action_dry_run_previews_without_a_state_file(qtbot, tmp_path, monkeypatch):
    window, action = _ops_window(qtbot, tmp_path, monkeypatch, "run_ops_dry", _ops_state(True, 7))
    window.settings.dry_run = True
    _answer_review(monkeypatch)
    # The generated preview reads the real registry - stand in for it too.
    action.preview_command = "if ($__pfOpsState) { exit 42 }; Write-Output 'ops-preview'"
    _check(window, "ops_tweak")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert "ops-preview" in window.console.toPlainText()
    assert "ops-ran" not in window.console.toPlainText()
    assert not (tmp_path / "Backups" / "run_ops_dry" / "state").exists()
    assert window._undo_steps == []


def test_ops_action_detail_panel_shows_what_undo_restores(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPlainTextEdit

    from portablefix import i18n

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_ops_detail", yaml=OPS_YAML)
    window._action_detail_toggles["ops_tweak"].click()
    command_text, undo_text = [
        w.toPlainText() for w in window._action_detail_panels["ops_tweak"].findChildren(QPlainTextEdit)
    ]
    # The ops, not the generated engine script.
    assert command_text == "reg_set HKLM\\SOFTWARE\\PortableFixTest\\Level = 2 (DWord)"
    assert undo_text == i18n.translate("action_detail_ops_undo", "en")


def test_ops_action_search_matches_its_ops_not_the_generated_engine(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_ops_search", yaml=OPS_YAML)
    _, action = window._find_action("ops_tweak")
    # The engine names every op kind; a registry-only action must not match them.
    assert "ScheduledTask" in action.command and "sc.exe" in action.command
    haystack = window._action_search_haystack(action)
    assert "scheduledtask" not in haystack and "sc.exe" not in haystack
    assert "portablefixtest\\level" in haystack


# --- research G15: silent uninstall, two queues, msiexec exit codes ---------------------------

_G15_GUID_A = "{AAAAAAAA-1111-2222-3333-444444444444}"
_G15_GUID_B = "{BBBBBBBB-1111-2222-3333-444444444444}"


def _g15_msi_program(name, guid):
    import dataclasses

    return dataclasses.replace(
        _fake_installed_program(name, plain=f"MsiExec.exe /I{guid}"), windows_installer=True,
    )


def _g15_wait_for_uninstall(qtbot, window, card, log_path, count):
    from portablefix.gui.main_window import _thread_running

    # Idle again. Not the primary button: with nothing left ticked it stays disabled.
    idle = _tool_page(card).select_shown_button

    def done() -> bool:
        entries = [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]
        return idle.isEnabled() and len(entries) == count

    qtbot.waitUntil(done, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    return [e for e in _audit_entries(log_path) if e["module_id"] == "_uninstaller"]


def test_uninstaller_dry_run_shows_both_queues_and_the_msi_silent_command(qtbot, tmp_path, monkeypatch):
    from portablefix import uninstaller

    msi = _g15_msi_program("Msi App", _G15_GUID_A)
    loud = _fake_installed_program("Loud App", plain="loud.exe")
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g15_dry", [msi, loud], dry_run=True)

    _panel_checkbox(card, "Msi App").setChecked(True)
    _panel_checkbox(card, "Loud App").setChecked(True)
    _primary_button(card).click()

    console_text = _panel_console_text(card)
    assert window._t("uninstaller_queue_interactive_heading").format(count=1, programs="Loud App") in console_text
    assert window._t("uninstaller_queue_silent_heading").format(
        count=1, programs="Msi App", minutes=uninstaller.UNINSTALL_TIMEOUT_SEC // 60,
    ) in console_text
    entries = [e for e in _audit_entries(audit_log_path(tmp_path, "run_g15_dry")) if e["module_id"] == "_uninstaller"]
    # Interactive queue first, then the silent one.
    assert [e["action_id"] for e in entries] == ["Loud App", "Msi App"]
    msi_command = entries[1]["command"]
    log_file = tmp_path / "Logs" / "run_g15_dry_msi" / f"msi_uninstall_{_G15_GUID_A.strip('{}')}.log"
    assert f"msiexec.exe /x {_G15_GUID_A} /qn /norestart /l*v" in msi_command
    assert str(log_file) in msi_command
    # The registry's "MsiExec.exe /I{...}" (maintenance dialog) never runs.
    assert "/I{" not in msi_command
    assert all(e["dry_run"] is True for e in entries)
    assert entries[0]["command"] == "loud.exe"


def test_uninstaller_confirm_names_each_queue_and_runs_interactive_first_without_timeout(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, uninstall_plan, uninstaller

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    inno = _fake_installed_program("Inno App", plain=r"C:\App\unins000.exe")
    loud = _fake_installed_program("Loud App", plain="loud.exe")
    seen = []

    def fake_uninstall(program, timeout_sec=None, plan=None):
        seen.append((program.name, timeout_sec, plan.command))
        return uninstall_plan.UninstallResult(True, "", 0, uninstall_plan.OUTCOME_OK)

    monkeypatch.setattr(uninstaller, "uninstall_program", fake_uninstall)
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g15_queues", [inno, loud], dry_run=False)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)

    _panel_checkbox(card, "Inno App").setChecked(True)
    _panel_checkbox(card, "Loud App").setChecked(True)
    _primary_button(card).click()
    log_path = audit_log_path(tmp_path, "run_g15_queues")
    entries = _g15_wait_for_uninstall(qtbot, window, card, log_path, 2)

    lines = shown[0].splitlines()
    interactive_marker = window._t("uninstaller_confirm_interactive_marker")
    silent_marker = window._t("uninstaller_confirm_silent_marker")
    assert any("Loud App" in line and interactive_marker in line and silent_marker not in line for line in lines)
    assert any(
        "Inno App" in line and silent_marker in line and window._t("uninstaller_kind_inno") in line for line in lines
    )
    assert window._t("uninstaller_confirm_queues_note").format(
        minutes=uninstaller.UNINSTALL_TIMEOUT_SEC // 60,
    ) in shown[0]
    inno_command = r"C:\App\unins000.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
    # The interactive one first and with no timeout; the silent one keeps it.
    assert seen == [("Loud App", None, "loud.exe"), ("Inno App", uninstaller.UNINSTALL_TIMEOUT_SEC, inno_command)]
    assert {e["action_id"]: e["command"] for e in entries} == {"Loud App": "loud.exe", "Inno App": inno_command}
    assert all(e["warning_text"] == shown[0] for e in entries)
    console_text = _panel_console_text(card)
    assert window._t("uninstaller_queue_interactive_heading").format(count=1, programs="Loud App") in console_text


def test_uninstaller_msi_busy_keeps_the_row_and_reboot_required_is_shown(qtbot, tmp_path, monkeypatch):

    from portablefix import restore_point, uninstall_plan, uninstaller

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    busy = _g15_msi_program("Busy App", _G15_GUID_A)
    reboot = _g15_msi_program("Reboot App", _G15_GUID_B)
    results = {
        "Busy App": uninstall_plan.UninstallResult(
            False, "msiexec 1618: another installation is in progress", 1618, uninstall_plan.OUTCOME_BUSY_RETRY,
        ),
        "Reboot App": uninstall_plan.UninstallResult(
            True, "msiexec 3010: uninstalled", 3010, uninstall_plan.OUTCOME_REBOOT_REQUIRED,
        ),
    }
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: results[p.name])
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g15_codes", [busy, reboot], dry_run=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)

    _panel_checkbox(card, "Busy App").setChecked(True)
    _panel_checkbox(card, "Reboot App").setChecked(True)
    _primary_button(card).click()
    entries = _g15_wait_for_uninstall(qtbot, window, card, audit_log_path(tmp_path, "run_g15_codes"), 2)

    console_text = _panel_console_text(card)
    assert window._t("uninstaller_outcome_busy_retry") in console_text
    assert window._t("uninstaller_outcome_reboot_required") in console_text
    by_name = {e["action_id"]: e for e in entries}
    assert by_name["Busy App"]["exit_code"] == 1 and "1618" in by_name["Busy App"]["output"]
    assert by_name["Reboot App"]["exit_code"] == 0 and "3010" in by_name["Reboot App"]["output"]
    # 1618: still installed - the row stays for a retry; 3010: removed.
    qtbot.waitUntil(lambda: not any(cb.text().startswith("Reboot App") for cb in _panel_rows(card)))
    assert any(cb.text().startswith("Busy App") for cb in _panel_rows(card))


def test_uninstaller_unsafe_batch_command_is_named_and_never_runs(qtbot, tmp_path, monkeypatch):
    # A .bat whose registry arguments carry "&": cmd.exe would act on it, so
    # DRY-RUN and the confirmation say it will not run, and the runner
    # reports it without starting anything.
    from portablefix import uninstaller

    unsafe = _fake_installed_program("Bat App", plain=r'"C:\App\remove.bat" & calc')
    monkeypatch.setattr(uninstaller, "UninstallRunner", _refuse_runner("UninstallRunner"))
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g15_unsafe_dry", [unsafe], dry_run=True)
    _panel_checkbox(card, "Bat App").setChecked(True)
    _primary_button(card).click()
    assert f"[DRY-RUN] Bat App: {window._t('uninstaller_unsafe_command')}" in _panel_console_text(card)


def test_uninstaller_unsafe_batch_command_is_refused_in_the_confirmation_and_the_run(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point, uninstall_plan, uninstaller

    unsafe = _fake_installed_program("Bat App", plain=r'"C:\App\remove.bat" & calc')
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: (True, ""))
    started = []

    def uninstall_without_starting(program, timeout_sec=None, plan=None):
        # The real execute_plan, with a process launcher that only records.
        return uninstall_plan.execute_plan(plan, timeout_sec, run=lambda *a, **k: started.append(a))

    monkeypatch.setattr(uninstaller, "uninstall_program", uninstall_without_starting)
    window, card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_g15_unsafe", [unsafe], dry_run=False)
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: shown.append(text) or QMessageBox.Yes)
    _panel_checkbox(card, "Bat App").setChecked(True)
    _primary_button(card).click()
    [entry] = _g15_wait_for_uninstall(qtbot, window, card, audit_log_path(tmp_path, "run_g15_unsafe"), 1)
    assert any("Bat App" in line and window._t("uninstaller_unsafe_command") in line for line in shown[0].splitlines())
    assert entry["exit_code"] == 1 and entry["command"] == "" and started == []
    assert window._t("uninstaller_outcome_unsafe_command") in _panel_console_text(card)


ITEMS_YAML = """
module_id: m02_cleanup
category: CLEANUP
actions:
  - id: pick_things
    label_sk: "Vybrat veci"
    label_en: "Pick things"
    risk: MODERATE
    items_command: 'Write-Output ''listing...''; Write-Output ''{"id":"a","label":"Alpha"}''; Write-Output ''{"id":"b","label":"Beta","detail":"C:\\\\b.exe"}'''
    command: 'foreach ($i in $__pfItems) { Write-Output (''<'' + $i + ''>''); Write-Output (''PFJSON:{"undo":{"id":"'' + $i + ''","prior":{"n":7}}}'') }'
    undo_command: 'Write-Output (''undo '' + $__pfItem + '' '' + $__pfPrior.n)'
"""


def test_per_item_action_runs_on_the_picked_items_only_with_one_undo_line_each(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_items", yaml=ITEMS_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    reviews = _answer_review(monkeypatch)
    offered = []

    def ask(action, listed):
        offered.append([(i.id, i.label, i.detail) for i in listed])
        return ["b"]

    monkeypatch.setattr(window, "_ask_items", ask)
    _check(window, "pick_things")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert offered == [[("a", "Alpha", ""), ("b", "Beta", "C:\\b.exe")]]
    assert any("items picked (1): b" in note for note in reviews[0].review.notes)
    console = window.console.toPlainText()
    assert "<b>" in console and "<a>" not in console and "PFJSON" not in console
    [entry] = [e for e in _audit_entries(audit_log_path(tmp_path, "run_items")) if e["module_id"] != "_system"]
    assert entry["items"] == ["b"] and "PFJSON" not in entry["output"]
    assert (tmp_path / "Backups" / "run_items" / "items" / "pick_things.txt").read_text(encoding="utf-8") == "b\n"
    undo_text = (tmp_path / "Backups" / "run_items" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "$__pfItem = 'b'; $__pfPrior = @{ n = 7 }" in undo_text
    assert "$__pfItem = 'a'" not in undo_text and "NOT reversible" not in undo_text


def test_per_item_action_with_nothing_picked_is_skipped_and_cancel_stops_the_batch(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_items_none", yaml=ITEMS_YAML)
    answers = [[], None]
    monkeypatch.setattr(window, "_ask_items", lambda action, listed: answers.pop(0))
    monkeypatch.setattr(window, "_review_batch", lambda queue, resuming=None: pytest.fail("reviewed an empty batch"))
    for _ in range(2):
        _check(window, "pick_things")
        window.run_selected_actions()
        _wait_batch_idle(qtbot, window)
    assert "no item was picked" in window.console.toPlainText()
    assert _executed_action_ids(audit_log_path(tmp_path, "run_items_none")) == []
    assert answers == []


def test_batch_split_by_a_restart_resumes_with_the_same_item_picks(qtbot, tmp_path, monkeypatch):
    # Research G03 + G05: the picks made before the restart travel in the
    # resume file; the continued batch never shows the checklist again.
    from portablefix import batch_resume

    yaml = RESTART_YAML + ITEMS_YAML.split("actions:\n", 1)[1]
    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_items", yaml=yaml)
    _answer_review(monkeypatch)
    monkeypatch.setattr(window, "_notify_restart_needed", lambda: None)
    asked = []
    monkeypatch.setattr(window, "_ask_items", lambda action, listed: asked.append(action.id) or ["b"])
    _check(window, "sched_thing", "pick_things")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert asked == ["pick_things"]
    log_path = audit_log_path(tmp_path, "run_resume_items")
    assert _executed_action_ids(log_path) == ["sched_thing"]
    pending = batch_resume.load_pending(tmp_path)
    assert pending.action_ids == ["pick_things"] and pending.items == {"pick_things": ["b"]}

    # After the restart: a new window, the same run.
    resumed = _restart_window(qtbot, tmp_path, monkeypatch, "run_resume_items", yaml=yaml)
    reviews = _answer_review(monkeypatch)
    monkeypatch.setattr(resumed, "_ask_items", lambda action, listed: pytest.fail("checklist shown again"))
    resumed.resume_batch(pending)
    _wait_batch_idle(qtbot, resumed)

    assert any("items picked (1): b" in note for note in reviews[0].review.notes)
    entry = [e for e in _audit_entries(log_path) if e["action_id"] == "pick_things"][-1]
    assert entry["items"] == ["b"]
    console = resumed.console.toPlainText()
    assert "<b>" in console and "<a>" not in console


def test_items_dialog_starts_with_nothing_checked(qtbot):
    from portablefix.gui.items_dialog import ItemsDialog
    from portablefix.items import Item

    dialog = ItemsDialog("t", "intro", [Item("a", "A", "d", "MODERATE"), Item("b", "B")],
                         {"select_all": "all", "select_none": "none"})
    qtbot.addWidget(dialog)
    assert dialog.chosen_ids() == []
    row = dialog.list_widget.topLevelItem(0)
    assert [row.text(column) for column in range(3)] == ["A", "d", "MODERATE"]
    dialog._set_all(__import__("PySide6.QtCore", fromlist=["Qt"]).Qt.CheckState.Checked)
    assert dialog.chosen_ids() == ["a", "b"]


CHECK_YAML = """
module_id: m02_cleanup
category: CLEANUP
actions:
  - id: set_thing
    label_sk: "Nastavit vec"
    label_en: "Set thing"
    risk: MODERATE
    check_command: "Write-Output 'APPLIED'"
    command: "Write-Output 'set-thing-ran'"
    undo_command: "Write-Output 'undo-set-thing'"
  - id: other_thing
    label_sk: "Ina vec"
    label_en: "Other thing"
    risk: MODERATE
    check_command: "Write-Output 'NOT_APPLIED'"
    command: "Write-Output 'other-thing-ran'"
"""


def test_batch_skips_an_already_applied_action_and_records_the_skip(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_check_skip", yaml=CHECK_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    _answer_review(monkeypatch)
    _check(window, "set_thing", "other_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    console = window.console.toPlainText()
    assert "set-thing-ran" not in console and "other-thing-ran" in console
    entries = {e["action_id"]: e for e in _audit_entries(audit_log_path(tmp_path, "run_check_skip")) if e["module_id"] != "_system"}
    assert entries["set_thing"]["decision"] == "already_applied" and entries["set_thing"]["exit_code"] == 0
    assert entries["other_thing"]["decision"] == ""
    # Nothing changed, so nothing to undo; the other action ran for real.
    undo_text = (tmp_path / "Backups" / "run_check_skip" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "undo-set-thing" not in undo_text
    # other_thing ran and was checked again (its stub check still answers
    # NOT_APPLIED) - the state after the run is what the snapshot keeps.
    assert window._check_results == {"set_thing": "APPLIED", "other_thing": "NOT_APPLIED"}
    assert window._action_status_labels["set_thing"].text() == "already set – skipped"
    report_json = next((tmp_path / "Reports").glob("*_run_check_skip.json"))
    actions = {a["action_id"]: a for a in json.loads(report_json.read_text(encoding="utf-8"))["actions"]}
    assert actions["set_thing"]["already_applied"] is True and actions["other_thing"]["already_applied"] is False


def test_opening_a_category_fills_the_check_chips_in_the_background(qtbot, tmp_path, monkeypatch):
    from portablefix.models import ModuleCategory

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_check_chips", yaml=CHECK_YAML)
    assert window._action_check_chips["set_thing"].text() == ""
    window.category_list.setCurrentRow(window._categories_order.index(ModuleCategory.CLEANUP))
    qtbot.waitUntil(lambda: len(window._check_results) == 2, timeout=20000)
    assert window._check_results == {"set_thing": "APPLIED", "other_thing": "NOT_APPLIED"}
    assert window._action_check_chips["set_thing"].text() == "✓ already set"
    assert window._action_check_chips["other_thing"].text() == "not set"
    # Checked once per session - opening the category again starts nothing.
    window.category_list.setCurrentRow(0)
    window.category_list.setCurrentRow(window._categories_order.index(ModuleCategory.CLEANUP))
    assert window._check_queue == [] and not window._check_pending


def test_user_modules_actions_get_a_custom_badge(qtbot, tmp_path):
    # Research G32: actions from UserModules/ load next to the shipped ones
    # and are badged as the shop's own.
    from PySide6.QtWidgets import QLabel

    _write_module(tmp_path, "m02_cleanup", "CLEANUP", "clean_action")
    shop = tmp_path / "UserModules"
    _write_module(shop, "shop_tools", "CLEANUP", "shop_action")
    (shop / "Modules" / "shop_tools").rename(shop / "shop_tools")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en"), is_admin=True,
                        run_id="run_custom")
    qtbot.addWidget(window)

    def badges(action_id):
        row = window._action_checkboxes[action_id].parentWidget()
        return [label.text() for label in row.findChildren(QLabel) if label.objectName() == "riskBadge"]

    assert badges("shop_action") == ["● Safe", "custom"]
    assert badges("clean_action") == ["● Safe"]


# --- research-design-additions items 2, 6, 7, 9, 15 ---------------------------


def test_console_severity_sniffs_error_warning_and_success_lines():
    from portablefix.gui.main_window import _console_severity

    assert _console_severity("ERROR: Access is denied.") == "error"
    assert _console_severity("    + FullyQualifiedErrorId : PathNotFound") == "error"
    assert _console_severity("Scan finished, no errors found.") is None
    assert _console_severity("WARNING: Restart pending") == "warning"
    assert _console_severity("Removed 12 files successfully") == "success"
    assert _console_severity("Freed 120 MB") is None


def _block_colors(console) -> list[tuple[str, str]]:
    from PySide6.QtGui import QTextFormat

    doc = console.document()
    out = []
    block = doc.begin()
    while block.isValid():
        fmt = block.begin().fragment().charFormat()
        out.append((block.text(), fmt.foreground().color().name() if fmt.hasProperty(QTextFormat.Property.ForegroundBrush) else ""))
        block = block.next()
    return out


def test_console_lines_are_tinted_by_severity_with_the_risk_palette(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import style

    monkeypatch.setattr(style, "is_high_contrast", lambda *a, **k: False)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_tint")
    qtbot.addWidget(window)

    window._append_console("ERROR: <Name>  &  Size")
    window._append_console("plain   line")
    window._append_console("WARNING: careful")
    window._append_console("done successfully")

    colors = dict(_block_colors(window.console)[-4:])
    # Escaped and space-preserving: a PowerShell table's < & and padding survive.
    assert colors["ERROR: <Name>  &  Size"] == style.RISK_COLORS["DESTRUCTIVE"]
    assert colors["plain   line"] == ""
    assert colors["WARNING: careful"] == style.RISK_COLORS["MODERATE"]
    assert colors["done successfully"] == style.RISK_COLORS["SAFE"]


def test_console_is_not_tinted_under_high_contrast(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import style

    monkeypatch.setattr(style, "is_high_contrast", lambda *a, **k: True)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_tint_hc")
    qtbot.addWidget(window)

    window._append_console("ERROR: boom")

    assert _block_colors(window.console)[-1] == ("ERROR: boom", "")


def test_closed_output_takes_no_height_and_the_run_bar_opens_it(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_collapse")
    qtbot.addWidget(window)
    window.show()
    window.resize(1000, 700)
    # Closed from the start (S3): the page has the whole height.
    assert window.console.isHidden() and window._console_panel.isHidden()
    assert window.console_collapse_button.text() == "Output ▴"
    assert window._main_splitter.sizes()[1] == 0

    window.console_collapse_button.click()
    assert not window.console.isHidden()
    assert window.console_collapse_button.text() == "Output ▾"
    qtbot.waitUntil(lambda: window._main_splitter.sizes()[1] > 60)

    window.console_close_button.click()
    assert window.console.isHidden()
    assert window.console_collapse_button.text() == "Output ▴"
    qtbot.waitUntil(lambda: window._main_splitter.sizes()[1] == 0)

    # A line that arrives while it is closed leaves a dot on the button.
    window._append_console("hello")
    assert window.console_collapse_button.text() == "Output ▴ •"
    assert "new lines" in window.console_collapse_button.accessibleName()
    window.console_collapse_button.click()
    assert window.console_collapse_button.text() == "Output ▾"

    # Its tools say what they do.
    assert [window.console_copy_button.text(), window.console_fullscreen_button.text(),
            window.console_popout_button.text()] == ["Copy", "Full window", "Separate window"]
    window.console_fullscreen_button.click()
    assert not window.console.isHidden()
    window.console_fullscreen_button.click()


def test_output_button_does_not_close_a_popped_out_console(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_collapse_pop")
    qtbot.addWidget(window)

    window.console_popout_button.click()
    assert window._console_window is not None and not window._console_collapsed
    window.console_collapse_button.click()
    assert window._console_window is not None and not window._console_collapsed
    window._console_window.close()
    assert window._console_window is None and not window._console_panel.isHidden()


def test_run_button_and_banner_warn_only_in_live_mode(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=True), is_admin=True, run_id="run_tint_btn")
    qtbot.addWidget(window)
    assert window.run_button.property("dryrun") == "true"
    assert "Preview only mode is on" in window.run_button.toolTip() and "(F5)" in window.run_button.toolTip()
    assert window.run_button.text() == "Preview selected (no changes)"

    window.mode_live_button.click()
    assert window.run_button.property("dryrun") == "false"
    assert window.run_button.toolTip() == "Apply selected (F5)"
    assert not window.live_mode_banner.isHidden() and "LIVE" in window.live_mode_banner.text()
    assert window.mode_switch.accessibleName() == "Mode: Apply changes"
    # A second click on the active half keeps the mode and its look.
    window.mode_live_button.click()
    assert window.settings.dry_run is False and window.mode_live_button.isChecked()

    # Survives the language toggle's rebuild.
    window.mode_preview_button.click()
    assert window.live_mode_banner.isHidden() and not window.mode_live_button.isChecked()
    _toggle_language(qtbot, window)
    assert window.run_button.property("dryrun") == "true"
    assert window.mode_preview_button.isChecked() and window.live_mode_banner.isHidden()


def test_arrow_keys_on_the_mode_switch_never_turn_on_live_mode(qtbot, tmp_path):
    from PySide6.QtCore import Qt

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_mode_keys")
    qtbot.addWidget(window)
    window.show()
    window.mode_preview_button.setFocus()
    for key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Left):
        qtbot.keyClick(window.focusWidget() or window.mode_preview_button, key)
    assert window.settings.dry_run is True and window.mode_preview_button.isChecked()


def test_batch_summary_copy_button_puts_the_results_on_the_clipboard(qtbot, tmp_path):
    from PySide6.QtGui import QAction

    _write_module(tmp_path, "m01_diagnostics", "DIAGNOSTICS", "a1")
    window = MainWindow(assets_dir=tmp_path, state_dir=tmp_path, settings=Settings(language="en", dry_run=True), is_admin=True, run_id="run_copy")
    qtbot.addWidget(window)
    window._action_checkboxes["a1"].setChecked(True)
    QApplication.clipboard().setText("")

    window.run_selected_actions()
    qtbot.waitUntil(lambda: window._summary_dialog is not None, timeout=15000)
    # In the dialog's "More" menu since the redesign.
    copy_button = next(a for a in window._summary_dialog.findChildren(QAction) if a.text() == "Copy summary")
    copy_button.trigger()

    copied = QApplication.clipboard().text()
    assert copied.splitlines()[0] == "OK: 1    FAILED: 0"
    assert "[OK] X (" in copied  # the row, with its time
    assert copy_button.text() == "Copied ✓"
    _wait_batch_idle(qtbot, window)


_SLOW_PREVIEW_YAML = """
module_id: m01_diagnostics
actions:
  - id: slow
    label_sk: "Pomala"
    label_en: "Slow"
    risk: SAFE
    command: "Write-Output 'slow-ran'"
    preview_command: "Start-Sleep -Milliseconds 2500; Write-Output 'slow-preview'"
"""


def test_running_action_ticks_its_elapsed_time_and_keeps_it_for_the_summary(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path, _SLOW_PREVIEW_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=True), is_admin=True, run_id="run_tick")
    qtbot.addWidget(window)
    window._action_checkboxes["slow"].setChecked(True)

    window.run_selected_actions()

    label = window._action_status_labels["slow"]
    qtbot.waitUntil(lambda: label.text().startswith("RUNNING (") and label.text().endswith("s)"), timeout=10000)
    qtbot.waitUntil(lambda: label.text().startswith("OK ("), timeout=15000)
    assert not window._action_tick_timer.isActive()
    assert window._action_durations["slow"] >= 2.0
    _wait_batch_idle(qtbot, window)


def test_elapsed_text_switches_to_a_clock_past_a_minute():
    from portablefix.gui.main_window import _elapsed_text

    assert _elapsed_text(3.24) == "3.2s"
    assert _elapsed_text(125) == "0:02:05"


def test_preview_button_runs_only_the_preview_command_even_with_dry_run_off(qtbot, tmp_path, monkeypatch):
    from portablefix import restore_point

    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: pytest.fail("no restore point"))
    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=False), is_admin=True, run_id="run_card_preview")
    qtbot.addWidget(window)
    assert set(window._preview_buttons) == {"risky_thing", "safe_thing"}

    window._preview_buttons["risky_thing"].click()
    # A batch can't start next to it - both would write into one console.
    assert window._batch_start_blocked()
    assert not window._preview_buttons["safe_thing"].isEnabled()
    assert not window.run_button.isEnabled()

    qtbot.waitUntil(lambda: window._preview_box is not None, timeout=15000)
    assert "destructive-preview" in window._preview_box.output_view.toPlainText()
    assert not window._preview_box.isModal()
    assert window._preview_box.windowTitle() == "Preview – Risky thing"
    assert "destructive-preview" in window.console.toPlainText()
    assert "destructive-ran" not in window.console.toPlainText()
    assert window._preview_buttons["safe_thing"].isEnabled() and not window._batch_start_blocked()
    # Read-only and outside any batch: nothing on record.
    assert _audit_entries(audit_log_path(base_dir, "run_card_preview")) == []


def test_actions_without_a_preview_command_get_no_preview_button(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_no_preview")
    qtbot.addWidget(window)
    assert "hello" not in window._preview_buttons


def test_preview_is_refused_while_a_batch_runs(qtbot, tmp_path, monkeypatch):
    base_dir = _make_destructive_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_preview_busy")
    qtbot.addWidget(window)
    window._batch_active = True

    window._on_preview_clicked("safe_thing")

    assert window._preview_runner is None
    assert window.statusBar().currentMessage() == "A preview can't start while a batch or another preview is running."
    window._batch_active = False


# --- language toggle vs. panel runners (GUI review A1) -----------------------


def test_language_toggle_is_refused_while_the_winget_scan_runs(qtbot, tmp_path, monkeypatch):
    # The scan runner used to hang off the panel the rebuild deletes: Qt then
    # destroyed its live QThread and aborted the whole process (qFatal).
    import threading

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    release = threading.Event()
    started = threading.Event()

    def blocking_scan(**_):
        started.set()
        release.wait(10)
        return []

    monkeypatch.setattr(winget_updates, "list_outdated_packages", blocking_scan)
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_lang_scan")
    qtbot.addWidget(window)
    assert started.wait(5)
    assert window._winget_scan_runner.parent() is window
    try:
        window._on_toggle_language()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qtbot.wait(100)
        assert window.settings.language == "en"
        assert window.statusBar().currentMessage() == window._t("language_busy")
    finally:
        release.set()
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10_000)
    window._on_toggle_language()
    assert window.settings.language == "sk"


def test_language_toggle_is_refused_while_an_uninstall_runs(qtbot, tmp_path, monkeypatch):
    class _Running:
        def isRunning(self):
            return True

    window, _card = _uninstaller_window(qtbot, tmp_path, monkeypatch, "run_lang_uninstall", [], dry_run=False)
    window._uninstall_runner = _Running()
    try:
        window._on_toggle_language()
        assert window.settings.language == "en"
        assert window.statusBar().currentMessage() == window._t("language_busy")
    finally:
        window._uninstall_runner = None


# --- DRY-RUN is frozen per batch (GUI review A2) ------------------------------

_SLOW_THEN_MODERATE_YAML = """
module_id: m01_diagnostics
actions:
  - id: slow_safe
    label_sk: "Pomala"
    label_en: "Slow"
    risk: SAFE
    command: "Start-Sleep -Seconds 2; Write-Output 'slow-done'"
  - id: risky
    label_sk: "Riskantna akcia"
    label_en: "Risky action"
    risk: MODERATE
    command: "Write-Output 'risky-ran'"
"""


def test_mode_switch_is_locked_for_the_batch_and_the_mode_cannot_change_mid_batch(qtbot, tmp_path):
    # Unticking DRY-RUN mid-batch used to run the rest of the batch for real
    # with no review, no pre-flight and no restore point.
    base_dir = _make_base_dir(tmp_path, _SLOW_THEN_MODERATE_YAML)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en", dry_run=True),
        is_admin=True, run_id="run_dry_run_lock",
    )
    qtbot.addWidget(window)
    window._action_checkboxes["slow_safe"].setChecked(True)
    window._action_checkboxes["risky"].setChecked(True)

    window.run_selected_actions()

    assert window.mode_switch.isEnabled() is False
    window.mode_live_button.click()  # disabled: refused
    assert window.settings.dry_run is True
    # Even a programmatic flip changes nothing for the running batch.
    window._on_dry_run_toggled(False)
    assert window._batch_dry_run is True
    _wait_batch_idle(qtbot, window, timeout=20000)

    assert window.mode_switch.isEnabled() is True
    entries = [e for e in _audit_entries(audit_log_path(base_dir, "run_dry_run_lock")) if e["module_id"] != "_system"]
    assert [e["action_id"] for e in entries] == ["slow_safe", "risky"]
    assert all(e["dry_run"] is True for e in entries)


# --- the window fits a 1366 x 768 / 125 % screen (GUI review A3) --------------


@pytest.mark.skipif(
    os.environ.get("QT_QPA_PLATFORM") == "offscreen",
    reason="the offscreen platform has no system fonts, so its text metrics say nothing about a real screen",
)
@pytest.mark.parametrize("language", ["sk", "en"])
def test_window_minimum_size_fits_a_small_laptop_screen(qtbot, monkeypatch, language):
    from portablefix import winget_updates

    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])
    # The real catalog: 274 actions, the longest labels and every panel.
    base_dir = Path(__file__).resolve().parent.parent
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language=language, quiet_mode=True),
        is_admin=True, run_id="run_min_size",
    )
    qtbot.addWidget(window)
    window.ensurePolished()

    hint = window.minimumSizeHint()
    assert hint.width() <= 1280, hint
    assert hint.height() <= 720, hint
    assert window.width() <= 1200 and window.height() <= 760


def test_this_pc_panel_closes_to_no_width_and_remembers_it(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    settings = Settings(language="en", quiet_mode=True)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_sysinfo_fold")
    qtbot.addWidget(window)
    panel = window._sysinfo_panel
    assert panel.minimumWidth() == 280 and not panel.isHidden()
    assert window.sysinfo_toggle_button.isChecked()

    window.sysinfo_toggle_button.click()

    assert settings.sysinfo_collapsed is True
    assert panel.isHidden()  # S9: no rail left behind
    assert window._sysinfo_labels["os"].isVisibleTo(window) is False
    assert window.sysinfo_toggle_button.toolTip() == window._t("sysinfo_expand")

    window.sysinfo_toggle_button.click()
    assert settings.sysinfo_collapsed is False
    assert not panel.isHidden()


def test_this_pc_starts_closed_on_a_narrow_screen_without_forgetting_the_choice(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    # The offscreen screen is narrower than any real limit.
    monkeypatch.setattr(MainWindow, "NARROW_SCREEN_WIDTH", 1440)
    settings = Settings(language="en", quiet_mode=True)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id="run_sysinfo_narrow")
    qtbot.addWidget(window)
    assert window._sysinfo_panel.isHidden() and not window.sysinfo_toggle_button.isChecked()
    assert settings.sysinfo_collapsed is False  # a default is not the technician's choice
    assert not window._sysinfo_timer.isActive()  # closed, it polls nothing


# --- detail panels are built on first use (GUI review A4) ------


def test_detail_panels_are_built_on_first_expand_only(qtbot, tmp_path):
    from PySide6.QtWidgets import QPlainTextEdit

    base_dir = _make_base_dir(tmp_path, DETAILED_ACTION_YAML)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_lazy_detail")
    qtbot.addWidget(window)

    # Only the consoles exist - no detail panel was built for any row.
    assert all(w.objectName() == "console" for w in window.findChildren(QPlainTextEdit))

    window._action_detail_toggles["detailed_action"].click()

    panel = window._action_detail_panels["detailed_action"]
    assert panel.isHidden() is False
    assert "Write-Output 'run-me'" in [w.toPlainText() for w in panel.findChildren(QPlainTextEdit)]


# --- closing never destroys a live quick runner (GUI review A5) ---------------


def _fatal_qt_messages(qtbot):
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    seen = []

    def handler(kind, _context, text):
        if kind in (QtMsgType.QtFatalMsg, QtMsgType.QtCriticalMsg) or "Destroyed while thread" in text:
            seen.append(text)

    previous = qInstallMessageHandler(handler)
    return seen, previous


def test_close_waits_long_enough_for_a_slow_vpn_check(qtbot, tmp_path, monkeypatch):
    import gc
    import time as time_module

    from PySide6.QtCore import qInstallMessageHandler

    from portablefix import sysinfo
    from portablefix.gui import main_window

    # Get-VpnConnection runs with subprocess.run(timeout=10); the old 5 s
    # wait let closeEvent destroy the still-running QThread.
    monkeypatch.setattr(sysinfo, "check_vpn_status", lambda: time_module.sleep(7) or None)
    seen, previous = _fatal_qt_messages(qtbot)
    try:
        base_dir = _make_base_dir(tmp_path)
        window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_close_vpn")
        runner = window._vpn_runner
        assert main_window._thread_running(runner)

        started = time_module.monotonic()
        window.close()

        assert time_module.monotonic() - started >= 6
        assert not main_window._thread_running(runner)
        assert main_window._ORPHANED_RUNNERS == []
        del window
        gc.collect()
        qtbot.wait(50)
    finally:
        qInstallMessageHandler(previous)
    assert seen == []


def test_close_orphans_a_runner_that_outlives_its_wait(qtbot, tmp_path, monkeypatch):
    import gc
    import threading
    import time as time_module

    from PySide6.QtCore import qInstallMessageHandler

    from portablefix import sysinfo
    from portablefix.gui import main_window

    release = threading.Event()
    monkeypatch.setattr(sysinfo, "check_vpn_status", lambda: release.wait(20) and None)
    monkeypatch.setattr(main_window, "SUBPROCESS_RUNNER_WAIT_MS", 300)
    seen, previous = _fatal_qt_messages(qtbot)
    try:
        base_dir = _make_base_dir(tmp_path)
        window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_close_orphan")
        runner = window._vpn_runner
        assert main_window._thread_running(runner)

        window.close()

        # Still running after its wait: re-parented away from the window and
        # kept alive by the module, so freeing the window is safe.
        assert runner in main_window._ORPHANED_RUNNERS
        assert runner.parent() is None
        del window
        gc.collect()
        qtbot.wait(50)
        release.set()
        qtbot.waitUntil(lambda: runner not in main_window._ORPHANED_RUNNERS, timeout=5000)
    finally:
        release.set()
        qInstallMessageHandler(previous)
    assert seen == []


# --- the winget auto-check survives a finished update (GUI review A6) ---------


def test_winget_auto_check_still_scans_after_the_update_runner_deleted_itself(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent, QThread, QTimer

    from portablefix import winget_updates

    window, card, _row = _winget_window(
        qtbot, tmp_path, monkeypatch, "run_auto_check_dead_runner", False, _fake_outdated_package(),
        winget_auto_check_minutes=15,
    )
    timers = [t for t in card.findChildren(QTimer) if t.isActive() and t.interval() == 15 * 60_000]
    assert len(timers) == 1
    # WingetUpdateRunner has finished -> deleteLater: after the first update
    # the attribute points at a dead wrapper whose isRunning() raises.
    dead = QThread()
    dead.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    window._winget_update_runner = dead
    started = []

    class _RecordingScan:
        def __init__(self, parent=None):
            started.append(True)
            self.scan_finished = self
            self.scan_failed = self

        def connect(self, slot):
            pass

        def start(self):
            pass

    monkeypatch.setattr(winget_updates, "WingetScanRunner", _RecordingScan)

    timers[0].timeout.emit()

    assert started == [True]
    window._winget_scan_runner = None
    window._winget_update_runner = None


# --- clearer modes, ETA, hints, actionable errors (GUI review B7/B8/B11/B12/B15) ---


def test_run_button_names_the_mode_in_both_languages(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="sk", dry_run=True),
        is_admin=True, run_id="run_mode_names",
    )
    qtbot.addWidget(window)
    assert window.run_button.text() == "Náhľad vybraných (nič nezmení)"
    # One name for the mode (review G14), still explained in plain words.
    assert window.mode_preview_button.text() == "Iba náhľad (DRY-RUN)"
    window.mode_live_button.click()
    assert window.run_button.text() == "Vykonať vybrané"
    assert window.run_button.toolTip().endswith("(F5)")
    assert "Ctrl+J" in window.job_button.toolTip() and "Ctrl+F" in window.search_box.toolTip()


def test_progress_text_shows_count_and_an_eta_from_past_runs(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=True, run_id="run_eta",
    )
    qtbot.addWidget(window)
    window._eta_history = {"sfc": 300.0, "dism": 120.0}

    window._update_progress_eta(["sfc", "dism", "unknown"])
    assert window.progress_bar.format() == "%v / %m · about 7 min left"
    # No history for what is left (or only seconds): the count alone.
    window._update_progress_eta(["unknown"])
    assert window.progress_bar.format() == "%v / %m"
    # A preview takes no real time: no history is read for it.
    window._batch_dry_run = True
    assert window._load_eta_history() == {}


def test_non_admin_rows_that_need_admin_get_a_chip(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    base_dir = _make_base_dir(tmp_path, MODERATE_ACTIONS_YAML)
    chips = lambda w: [  # noqa: E731
        c for c in w.findChildren(QLabel) if c.objectName() == "riskBadge" and c.property("risk") == "ADMIN"
    ]
    plain = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=False, run_id="run_chip_no",
    )
    qtbot.addWidget(plain)
    assert len(chips(plain)) == 1 and "administrator" in chips(plain)[0].toolTip()
    admin = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=True, run_id="run_chip_yes",
    )
    qtbot.addWidget(admin)
    assert chips(admin) == []


def test_write_failure_raises_a_counted_banner_that_a_retry_clears(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=True, run_id="run_write_banner",
    )
    qtbot.addWidget(window)
    window.show()
    assert not window.write_banner.isVisible()

    window._report_write_failure()
    window._report_write_failure()

    assert window.write_banner.isVisible()
    assert "2" in window.write_banner_label.text()
    assert window._t("disk_write_failed") in window.console.toPlainText()
    window.write_retry_button.click()  # the state dir is writable
    assert not window.write_banner.isVisible()
    assert not list(base_dir.glob(".write_check_*"))


def test_write_retry_keeps_the_banner_while_the_drive_still_fails(qtbot, tmp_path, monkeypatch):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=True, run_id="run_write_still",
    )
    qtbot.addWidget(window)
    window.show()
    window._report_write_failure()

    def _boom(self, *a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", _boom)
    window._on_write_retry()

    assert window.write_banner.isVisible()
    assert window.statusBar().currentMessage() == window._t("write_retry_failed")


def test_avatar_keeps_its_inline_colour_only_without_high_contrast(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import style

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(
        assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"),
        is_admin=True, run_id="run_avatar",
    )
    qtbot.addWidget(window)
    monkeypatch.setattr(style, "is_high_contrast", lambda *a: True)
    assert window._make_avatar("Fake App").styleSheet() == ""
    monkeypatch.setattr(style, "is_high_contrast", lambda *a: False)
    assert "background" in window._make_avatar("Fake App").styleSheet()


def test_stylesheet_uses_three_radii_and_a_9pt_font_floor():
    import re

    from portablefix.gui import style

    sheet = style.STYLE
    assert set(re.findall(r"border-radius: (\d+)px", sheet)) <= {"3", "4", "6", "8"}
    assert all(float(pt) >= 9 for pt in re.findall(r"font-size: ([\d.]+)pt", sheet))


# --- batch 4: settings menu, About, internal-error notice, review estimate ----

def _settings_dialog(window):
    window.settings_button.click()
    return window._settings_dialog


def test_settings_dialog_opens_the_reports_folder_and_says_version_and_integrity(qtbot, tmp_path, monkeypatch):
    from portablefix.gui import main_window as mw
    from portablefix.version import APP_VERSION

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_menu_b4")
    qtbot.addWidget(window)
    opened = []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    dialog = _settings_dialog(window)
    dialog.buttons_by_action["open_data_folder"].click()
    assert Path(opened[0]) == base_dir / "Reports" and (base_dir / "Reports").is_dir()
    dialog.buttons_by_action["open_logs"].click()
    assert Path(opened[1]) == base_dir / "Logs"
    dialog.reject()

    shown = []
    # The background check has not reported yet / found changes / found none.
    for mismatches in (None, ["Vendor/x.dll"], []):
        window.integrity_mismatches = mismatches
        dialog = _settings_dialog(window)
        assert ("show_integrity" in dialog.buttons_by_action) is bool(mismatches)
        shown.append("\n".join(label.text() for label in dialog.findChildren(QLabel)))
        dialog.reject()
    assert all(f"Version {APP_VERSION}" in text and str(base_dir) in text for text in shown)
    assert "still being checked" in shown[0] and "changed files: 1" in shown[1] and "Application files: OK" in shown[2]


def test_internal_error_signal_shows_a_notice_until_dismissed(qtbot, tmp_path):
    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="en"), is_admin=True, run_id="run_internal_err")
    qtbot.addWidget(window)
    assert window.internal_error_banner.isHidden()
    window.internal_error.emit()
    assert not window.internal_error_banner.isHidden()
    assert any("crash.log" in label.text() for label in window.internal_error_banner.findChildren(QLabel))
    # It outlives a rebuild of the window (language switch) ...
    _toggle_language(qtbot, window)
    assert not window.internal_error_banner.isHidden()
    # ... and goes when the technician dismisses it.
    window._dismiss_internal_error()
    assert window.internal_error_banner.isHidden()


def test_cpu_cores_follow_the_language_and_slovak_plural(qtbot, tmp_path):
    from portablefix import sysinfo

    base_dir = _make_base_dir(tmp_path)
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=Settings(language="sk"), is_admin=True, run_id="run_cores_sk")
    qtbot.addWidget(window)
    for cores, text in ((1, "1 jadro"), (4, "4 jadrá"), (8, "8 jadier")):
        window._on_static_info_ready(sysinfo.StaticInfo(
            os_name="W", cpu_name="CPU", cpu_cores=cores, local_ip="1", ram_speed_mhz=0, disk_health_summary="",
        ))
        assert window._sysinfo_labels["cpu_name"].text() == f"CPU ({text})"


def test_items_dialog_names_its_three_outcomes(qtbot, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog

    from portablefix import i18n
    from portablefix.gui.items_dialog import ItemsDialog
    from portablefix.items import Item

    def answer(press):
        dialog = ItemsDialog(
            "Pick", "intro", [Item("a", "Alpha", "x.exe /s"), Item("b", "Beta", "", "system")],
            {"select_all": "all", "select_none": "none"}, language="en", step=(2, 3),
        )
        qtbot.addWidget(dialog)

        def run(self):
            press(self)
            return self.result()

        monkeypatch.setattr(ItemsDialog, "exec", run)
        return dialog, dialog.ask()

    def t(key, **values):
        return i18n.translate(key, "en").format(**values)

    def use_one(dialog):
        assert dialog.windowTitle() == "Pick (step 2 of 3)"
        # Nothing ticked: "use" is off and says why; Cancel the batch is the default.
        assert not dialog.confirm_button.isEnabled() and dialog.reason_label.text() == t("items_reason_none")
        assert dialog.cancel_button.isDefault() and dialog.cancel_button.text() == t("items_cancel_batch")
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        dialog.list_widget.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
        assert dialog.confirm_button.text() == t("items_use", count=1)
        assert dialog.count_label.text() == t("items_count", count=1, total=2)
        # The search hides rows; a hidden ticked row still counts and "all" ticks only what is shown.
        dialog.search.setText("alpha")
        assert [dialog.list_widget.topLevelItem(i).isHidden() for i in range(2)] == [False, True]
        dialog.list_widget.setCurrentItem(dialog.list_widget.topLevelItem(0))
        assert dialog.details_label.text() == "a\nx.exe /s"
        dialog.search.setText("zzz")
        assert dialog.empty_label.text() == t("items_filtered_none", text="zzz") and not dialog.empty_label.isHidden()
        dialog._set_all(Qt.CheckState.Checked)
        assert dialog.chosen_ids() == ["b"]
        dialog.confirm_button.click()

    assert answer(use_one)[1] == ["b"]

    def skip(dialog):
        dialog.list_widget.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
        assert dialog.skip_button.text() == t("items_skip")
        dialog.skip_button.click()

    # Skip is "no items", whatever is ticked; cancel and Esc are "no batch".
    assert answer(skip)[1] == []
    assert answer(lambda dialog: dialog.cancel_button.click())[1] is None
    assert answer(lambda dialog: dialog.reject())[1] is None


def test_batch_review_shows_an_estimate_only_from_history(qtbot, tmp_path, monkeypatch):
    from portablefix import preflight
    from portablefix.gui.batch_review import BatchReviewDialog, build_review

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_review_eta")
    items = [window._find_action("wipe_thing")]
    result = preflight.PreflightResult()
    assert BatchReviewDialog(build_review(items, result, "en"), parent=window).estimate_label is None
    assert BatchReviewDialog(build_review(items, result, "en", estimate_seconds=20), parent=window).estimate_label is None
    dialog = BatchReviewDialog(build_review(items, result, "en", estimate_seconds=400), parent=window)
    assert "~7 min" in dialog.estimate_label.text()

    # _review_batch feeds it from the run history of this PC.
    monkeypatch.setattr(window, "_load_eta_history", lambda: {"wipe_thing": 300.0, "tweak_one": 120.0})
    seen = []
    monkeypatch.setattr(BatchReviewDialog, "exec", lambda self: seen.append(self.estimate_label.text()) or self.reject())
    _check(window, "wipe_thing", "tweak_one")
    window.run_selected_actions()
    assert "~7 min" in seen[0]


def test_winget_row_buttons_name_their_package_for_screen_readers(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_a11y", True, _fake_outdated_package())
    ignore = next(b for b in card.findChildren(QPushButton) if b.text() == window._t("winget_ignore_button"))
    assert ignore.accessibleName() == "Ignore updates for Fake Editor"


# --- winget Cancel button and the restore point wait ---


def _cancel_button(card, window):
    from PySide6.QtWidgets import QPushButton

    [button] = [b for b in card.findChildren(QPushButton) if b.text() == window._t("winget_cancel_button")]
    return button


def test_winget_cancel_stops_the_running_package_skips_the_queue_and_reports_cancelled(qtbot, tmp_path, monkeypatch):
    import time

    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch)
    first = _fake_outdated_package()
    second = winget_updates.OutdatedPackage(
        name="Fake Launcher", id="Fake.Launcher", installed_version="1.0", available_version="2.0", source="winget",
    )
    attempted = []

    def blocking_update(package, *a, canceller=None, **k):
        attempted.append(package.id)
        deadline = time.monotonic() + 10
        while not canceller.cancelled and time.monotonic() < deadline:
            time.sleep(0.01)
        raise winget_updates.UpdateCancelled("half-way installer output")

    monkeypatch.setattr(winget_updates, "update_package", blocking_update)
    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_cancel", False, first)
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [first, second])

    def rows():
        return {cb.toolTip(): cb for cb in _panel_rows(card) if cb.toolTip() in ("Fake.Editor", "Fake.Launcher")}

    _panel_button(card, window._t("winget_refresh_button")).click()
    qtbot.waitUntil(lambda: len(rows()) == 2, timeout=10000)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    for checkbox in rows().values():
        checkbox.setChecked(True)
    cancel_btn = _cancel_button(card, window)
    assert cancel_btn.isHidden()

    _primary_button(card).click()
    qtbot.waitUntil(lambda: attempted == ["Fake.Editor"], timeout=10000)
    assert not cancel_btn.isHidden() and cancel_btn.isEnabled()

    cancel_btn.click()

    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    summary_start = window._t("winget_update_summary").format(ok=0, failed=0)
    qtbot.waitUntil(lambda: summary_start in _panel_console_text(card), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=10000)
    console_text = _panel_console_text(card)
    cancelled = window._t("winget_status_cancelled")
    assert f"[{cancelled}] Fake Editor" in console_text and f"[{cancelled}] Fake Launcher" in console_text
    assert "half-way installer output" in console_text
    assert window._t("winget_update_summary_cancelled").format(cancelled=2) in console_text
    assert window._t("status_failed") not in console_text  # cancelled is not failed
    assert attempted == ["Fake.Editor"]  # the queued package never started
    assert cancel_btn.isHidden()
    # Waited for: the rescan's result can still be queued for the window.
    qtbot.waitUntil(_panel_button(card, window._t("winget_refresh_button")).isEnabled, timeout=10000)
    log_path = audit_log_path(tmp_path, "run_winget_cancel")
    entries = [e for e in _audit_entries(log_path) if e["module_id"] == "_winget"]
    assert [e["action_id"] for e in entries] == ["Fake.Editor"] and "Cancelled" in entries[0]["output"]
    skipped = _system_events(log_path, "risk_declined")
    assert [e["subject"] for e in skipped] == ["_winget/Fake.Launcher"]
    undo_text = (tmp_path / "Backups" / "run_winget_cancel" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "Fake.Editor" in undo_text and "cancelled" in undo_text


def test_winget_cancel_during_the_restore_point_starts_nothing_and_asks_no_question(qtbot, tmp_path, monkeypatch):
    import time

    from portablefix import restore_point, winget_updates
    from portablefix.gui.main_window import _thread_running

    started = []

    def blocking_restore_point(description):
        canceller = restore_point._context.canceller  # what RestorePointRunner.request_cancel() trips
        started.append(description)
        deadline = time.monotonic() + 10
        while not canceller.cancelled and time.monotonic() < deadline:
            time.sleep(0.01)
        return restore_point.RestorePointResult(False, "Cancelled by the technician.", {"cancelled": True})

    monkeypatch.setattr(restore_point, "create_restore_point", blocking_restore_point)
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    monkeypatch.setattr(QMessageBox, "warning", _refuse_runner("the continue-anyway question"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_cancel_rp", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    row.setChecked(True)
    cancel_btn = _cancel_button(card, window)

    _primary_button(card).click()
    qtbot.waitUntil(lambda: bool(started) and not cancel_btn.isHidden(), timeout=10000)
    cancel_btn.click()

    qtbot.waitUntil(lambda: window._t("winget_cancelled_before_start") in _panel_console_text(card), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._pending_panel_restore_point_runner), timeout=10000)
    assert window._winget_update_runner is None
    assert cancel_btn.isHidden()
    assert _panel_button(card, window._t("winget_refresh_button")).isEnabled()
    log_path = audit_log_path(tmp_path, "run_winget_cancel_rp")
    [decision] = _system_events(log_path, "restore_point_decision")
    assert decision["decision"] == "skip" and decision["subject"] == "_winget/Fake.Editor"
    assert not [e for e in _audit_entries(log_path) if e["module_id"] == "_winget"]


def test_failed_restore_point_says_plainly_why_before_asking_to_continue(qtbot, tmp_path, monkeypatch):
    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    _stub_restore_point(monkeypatch, success=False)
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_rp_hint", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a: asked.append(text) or QMessageBox.No)
    row.setChecked(True)

    _primary_button(card).click()

    qtbot.waitUntil(lambda: len(asked) == 1, timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._pending_panel_restore_point_runner), timeout=10000)
    hint = window._t("restore_point_failed_hint")
    assert "24" in hint and hint in asked[0] and asked[0].endswith(window._t("restore_point_failed_confirm"))
    assert hint in _panel_console_text(card)


def test_restore_point_wait_shows_an_elapsed_seconds_counter(qtbot, tmp_path, monkeypatch):
    import threading

    from portablefix import restore_point, winget_updates
    from portablefix.gui.main_window import _thread_running

    release = threading.Event()
    monkeypatch.setattr(restore_point, "create_restore_point", lambda description: release.wait(10) and (False, "x"))
    monkeypatch.setattr(winget_updates, "WingetUpdateRunner", _refuse_runner("WingetUpdateRunner"))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.No)
    window, card, row = _winget_window(qtbot, tmp_path, monkeypatch, "run_winget_rp_elapsed", False, _fake_outdated_package())
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    row.setChecked(True)

    _primary_button(card).click()

    expected = window._t("restore_point_elapsed").format(seconds=1, limit=restore_point.RESTORE_POINT_TIMEOUT_SEC)
    qtbot.waitUntil(lambda: window.statusBar().currentMessage().startswith(expected.split("1")[0]), timeout=10000)
    assert f"(limit {restore_point.RESTORE_POINT_TIMEOUT_SEC} s)" in window.statusBar().currentMessage()
    release.set()
    qtbot.waitUntil(lambda: not _thread_running(window._pending_panel_restore_point_runner), timeout=10000)


# --- redesign shell: selection rules (DECISIONS D1) and the run bar ---------

def _preset_window(qtbot, tmp_path, run_id):
    base_dir = _make_base_dir(tmp_path, _TWO_ACTIONS_YAML)
    settings = Settings(language="en", custom_presets={"Mine": ["temp_cleanup"]})
    window = MainWindow(assets_dir=base_dir, state_dir=base_dir, settings=settings, is_admin=True, run_id=run_id)
    qtbot.addWidget(window)
    return window


def test_a_preset_asks_before_it_replaces_a_selection_made_by_hand(qtbot, tmp_path, monkeypatch):
    window = _preset_window(qtbot, tmp_path, "run_preset_ask")
    asked = []
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a: asked.append(a[2]) or answer[0]))
    button = window._preset_buttons["custom:Mine"]

    # Nothing is selected: nothing to lose, no question. The run bar says what happened.
    button.click()
    assert asked == [] and _checked_ids(window) == {"temp_cleanup"}
    assert window.selection_summary_button.text().startswith("Preset Mine: selected 1")
    # The selection is exactly the lit preset: no question either.
    button.click()
    assert asked == []

    # A tick made by hand would be lost: ask, and "No" changes nothing.
    window._action_checkboxes["firewall_check"].setChecked(True)
    assert window.selection_summary_button.text().startswith("Selected: 2")
    button.click()
    assert len(asked) == 1 and "(2)" in asked[0] and "Mine" in asked[0]
    assert _checked_ids(window) == {"temp_cleanup", "firewall_check"} and not button.isChecked()

    answer[0] = QMessageBox.Yes
    button.click()
    assert _checked_ids(window) == {"temp_cleanup"} and button.isChecked()


def test_adding_to_the_selection_keeps_what_was_ticked_and_says_so(qtbot, tmp_path):
    window = _preset_window(qtbot, tmp_path, "run_add_sel")
    window._action_checkboxes["firewall_check"].setChecked(True)

    # D1: a health fix, "all recommended" and a symptom add; no question.
    window._add_to_selection(["temp_cleanup", "not_listed_here"], "Disk")

    assert _checked_ids(window) == {"temp_cleanup", "firewall_check"}
    assert window.selection_summary_button.text().startswith("Disk: added 1, selected 2")
    # The note goes with the next change made by hand.
    window._action_checkboxes["temp_cleanup"].setChecked(False)
    assert window.selection_summary_button.text().startswith("Selected: 1")


def test_navigation_counts_the_ticked_actions_of_each_page(qtbot, tmp_path):
    window = _two_category_window(qtbot, tmp_path, "run_nav_counts")
    nav = window.category_list
    cleanup = window._categories_order.index(ModuleCategory.CLEANUP)
    everything = window._categories_order.index(ModuleCategory.ALL)
    assert nav.item(cleanup).text() == "Cleanup"

    window._action_checkboxes["clean_action"].setChecked(True)
    window._action_checkboxes["diag_action"].setChecked(True)

    assert nav.item(cleanup).text().split() == ["Cleanup", "1"]
    assert nav.item(cleanup).data(Qt.ItemDataRole.AccessibleTextRole) == "Cleanup, selected 1"
    assert nav.item(everything).text().split() == ["All", "actions", "2"]
    assert window.page_info.text() == ""  # the Overview lists no actions
    window._goto(ModuleCategory.CLEANUP)
    assert window.page_title.text() == "Cleanup" and window.page_info.text() == "1 action · selected 1"


def test_run_bar_after_a_batch_offers_the_summary_the_report_and_the_failed_actions(qtbot, tmp_path, monkeypatch):
    window = _preset_window(qtbot, tmp_path, "run_bar_done")
    window.show()
    shown = []
    monkeypatch.setattr(window, "_show_batch_summary", shown.append)
    report = tmp_path / "r.html"
    window._batch_results = [("temp_cleanup", 0), ("firewall_check", 1)]
    window._last_report_path = report
    window._run_done_text = "Done: 1 OK · 1 failed"
    window._sync_run_bar()

    assert window.run_done_label.isVisible() and window.run_done_label.text() == "Done: 1 OK · 1 failed"
    assert not window.selection_summary_button.isVisible()
    assert window.run_button.isVisible() and not window.cancel_button.isVisible()
    window.run_summary_button.click()
    assert shown == [report]

    window.run_select_failed_button.click()
    assert _checked_ids(window) == {"firewall_check"}
    # A selection again: the bar is back to describing it.
    assert window.selection_summary_button.isVisible() and not window.run_done_label.isVisible()
    assert window.selection_summary_button.text().startswith("Failed actions: selected 1")


def test_run_and_cancel_never_show_together(qtbot, tmp_path):
    window = _preset_window(qtbot, tmp_path, "run_bar_busy")
    window.show()
    assert window.run_button.isVisible() and not window.cancel_button.isVisible()
    window._batch_active = True
    try:
        window._sync_run_bar()
        assert window.cancel_button.isVisible() and not window.run_button.isVisible()
        assert not window.selection_summary_button.isVisible()
    finally:
        window._batch_active = False
    window._sync_run_bar()
    assert window.run_button.isVisible() and not window.cancel_button.isVisible()


# --- undo.ps1 cannot be written: nothing more changes the system ---------------


def _break_undo(monkeypatch, number: int) -> tuple[list, list]:
    """undo.ps1 cannot be written from write `number` on. Returns the writes
    and the notices shown to the technician."""
    real, writes, notices = undo.create_undo_script, [], []

    def write(*args, **kwargs):
        writes.append(1)
        if len(writes) >= number:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(undo, "create_undo_script", write)
    monkeypatch.setattr(confirm_dialog, "notify", lambda parent, title, text, **k: notices.append(text))
    return writes, notices


UNDO_LOST_YAML = """
module_id: m02_cleanup
category: CLEANUP
actions:
  - {id: change_thing, label_sk: Z, label_en: Change thing, risk: MODERATE, command: "Write-Output 1", undo_command: "Write-Output 2"}
  - {id: tweak_thing, label_sk: U, label_en: Tweak thing, risk: MODERATE, command: "Write-Output 1"}
  - {id: look_thing, label_sk: P, label_en: Look thing, risk: SAFE, command: "Write-Output 1"}
  - {id: wipe_thing, label_sk: V, label_en: Wipe thing, risk: DESTRUCTIVE, command: "Write-Output 1"}
"""


@pytest.mark.parametrize("number, executed, skipped", [
    # Before the first change; the undo step of the first change.
    (1, ["look_thing"], ["Change thing", "Tweak thing", "Wipe thing"]),
    (2, ["change_thing", "look_thing"], ["Tweak thing", "Wipe thing"]),
])
def test_batch_changes_nothing_more_once_undo_cannot_be_written(qtbot, tmp_path, monkeypatch, number, executed, skipped):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_lost", yaml=UNDO_LOST_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    points = _stub_restore_point(monkeypatch)
    _, notices = _break_undo(monkeypatch, number)
    _answer_review(monkeypatch)
    _check(window, "change_thing", "tweak_thing", "look_thing", "wipe_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_undo_lost")
    assert _executed_action_ids(log_path) == executed
    assert len(points) == number - 1
    assert notices == [window._t("undo_lost_skipped").format(actions=", ".join(skipped))]
    assert notices[0] in window.console.toPlainText()
    [event] = _system_events(log_path, "undo_decision")
    assert event["decision"] == "skip" and "undo.ps1 could not be written" in event["output"]


def test_batch_after_a_lost_undo_runs_again_once_it_can_be_written(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_back", yaml=UNDO_LOST_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    real = undo.create_undo_script
    _break_undo(monkeypatch, 1)
    _answer_review(monkeypatch)
    _check(window, "change_thing")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    log_path = audit_log_path(tmp_path, "run_undo_back")
    assert _executed_action_ids(log_path) == []

    monkeypatch.setattr(undo, "create_undo_script", real)
    _check(window, "change_thing")
    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)
    assert _executed_action_ids(log_path) == ["change_thing"]


def test_a_failed_rewrite_of_an_unchanged_undo_script_is_not_taken_for_written(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_cut", yaml=UNDO_LOST_YAML)
    assert window._write_undo_script() is True
    path = window._undo_script_path
    path.unlink()

    def cut_short(*args, **kwargs):
        path.write_bytes(b"")
        raise OSError("disk full")

    monkeypatch.setattr(undo, "create_undo_script", cut_short)
    assert window._write_undo_script() is False
    assert window._write_undo_script() is False


def test_second_batch_does_not_start_when_the_drive_no_longer_takes_undo(qtbot, tmp_path, monkeypatch):
    # undo.ps1 is there and nothing in it changed - the drive filled up since.
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_second", yaml=UNDO_LOST_YAML)
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    points = _stub_restore_point(monkeypatch)
    assert window._write_undo_script() is True
    _, notices = _break_undo(monkeypatch, 1)
    _answer_review(monkeypatch)
    _check(window, "change_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert _executed_action_ids(audit_log_path(tmp_path, "run_undo_second")) == []
    assert points == [] and len(notices) == 1


def test_write_retry_also_writes_the_lost_undo_script(qtbot, tmp_path, monkeypatch):
    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_retry", yaml=UNDO_LOST_YAML)
    real = undo.create_undo_script
    _break_undo(monkeypatch, 1)
    window._undo_steps.append("Undo-One")
    assert window._write_undo_script() is False

    window._on_write_retry()
    assert window._write_failures > 0
    assert window.statusBar().currentMessage() == window._t("write_retry_failed")

    monkeypatch.setattr(undo, "create_undo_script", real)
    window._on_write_retry()
    assert window._write_failures == 0
    assert "Undo-One" in window._undo_script_path.read_text(encoding="utf-8-sig")


def _start_two_uninstalls(qtbot, tmp_path, monkeypatch, run_id, names):
    from portablefix import uninstaller

    ran = []
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: ran.append(p.name) or (True, "ok"))
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, run_id, [_fake_installed_program(n, registry_path=rf"SOFTWARE\Uninstall\{i}") for i, n in enumerate(names)],
        dry_run=False,
    )
    _stub_restore_point(monkeypatch)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    for row in (r for r in _panel_rows(card) if isinstance(r, _Row)):
        row.setChecked(True)
    return window, card, ran


def test_program_name_with_half_a_surrogate_pair_still_gets_into_undo(qtbot, tmp_path, monkeypatch):
    from portablefix.gui.main_window import _thread_running

    window, card, ran = _start_two_uninstalls(qtbot, tmp_path, monkeypatch, "run_undo_surrogate", ["Bad \ud800 App", "Good App"])
    _primary_button(card).click()
    qtbot.waitUntil(lambda: len(ran) == 2 and not _thread_running(window._uninstall_runner), timeout=10000)
    qtbot.waitUntil(_tool_page(card).select_shown_button.isEnabled, timeout=10000)

    text = (tmp_path / "Backups" / "run_undo_surrogate" / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "Bad ? App" in text and "Good App" in text


def test_uninstall_stops_when_recording_a_program_fails_unexpectedly(qtbot, tmp_path, monkeypatch):
    from portablefix.gui.main_window import _thread_running

    window, card, ran = _start_two_uninstalls(qtbot, tmp_path, monkeypatch, "run_undo_crash", ["App One", "App Two"])
    _, notices = _break_undo(monkeypatch, 99)
    monkeypatch.setattr(window, "_log_panel_action", lambda *a, **k: (_ for _ in ()).throw(TypeError("boom")))
    with qtbot.captureExceptions() as exceptions:
        _primary_button(card).click()
        qtbot.waitUntil(lambda: bool(notices), timeout=10000)
        qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    assert len(ran) == 1
    # undo.ps1 is not to blame, so the message does not name it.
    left = next(name for name in ("App One", "App Two") if name not in ran)
    assert notices == [window._t("record_failed_skipped").format(actions=left)]
    assert [kind for kind, *_ in exceptions] == [TypeError]


def test_closing_while_the_runner_waits_for_undo_starts_no_further_program(qtbot, tmp_path, monkeypatch):
    window, card, ran = _start_two_uninstalls(qtbot, tmp_path, monkeypatch, "run_undo_close", ["App One", "App Two"])
    window.show()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    real, writes = undo.create_undo_script, []

    def write(*args, **kwargs):
        writes.append(1)
        if len(writes) == 2:
            # The first program ended; its runner waits for this very write.
            window.close()
        return real(*args, **kwargs)

    monkeypatch.setattr(undo, "create_undo_script", write)
    _primary_button(card).click()

    qtbot.waitUntil(lambda: window._closed, timeout=10000)
    assert len(ran) == 1 and len(writes) == 2


def test_destructive_action_is_skipped_when_undo_is_lost_after_the_hive_backup(qtbot, tmp_path, monkeypatch):
    from portablefix import hive_backup

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_undo_hive")
    monkeypatch.setattr(window, "_show_batch_summary", lambda path: None)
    backups = []
    monkeypatch.setattr(hive_backup, "save_hives", _fake_save_hives(backups))
    _, notices = _break_undo(monkeypatch, 2)
    _answer_review_with_hive_backup(monkeypatch)
    _check(window, "wipe_thing", "tweak_one", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert len(backups) == 1
    assert _executed_action_ids(audit_log_path(tmp_path, "run_undo_hive")) == ["look_thing"]
    assert notices == [window._t("undo_lost_skipped").format(actions="Wipe thing, Tweak one")]


def test_action_that_restarts_windows_is_held_back_without_undo(qtbot, tmp_path, monkeypatch):
    from portablefix import batch_resume

    window = _restart_window(qtbot, tmp_path, monkeypatch, "run_undo_restart")
    _, notices = _break_undo(monkeypatch, 1)
    _answer_review(monkeypatch)
    _check(window, "offline_thing", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_undo_restart")
    assert _executed_action_ids(log_path) == ["look_thing"]
    assert notices == [window._t("undo_lost_skipped").format(actions="Offline scan")]
    # No restart comes, so nothing says one does.
    assert _system_events(log_path, "restart_pending") == []
    assert batch_resume.load_pending(tmp_path) is None


@pytest.mark.parametrize("broken", ["report", "audit"])
def test_action_that_restarts_windows_is_held_back_without_report_or_audit_record(qtbot, tmp_path, monkeypatch, broken):
    from portablefix import batch_resume, report
    from portablefix.gui import main_window as main_window_module

    window = _restart_window(
        qtbot, tmp_path, monkeypatch, "run_record_lost", yaml=RESTART_YAML.replace("offline_thing", "offline_one") + """
  - {id: offline_two, label_sk: D, label_en: Second scan, risk: REQUIRES_REBOOT, restarts_pc: true, changes_system: false, command: "Write-Output 1"}
""",
    )
    _, notices = _break_undo(monkeypatch, 99)
    _answer_review(monkeypatch)
    failures = []
    if broken == "report":
        real_report = report.generate_report

        def generate(*args, **kwargs):
            if kwargs.get("pending_entry") is not None:
                failures.append(1)
                raise OSError("disk full")
            return real_report(*args, **kwargs)

        monkeypatch.setattr(report, "generate_report", generate)
    else:
        real_append = main_window_module.append_entry

        def append(base_dir, run_id, entry):
            if entry.action_id == "restart_pending":
                failures.append(1)
                raise OSError("disk full")
            real_append(base_dir, run_id, entry)

        monkeypatch.setattr(main_window_module, "append_entry", append)
    _check(window, "offline_one", "offline_two", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    log_path = audit_log_path(tmp_path, "run_record_lost")
    assert failures == [1]
    assert _executed_action_ids(log_path) == ["look_thing"]
    assert notices == [window._t("restart_record_lost_skipped").format(actions="Offline scan, Second scan")]
    assert _system_events(log_path, "restart_pending") == []
    [event] = _system_events(log_path, "restart_decision")
    assert event["decision"] == "skip"
    assert batch_resume.load_pending(tmp_path) is None
    # The report written at the end does not speak of a restart either.
    [html] = (tmp_path / "Reports").glob("*.html")
    assert window._t("report_restart_immediate") not in html.read_text(encoding="utf-8")


@pytest.mark.parametrize("number, count", [(1, 0), (2, 1)])
def test_uninstall_stops_once_undo_cannot_be_written(qtbot, tmp_path, monkeypatch, number, count):
    from portablefix import uninstaller
    from portablefix.gui.main_window import _thread_running

    names = ["App One", "App Two"]
    ran = []
    monkeypatch.setattr(uninstaller, "uninstall_program", lambda p, *a, **k: ran.append(p.name) or (True, "ok"))
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_undo_uninst", [_fake_installed_program(n) for n in names], dry_run=False,
    )
    points = _stub_restore_point(monkeypatch)
    _, notices = _break_undo(monkeypatch, number)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    for name in names:
        _panel_checkbox(card, name).setChecked(True)

    _primary_button(card).click()
    qtbot.waitUntil(lambda: bool(notices), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._uninstall_runner), timeout=10000)
    qtbot.waitUntil(_tool_page(card).select_shown_button.isEnabled, timeout=10000)

    assert len(ran) == count and len(points) == number - 1
    left = [name for name in names if name not in ran]
    assert len(notices) == 1 and all(name in notices[0] for name in left)
    # What was not uninstalled stays in the list.
    assert sorted(n for n in names if any(r.text().startswith(n) for r in _panel_rows(card))) == left
    [event] = _system_events(audit_log_path(tmp_path, "run_undo_uninst"), "undo_decision")
    assert event["decision"] == "skip" and all(name in event["output"] for name in left)


@pytest.mark.parametrize("number, count", [(1, 0), (2, 1)])
def test_leftover_cleanup_stops_once_undo_cannot_be_written(qtbot, tmp_path, monkeypatch, number, count):
    from portablefix import uninstaller

    orphans = [_fake_installed_program(f"Tool {n}", location=rf"C:\Gone\{n}") for n in ("One", "Two")]
    removed = []
    monkeypatch.setattr(backup_acl, "secured_backup_dir", lambda: tmp_path / "Secured")
    monkeypatch.setattr(uninstaller, "backup_registry_key", lambda *a: True)
    monkeypatch.setattr(uninstaller, "remove_registry_key", lambda hive, path: removed.append(path) or True)
    window, card = _uninstaller_window(
        qtbot, tmp_path, monkeypatch, "run_undo_orphan", [_fake_installed_program("Some App")], dry_run=True, orphans=orphans,
    )
    points = _stub_restore_point(monkeypatch)
    _panel_checkbox(card, "Some App").setChecked(True)
    _primary_button(card).click()
    window.mode_live_button.click()
    _, notices = _break_undo(monkeypatch, number)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    for orphan in orphans:
        _panel_checkbox(card, orphan.name).setChecked(True)

    _panel_button(card, window._t("uninstaller_clean_leftovers_button")).click()
    qtbot.waitUntil(lambda: bool(notices), timeout=10000)

    assert removed == [o.registry_path for o in orphans[:count]] and len(points) == number - 1
    assert notices == [window._t("undo_lost_skipped").format(actions=", ".join(o.name for o in orphans[count:]))]


@pytest.mark.parametrize("number, count", [(1, 0), (2, 1)])
def test_program_updates_stop_once_undo_cannot_be_written(qtbot, tmp_path, monkeypatch, number, count):
    from portablefix import winget_updates
    from portablefix.gui.main_window import _thread_running

    first = _fake_outdated_package()
    second = winget_updates.OutdatedPackage(
        name="Fake Player", id="Fake.Player", installed_version="1.0", available_version="2.0", source="winget",
    )
    ran = []
    monkeypatch.setattr(winget_updates, "update_package", lambda p, *a, **k: ran.append(p.id) or (True, "ok", 0))
    window, card, _row = _winget_window(qtbot, tmp_path, monkeypatch, "run_undo_winget", False, first)
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [first, second])

    def rows():
        return [cb for cb in _panel_rows(card) if cb.toolTip() in (first.id, second.id)]

    _panel_button(card, window._t("winget_refresh_button")).click()
    qtbot.waitUntil(lambda: len(rows()) == 2, timeout=10000)
    points = _stub_restore_point(monkeypatch)
    _, notices = _break_undo(monkeypatch, number)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    for row in rows():
        row.setChecked(True)

    _primary_button(card).click()
    qtbot.waitUntil(lambda: bool(notices), timeout=10000)
    qtbot.waitUntil(lambda: not _thread_running(window._winget_update_runner), timeout=10000)
    qtbot.waitUntil(_panel_button(card, window._t("winget_refresh_button")).isEnabled, timeout=10000)

    assert len(ran) == count and len(points) == number - 1
    [event] = _system_events(audit_log_path(tmp_path, "run_undo_winget"), "undo_decision")
    left = {first.id, second.id} - set(ran)
    assert len(notices) == 1 and all(f"_winget/{pid}" in event["output"] for pid in left)
    assert not any(f"_winget/{pid}" in event["output"] for pid in ran)


# --- the Rust engine (settings.rust_engine, portablefix/rust_engine.py) ------


def _engine_window(qtbot, tmp_path, monkeypatch, run_id):
    window = _review_window(qtbot, tmp_path, monkeypatch, run_id)
    (tmp_path / "App").mkdir()
    (tmp_path / "App" / "pfx.exe").write_bytes(b"pfx")
    return window


def _engine_jobs(monkeypatch):
    """What the window asks of pfx.exe; Python then runs it, as when pfx.exe is missing."""
    from portablefix import rust_engine

    jobs = []

    def unavailable(job):
        jobs.append(job)
        raise rust_engine.EngineUnavailable("test")

    monkeypatch.setattr(rust_engine, "_engine_for", unavailable)
    return jobs


@pytest.mark.parametrize("point, hives", [
    ("done", "done"), ("done", "declined"), ("done", "declined_confirmed"),
    ("declined_confirmed", "done"), ("declined_confirmed", "declined"), ("declined_confirmed", "declined_confirmed"),
])
def test_the_engine_is_told_what_became_of_each_backup(qtbot, tmp_path, monkeypatch, point, hives):
    from portablefix import hive_backup, restore_point as restore_point_module

    window = _engine_window(qtbot, tmp_path, monkeypatch, "run_engine_told")
    jobs = _engine_jobs(monkeypatch)
    monkeypatch.setattr(restore_point_module, "create_restore_point", lambda d: (point == "done", ""))
    monkeypatch.setattr(hive_backup, "save_hives", _fake_save_hives([], success=hives == "done"))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.Yes)
    # "declined": offered on the review and left unticked. Only a failed backup is asked about, so only it is "confirmed".
    _answer_review_with_hive_backup(monkeypatch, hive=hives != "declined")
    _check(window, "wipe_thing", "look_thing")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    assert {j.action.id: (j.accept_risk, j.restore_point, j.hive_backup) for j in jobs} == {
        "wipe_thing": ("DESTRUCTIVE", point, hives), "look_thing": ("", "", ""),
    }
    assert "the Python engine runs this action" in window.console.toPlainText()


def test_the_engine_gets_no_restart_and_nothing_while_the_setting_is_off(qtbot, tmp_path, monkeypatch):
    import dataclasses

    window = _engine_window(qtbot, tmp_path, monkeypatch, "run_engine_off")
    _, look = window._find_action("look_thing")
    restarts = dataclasses.replace(look, restarts_pc=True)
    window.settings.rust_engine = False
    assert window._engine_job(look, dry_run=True) is None
    window.settings.rust_engine = True
    assert window._engine_job(look, dry_run=True).dry_run
    assert window._engine_job(restarts, dry_run=False) is None
    assert window._engine_job(restarts, dry_run=True) is not None


def test_what_the_engine_reports_goes_into_the_windows_own_record(qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from portablefix import action_service, rust_engine

    window = _engine_window(qtbot, tmp_path, monkeypatch, "run_engine_record")

    def run(self, emit):
        self.captured_output, self.engine_run_id = ["from the engine"], "engine-1"
        self._engine = SimpleNamespace(send=lambda *args, **fields: None)
        self.undo = action_service.UndoOutcome(steps=["Write-Output 'engine-undo'"])
        self.recorded = self._job.action.id != "tweak_one"
        return 0

    monkeypatch.setattr(rust_engine.EngineRun, "run", run)
    failures = []
    monkeypatch.setattr(window, "_report_write_failure", lambda: failures.append(1))
    monkeypatch.setattr(window, "_report_skipped_without_undo", lambda *a: None)
    _answer_review(monkeypatch)
    _check(window, "tweak_one", "tweak_two")

    window.run_selected_actions()
    _wait_batch_idle(qtbot, window)

    # tweak_one was not recorded by the engine: nothing more is changed after it.
    assert _executed_action_ids(audit_log_path(tmp_path, "run_engine_record")) == ["tweak_one"]
    assert failures
    assert '"engine_run": "engine-1"' in audit_log_path(tmp_path, "run_engine_record").read_text(encoding="utf-8")
    assert "engine-undo" in (tmp_path / "Backups" / "run_engine_record" / "undo.ps1").read_text(encoding="utf-8-sig")


def test_closing_the_window_ends_the_engine(qtbot, tmp_path, monkeypatch):
    from portablefix import rust_engine

    window = _review_window(qtbot, tmp_path, monkeypatch, "run_engine_close")
    stopped = []
    monkeypatch.setattr(rust_engine, "stop", lambda: stopped.append(1))
    window.close()
    assert stopped

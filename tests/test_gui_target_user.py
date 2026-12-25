"""GUI side of over-the-shoulder elevation (research G25): the banner, the
prelude handed to every action, the audit fields and undo.ps1. A module of
its own, run one test per process like the other GUI tests."""

import dataclasses
import functools
import json
from types import SimpleNamespace

import pytest

from portablefix import target_user
from portablefix.audit_log import audit_log_path
from portablefix.target_user import TargetUser

ACTIONS = (
    "module_id: m13_debloat\n"
    "category: CLEANUP\n"
    "actions:\n"
    "  - {id: user_tweak, label_sk: Tweak, label_en: Tweak, risk: SAFE,"
    " command: \"Write-Output $__pfUserHive\","
    " undo_command: \"Remove-ItemProperty -Path ($__pfUserHive + '\\\\X') -Name Y\"}\n"
    "  - {id: machine_tweak, label_sk: Stroj, label_en: Machine, risk: SAFE,"
    " command: \"Write-Output 1\", undo_command: \"Write-Output undo-machine\"}\n"
)

TECH = "S-1-5-21-1111-2222-3333-1001"
CLIENT = "S-1-5-21-1111-2222-3333-1002"
CLIENT_HIVE = f"Registry::HKEY_USERS\\{CLIENT}"
RUN_ID = "20260925T100000-g25a"

DIFFERENT = TargetUser(
    status=target_user.DIFFERENT, process_sid=TECH, process_user="PC\\technik",
    target_sid=CLIENT, target_user="PC\\klient", session_id=1,
)
SAME = TargetUser(
    status=target_user.SAME, process_sid=TECH, process_user="PC\\technik",
    target_sid=TECH, target_user="PC\\technik", session_id=1,
)
AMBIGUOUS = TargetUser(
    status=target_user.AMBIGUOUS, process_sid=TECH, process_user="PC\\technik",
    target_sid=TECH, target_user="PC\\technik", session_id=1,
)


@pytest.fixture
def make_window(make_window):
    return functools.partial(
        make_window, run_id=RUN_ID, language="sk", dry_run=False, module_id="m13_debloat", actions_yaml=ACTIONS,
    )


def _entries(tmp_path):
    path = audit_log_path(tmp_path, RUN_ID)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_chip_names_the_signed_in_user_when_elevated_as_someone_else(tmp_path, make_window):
    # D2: the ordinary case is the account chip, not a row across the window.
    window = make_window(target=DIFFERENT)
    assert window.target_user_banner.isHidden()
    chip = window.admin_label
    assert chip.text().endswith("→ PC\\klient")
    sentence = "Nastavenia používateľa pôjdu do profilu PC\\klient (prihlásený), nie do profilu technika (PC\\technik)."
    assert sentence in chip.toolTip() and sentence in chip.accessibleName()
    assert f"HKEY_USERS\\{CLIENT}" in chip.toolTip()


def test_banner_is_hidden_when_the_desktop_user_runs_portablefix(tmp_path, make_window):
    window = make_window(target=SAME)
    assert window.target_user_banner.isHidden()
    assert window.target_user_banner.text() == ""


def test_banner_is_hidden_when_detection_did_not_run(tmp_path, make_window):
    # An UNKNOWN target (detection failed, or off Windows) must stay silent.
    window = make_window(target=TargetUser())
    assert window.target_user_banner.isHidden()


def test_window_detects_the_target_itself_when_none_is_handed_over(tmp_path, monkeypatch, make_window):
    calls = []
    monkeypatch.setattr(target_user, "detect", lambda: calls.append(1) or DIFFERENT)
    window = make_window(target=None)
    assert calls == [1]
    assert window.target_user is DIFFERENT
    assert "PC\\klient" in window.admin_label.text()


def test_banner_warns_when_the_signed_in_user_is_uncertain(tmp_path, make_window):
    window = make_window(target=AMBIGUOUS, language="en")
    assert not window.target_user_banner.isHidden()
    assert "Could not tell for sure who is signed in" in window.target_user_banner.text()
    assert "PC\\technik" in window.target_user_banner.text()


def test_banner_survives_a_language_toggle(qtbot, tmp_path, make_window):
    window = make_window(target=DIFFERENT)
    # The start-up winget scan locks the language toggle while it runs.
    from portablefix.gui.main_window import _thread_running

    qtbot.waitUntil(lambda: not _thread_running(window._winget_scan_runner), timeout=90_000)
    window._on_toggle_language()
    assert window.admin_label.text().endswith("→ PC\\klient")
    assert window.admin_label.toolTip().startswith("User settings will go to the profile of PC\\klient")


def test_action_gets_the_prelude_and_its_audit_entry_the_target(tmp_path, monkeypatch, make_window):
    from portablefix.gui import main_window as mw

    plans = []

    class FakeRunner:
        def __init__(self, plan, parent=None, **kwargs):
            plans.append(plan)
            self.output_line = SimpleNamespace(connect=lambda slot: None)
            self._slots = []
            self.finished_with_code = SimpleNamespace(connect=self._slots.append)
            self.captured_output = []

        def start(self):
            for slot in self._slots:
                slot(0)

        def cancel(self):
            pass

        def wait(self, *args):
            return True

    monkeypatch.setattr(mw, "ActionRunner", FakeRunner)
    window = make_window(target=DIFFERENT)
    monkeypatch.setattr(window, "_run_next", lambda: None)
    module, action = window._find_action("user_tweak")

    window._dispatch_action(module, action)

    [plan] = plans
    assert plan.argv[-1].startswith(
        f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; $__pfUserHive = '{CLIENT_HIVE}'; $__pfUserSid = '{CLIENT}'; "
    )
    [entry] = [e for e in _entries(tmp_path) if e["action_id"] == "user_tweak"]
    assert entry["target_user"] == "PC\\klient"
    assert entry["target_user_sid"] == CLIENT
    assert entry["target_user_status"] == "different"


def test_undo_script_restores_the_same_profile(tmp_path, monkeypatch, make_window):
    window = make_window(target=DIFFERENT)
    monkeypatch.setattr(window, "_run_next", lambda: None)
    runner = SimpleNamespace(captured_output=["done"])

    window._on_action_finished("m13_debloat", "user_tweak", "cmd", 0, runner)
    window._on_action_finished("m13_debloat", "machine_tweak", "cmd", 0, runner)

    lines = (tmp_path / "Backups" / RUN_ID / "undo.ps1").read_text(encoding="utf-8-sig").splitlines()
    # undo.ps1 may run later as anyone - it carries the hive itself.
    assert f"$__pfUserHive = '{CLIENT_HIVE}'; $__pfUserSid = '{CLIENT}'; Remove-ItemProperty" in "\n".join(lines)
    # Steps that do not use it stay as they were.
    assert "Write-Output undo-machine" in lines


def test_system_events_and_panel_actions_record_the_target(tmp_path, make_window):
    window = make_window(target=DIFFERENT)

    window._log_system_event("risk_declined", None, "declined", decision="declined")
    window._log_panel_action("m11_uninstaller", "uninstall", "cmd", 0, "", False, "MODERATE")

    entries = _entries(tmp_path)
    assert len(entries) == 2
    for entry in entries:
        assert (entry["target_user_sid"], entry["target_user_status"]) == (CLIENT, "different")


def test_undo_step_without_a_known_target_clears_an_earlier_steps_hive(tmp_path, monkeypatch, make_window):
    # undo.ps1 runs every step in one scope: a step recorded while the
    # target was UNKNOWN must not inherit the hive an earlier step's prelude
    # set (a batch continued after a restart with a different detection).
    window = make_window(target=DIFFERENT)
    monkeypatch.setattr(window, "_run_next", lambda: None)
    runner = SimpleNamespace(captured_output=["done"])
    window._on_action_finished("m13_debloat", "user_tweak", "cmd", 0, runner)
    window.target_user = TargetUser()
    window._on_action_finished("m13_debloat", "user_tweak", "cmd", 0, runner)

    text = (tmp_path / "Backups" / RUN_ID / "undo.ps1").read_text(encoding="utf-8-sig")
    clear = "Remove-Variable __pfUserHive,__pfUserSid,__pfUserProfile,__pfUserAdminProt -EA SilentlyContinue; "
    assert clear + "Remove-ItemProperty" in text
    assert f"{clear}$__pfUserHive = '{CLIENT_HIVE}'; $__pfUserSid = '{CLIENT}'; " in text


def test_integrity_guard_entry_records_the_target(tmp_path, monkeypatch, make_window):
    from PySide6.QtWidgets import QMessageBox

    window = make_window(target=DIFFERENT)
    monkeypatch.setattr(window, "_app_dir_intact", lambda: False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
    window._queue = ["user_tweak"]

    window._run_next()

    [entry] = [e for e in _entries(tmp_path) if e["action_id"] == "integrity_guard"]
    assert (entry["target_user"], entry["target_user_sid"], entry["target_user_status"]) == (
        "PC\\klient", CLIENT, "different",
    )


def test_banner_names_administrator_protection_when_it_is_the_reason(tmp_path, make_window):
    window = make_window(target=dataclasses.replace(DIFFERENT, admin_protection=True))
    banner = window.target_user_banner
    assert not banner.isHidden()
    assert banner.text().startswith("Ochrana správcu (Administrator Protection) je zapnutá")
    assert "PC\\klient" in banner.text() and "PC\\technik" in banner.text()
    assert f"HKEY_USERS\\{CLIENT}" in banner.toolTip()
    assert banner.accessibleName() == banner.text()

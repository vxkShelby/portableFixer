import json
import os

import pytest

from portablefix.audit_log import audit_log_path
from main import _write_startup_diagnostics


def test_write_startup_diagnostics_logs_resolved_paths(tmp_path):
    raw_base_dir = tmp_path / "USB Fixer"
    base_dir = tmp_path / "USB Fixer"  # writable base dir == raw base dir in the common case

    _write_startup_diagnostics(raw_base_dir, base_dir, used_fallback=False, run_id="run_startup1", dry_run=False)

    log_path = audit_log_path(base_dir, "run_startup1")
    assert log_path.exists()
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["module_id"] == "_system"
    assert entry["action_id"] == "startup_diagnostics"
    assert entry["run_id"] == "run_startup1"
    assert entry["exit_code"] == 0
    assert str(raw_base_dir) in entry["output"]
    assert str(base_dir) in entry["output"]
    assert "used_fallback=False" in entry["output"]
    assert "temp_root=" in entry["output"]
    assert "windir_temp_root=" in entry["output"]


def test_write_startup_diagnostics_records_fallback_flag(tmp_path):
    raw_base_dir = tmp_path / "unwritable"
    fallback_dir = tmp_path / "TEMP" / "PortableFix"

    _write_startup_diagnostics(raw_base_dir, fallback_dir, used_fallback=True, run_id="run_startup2", dry_run=True)

    log_path = audit_log_path(fallback_dir, "run_startup2")
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
    assert "used_fallback=True" in entry["output"]
    assert entry["dry_run"] is True


def test_write_startup_diagnostics_swallows_write_failure(tmp_path, monkeypatch):
    import main as main_module

    def raise_oserror(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(main_module, "append_entry", raise_oserror)

    # Must not raise - a forensic breadcrumb failing to write is not fatal
    # to startup, same as every other best-effort disk write in this app.
    _write_startup_diagnostics(tmp_path, tmp_path, used_fallback=False, run_id="run_startup3", dry_run=False)
    assert not audit_log_path(tmp_path, "run_startup3").exists()


# --- main() wiring for the resilience fixes ---


def _fake_main_env(monkeypatch, base_dir, events):
    """Runs main() with every Windows/GUI dependency replaced by fakes that
    record what happened, in order."""
    from unittest.mock import MagicMock

    import main as main_module

    class FakeApp:
        def __init__(self, argv):
            pass

        def setStyle(self, *a):
            pass

        def setStyleSheet(self, sheet):
            events.append(("stylesheet", sheet))

        def setWindowIcon(self, *a):
            pass

        def installTranslator(self, translator):
            pass

        def exec(self):
            events.append("exec")
            return 0

    runner = MagicMock()
    runner.stop.side_effect = lambda *a, **k: events.append("integrity_stop")
    message_box = MagicMock()
    message_box.warning.side_effect = lambda parent, title, text: events.append(("warning", text))
    message_box.critical.side_effect = lambda parent, title, text: events.append(("critical", text))
    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda *a, **k: True)
    monkeypatch.setattr(main_module, "_other_instance_closing", lambda: False)
    monkeypatch.setattr(main_module.update_swap, "update_mutex_present", lambda: False)
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe"])
    monkeypatch.setattr(main_module, "_message_box", lambda text: events.append(("message_box", text)))
    # The real one would tidy this machine's own %TEMP%.
    monkeypatch.setattr(main_module.updater, "cleanup_update_leftovers", lambda *a, **k: [])
    monkeypatch.setattr(main_module, "QApplication", FakeApp)
    monkeypatch.setattr(main_module, "QMessageBox", message_box)
    # The parentless boxes go through _styled_box: answered by the same fake.
    monkeypatch.setattr(
        main_module, "_styled_box",
        lambda kind, title, text, *buttons: getattr(message_box, kind)(None, title, text, *buttons),
    )
    monkeypatch.setattr(
        main_module, "_startup_failed_box",
        lambda language, exc: events.append(("critical", f"{main_module.i18n.translate('startup_failed', language)}:\n{exc}")),
    )
    monkeypatch.setattr(main_module, "get_base_dir", lambda: base_dir)
    monkeypatch.setattr(main_module, "install_excepthook", lambda *a: None)
    monkeypatch.setattr(main_module, "install_native_logging", lambda *a: None)
    monkeypatch.setattr(main_module.install_registry, "sync_display_version", lambda *a: 0)
    monkeypatch.setattr(main_module, "is_admin", lambda: False)
    # Would change this test process's own PATH on an elevated runner.
    monkeypatch.setattr(main_module, "harden_environment", lambda: None)
    monkeypatch.setattr(main_module, "MainWindow", MagicMock())
    monkeypatch.setattr(main_module, "IntegrityCheckRunner", MagicMock(return_value=runner))
    # A real wizard would wait for a click (U4); tests opt in.
    monkeypatch.setattr(main_module.first_run, "run_once", lambda settings: False)
    return main_module


def test_main_saves_the_first_run_wizard_choices_before_building_the_window(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)

    def wizard(settings):
        settings.first_run_seen, settings.home_mode = True, True
        return True

    monkeypatch.setattr(main_module.first_run, "run_once", wizard)
    main_module.main()
    from portablefix.settings import load_settings

    assert load_settings(main_module.get_base_dir()).home_mode is True
    assert main_module.MainWindow.call_args.kwargs["settings"].home_mode is True
    # The start card opens by itself right after the wizard.
    main_module.MainWindow.return_value.first_run_banner.setVisible.assert_called_once_with(True)


def test_main_leaves_the_start_card_alone_without_the_wizard(tmp_path, monkeypatch):
    main_module = _fake_main_env(monkeypatch, tmp_path, [])
    main_module.main()
    main_module.MainWindow.return_value.first_run_banner.setVisible.assert_not_called()


def test_main_starts_in_preview_on_another_pc_and_says_so(tmp_path, monkeypatch):
    from portablefix.settings import Settings, load_settings, save_settings

    main_module = _fake_main_env(monkeypatch, tmp_path, [])
    base_dir = main_module.get_base_dir()
    save_settings(base_dir, Settings(language="en", dry_run=False, last_host="another-pc"))
    main_module.main()
    assert main_module.MainWindow.call_args.kwargs["settings"].dry_run is True
    [call] = main_module.MainWindow.return_value._append_console.call_args_list
    assert "Preview only" in call.args[0]
    saved = load_settings(base_dir)
    assert saved.dry_run is True and saved.last_host == main_module.socket.gethostname()


def test_main_stops_the_integrity_check_after_the_event_loop_ends(tmp_path, monkeypatch):
    # Destroying the window while its IntegrityCheckRunner still hashes
    # aborts the process (see test_integrity) - main() must stop it first.
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)

    assert main_module.main() == 0
    assert events.index("exec") < events.index("integrity_stop")


def test_main_sets_no_app_wide_stylesheet(tmp_path, monkeypatch):
    # Review G10: an app-level sheet doubled the window build time; the
    # window and its dialogs carry their own.
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    main_module.main()
    assert not [e for e in events if isinstance(e, tuple) and e[0] == "stylesheet"]


def test_parentless_boxes_carry_the_stylesheet_themselves(monkeypatch):
    # research-accessibility.md Finding 3: High Contrast users need their
    # system colors - the dark theme must not be forced on them.
    import main as main_module
    from portablefix.gui import style

    real = main_module.QMessageBox
    seen = []

    class FakeBox:
        Icon = real.Icon

        def __init__(self, icon, title, text, buttons):
            seen.append(icon)

        def setStyleSheet(self, sheet):
            seen.append(sheet)

        def exec(self):
            return real.StandardButton.Yes.value

    monkeypatch.setattr(main_module, "QMessageBox", FakeBox)
    monkeypatch.setattr(style, "is_high_contrast", lambda: False)
    sheet = style.stylesheet()
    assert sheet
    assert main_module._styled_box("question", "t", "x", real.Yes | real.No) == real.Yes
    monkeypatch.setattr(style, "is_high_contrast", lambda: True)
    main_module._styled_box("warning", "t", "x")
    assert seen == [real.Icon.Question, sheet, real.Icon.Warning, ""]


def test_main_reports_the_outcome_of_the_last_update_once(tmp_path, monkeypatch):
    from portablefix import i18n, updater

    events = []
    (tmp_path / "Data").mkdir()
    updater.update_status_path(tmp_path).write_text("rolled_back\n", encoding="ascii")
    main_module = _fake_main_env(monkeypatch, tmp_path, events)

    main_module.main()

    expected_start = i18n.translate("update_status_failed", "sk").split("{")[0]
    warnings = [e[1] for e in events if isinstance(e, tuple) and e[0] == "warning"]
    assert any(w.startswith(expected_start) for w in warnings), warnings
    assert not updater.update_status_path(tmp_path).exists()


def test_update_status_message_restores_stranded_modules_and_says_so(tmp_path):
    import main as main_module
    from portablefix import i18n

    (tmp_path / "Modules.old").mkdir()

    message = main_module._update_status_message(tmp_path, "en")

    assert (tmp_path / "Modules").is_dir()
    assert message == i18n.translate("update_status_interrupted", "en")


def test_update_status_message_finishes_a_swap_killed_before_the_data_copies(tmp_path):
    # Status 'in_progress' with every new folder already in place: the only
    # thing missing is the package's Data files, which startup installs
    # before cleanup_update_leftovers drops the stage - and says nothing.
    import main as main_module
    from portablefix import updater
    from test_updater import _swap_killed_after_the_renames

    install_dir, staged = _swap_killed_after_the_renames(tmp_path)

    assert main_module._update_status_message(install_dir, "en") is None

    assert (install_dir / "Data" / "SHA256SUMS").read_bytes() == (staged.stage_root / "Data" / "SHA256SUMS").read_bytes()
    assert not updater.update_status_path(install_dir).exists()


def test_a_failed_repair_of_an_interrupted_swap_is_retried_at_the_next_start(tmp_path, monkeypatch):
    import main as main_module
    from portablefix import i18n, updater
    from test_updater import _swap_killed_after_the_renames

    install_dir, staged = _swap_killed_after_the_renames(tmp_path)
    (tmp_path / "TEMP").mkdir()

    def start():
        message = main_module._update_status_message(install_dir, "en")
        updater.cleanup_update_leftovers(
            install_dir, temp_dir=tmp_path / "TEMP", log_dir=tmp_path / "none", current_version=staged.version,
        )
        return message

    def locked(*_args):
        raise PermissionError("locked by an antivirus")

    with monkeypatch.context() as patch:
        patch.setattr(updater.shutil, "copyfile", locked)
        assert start() == i18n.translate("update_status_interrupted", "en")
    assert updater.swap_in_progress(install_dir) and staged.stage_root.is_dir()

    new_sums = (staged.stage_root / "Data" / "SHA256SUMS").read_bytes()
    assert start() is None
    assert (install_dir / "Data" / "SHA256SUMS").read_bytes() == new_sums
    assert not updater.update_status_path(install_dir).exists() and not staged.stage_dir.exists()


def test_update_status_message_is_silent_after_a_clean_update(tmp_path):
    import main as main_module
    from portablefix import updater

    (tmp_path / "Data").mkdir()
    updater.update_status_path(tmp_path).write_text("ok\n", encoding="ascii")

    assert main_module._update_status_message(tmp_path, "sk") is None


def test_main_writes_a_crash_log_when_startup_fails(tmp_path, monkeypatch):
    # "Startup failed" dialogs used to leave no trace anywhere on disk.
    from portablefix.diagnostics import crash_log_path

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)

    def broken_window(**kwargs):
        raise ValueError("modules exploded")

    monkeypatch.setattr(main_module, "MainWindow", broken_window)

    assert main_module.main() == 1
    assert "ValueError: modules exploded" in crash_log_path(tmp_path).read_text(encoding="utf-8")
    # G2-4: through a box of its own, which carries the sheet itself.
    # F16: in the settings' language (Slovak by default), no longer an English literal.
    assert ("critical", "Spustenie zlyhalo:\nmodules exploded") in events


# --- Relaunch switches, mutexes and update leftovers ---


def test_parse_startup_args_strips_the_apps_own_switches():
    import main as main_module

    args = main_module._parse_startup_args(
        ["PortableFix.exe", "--post-update", "-style", "fusion", "--wait-pid", "12", "--wait-pid", "34",
         "--update-from-zip", "C:\\x y\\p.zip", "--sha256", "ab" * 32],
    )

    assert args.argv == ["PortableFix.exe", "-style", "fusion"]
    assert args.post_update is True
    assert args.wait_pids == [12, 34]
    assert args.update_zip == "C:\\x y\\p.zip"
    assert args.update_sha256 == "ab" * 32
    assert args.is_relaunch is True


def test_parse_startup_args_drops_a_malformed_wait_pid_and_a_dangling_switch():
    import main as main_module

    args = main_module._parse_startup_args(["PortableFix.exe", "--wait-pid", "abc", "--wait-pid"])

    assert args.argv == ["PortableFix.exe"]
    assert args.wait_pids == []
    assert args.is_relaunch is False


def test_main_removes_the_switches_from_argv_before_qt_sees_them(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    seen = []

    class RecordingApp(main_module.QApplication):
        def __init__(self, argv):
            seen.append(list(argv))

    monkeypatch.setattr(main_module, "QApplication", RecordingApp)
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--post-update", "--wait-pid", "7"])
    waited = []
    monkeypatch.setattr(main_module.update_swap, "wait_for_process_exit", lambda pid, timeout: waited.append((pid, timeout)))

    assert main_module.main() == 0
    assert seen == [["PortableFix.exe"]]
    assert waited == [(7, main_module._WAIT_PID_TIMEOUT_SEC)]


class _FakeMutexes:
    """update_swap.create_mutex/close_handle stand-ins: replays (handle,
    last error) results and records which handles were closed."""

    def __init__(self, results):
        self.results = list(results)
        self.closed = []

    def create(self, name):
        return self.results.pop(0)

    def close(self, handle):
        if handle:
            self.closed.append(handle)


def _patch_mutexes(monkeypatch, main_module, results):
    fake = _FakeMutexes(results)
    monkeypatch.setattr(main_module.update_swap, "create_mutex", fake.create)
    monkeypatch.setattr(main_module.update_swap, "close_handle", fake.close)
    monkeypatch.setattr(main_module, "_single_instance_handle", 0)
    return fake


def test_single_instance_lock_is_acquired_and_its_handle_kept(monkeypatch):
    import main as main_module

    fake = _patch_mutexes(monkeypatch, main_module, [(77, 0)])

    assert main_module._acquire_single_instance_lock() is True
    assert main_module._single_instance_handle == 77
    assert fake.closed == []


def test_single_instance_lock_treats_a_null_handle_as_another_instance(monkeypatch):
    # An elevated instance's mutex refuses a non-elevated CreateMutexW with
    # ERROR_ACCESS_DENIED and a NULL handle - that used to count as "not
    # running", so two instances locked each other's exe.
    import main as main_module

    _patch_mutexes(monkeypatch, main_module, [(0, 5)])

    assert main_module._acquire_single_instance_lock() is False


def test_single_instance_lock_retry_closes_its_own_handle_between_attempts(monkeypatch):
    import main as main_module

    fake = _patch_mutexes(monkeypatch, main_module, [(11, 183), (0, 5), (12, 0)])
    clock = iter(range(100))
    monkeypatch.setattr(main_module.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(main_module.time, "sleep", lambda s: None)

    assert main_module._acquire_single_instance_lock(retry_sec=30) is True
    # Holding on to handle 11 would have kept the old name alive forever.
    assert fake.closed == [11]
    assert main_module._single_instance_handle == 12


def test_main_second_launch_shows_already_running(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda *a, **k: False)

    assert main_module.main() == 0
    boxes = [e[1] for e in events if isinstance(e, tuple) and e[0] == "message_box"]
    assert len(boxes) == 1 and "already running" in boxes[0]
    assert "exec" not in events


def test_a_start_while_the_old_window_is_closing_waits_for_it(tmp_path, monkeypatch):
    # G2-9: the hidden window still waits for its runners; "already running"
    # with nothing on screen was wrong, the new start waits for the exit.
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    retries = []
    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda retry_sec=0.0: retries.append(retry_sec) or len(retries) == 2)
    monkeypatch.setattr(main_module, "_other_instance_closing", lambda: True)

    assert main_module.main() == 0
    assert retries == [0.0, main_module._WAIT_PID_TIMEOUT_SEC]
    assert "exec" in events and not [e for e in events if isinstance(e, tuple) and e[0] == "message_box"]


def test_other_instance_closing_never_creates_the_closing_mutex(monkeypatch):
    # Creating it to look made two simultaneous starts see each other's probe
    # and wait 60 s with no window.
    import main as main_module

    _patch_mutexes(monkeypatch, main_module, [])  # any create_mutex call fails
    probed = []
    monkeypatch.setattr(main_module.update_swap, "mutex_present", lambda name: probed.append(name) or True)

    assert main_module._other_instance_closing() is True
    assert probed == [main_module.CLOSING_MUTEX_NAME]


def test_main_post_update_relaunch_retries_the_lock_and_exits_silently(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    retries = []

    def still_held(retry_sec=0.0):
        retries.append(retry_sec)
        return False

    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", still_held)
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--post-update"])

    assert main_module.main() == 0
    assert retries == [main_module._RELAUNCH_RETRY_SEC]
    assert not [e for e in events if isinstance(e, tuple) and e[0] == "message_box"]
    assert "exec" not in events


def test_main_refuses_to_start_while_an_update_is_replacing_the_files(tmp_path, monkeypatch):
    from portablefix import i18n

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    monkeypatch.setattr(main_module.update_swap, "update_mutex_present", lambda: True)
    locked = []
    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda *a, **k: locked.append(True) or True)

    assert main_module.main() == 0
    boxes = [e[1] for e in events if isinstance(e, tuple) and e[0] == "message_box"]
    assert boxes == [
        i18n.translate("update_in_progress_running", "sk") + "\n" + i18n.translate("update_in_progress_running", "en")
    ]
    assert locked == [] and "exec" not in events


def test_main_post_update_waits_for_the_update_mutex_to_go_away(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    present = iter([True, True, False])
    monkeypatch.setattr(main_module.update_swap, "update_mutex_present", lambda: next(present))
    monkeypatch.setattr(main_module.time, "sleep", lambda s: None)
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--post-update"])

    assert main_module.main() == 0
    assert "exec" in events
    assert not [e for e in events if isinstance(e, tuple) and e[0] == "message_box"]


def test_main_reports_a_handed_off_update_that_never_finished(tmp_path, monkeypatch):
    from portablefix import i18n, updater

    events = []
    (tmp_path / "Data").mkdir()
    updater.update_status_path(tmp_path).write_text("handed_off\n", encoding="ascii")
    main_module = _fake_main_env(monkeypatch, tmp_path, events)

    main_module.main()

    expected_start = i18n.translate("update_status_incomplete", "sk").split("{")[0]
    warnings = [e[1] for e in events if isinstance(e, tuple) and e[0] == "warning"]
    assert any(w.startswith(expected_start) for w in warnings), warnings


def test_main_cleans_up_update_leftovers_and_survives_a_failure(tmp_path, monkeypatch):
    from portablefix import updater

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    calls = []

    def broken_cleanup(install_dir):
        calls.append(install_dir)
        raise PermissionError("locked")

    monkeypatch.setattr(updater, "cleanup_update_leftovers", broken_cleanup)

    assert main_module.main() == 0
    assert calls == [tmp_path]
    assert "exec" in events


def test_dev_update_switch_needs_the_env_var(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    import main as main_module

    window = MagicMock()
    args = main_module._parse_startup_args(["PortableFix.exe", "--update-from-zip", "p.zip", "--sha256", "00"])

    monkeypatch.delenv("PORTABLEFIX_DEV_UPDATE", raising=False)
    main_module._start_dev_update(window, args, tmp_path)
    assert not window.start_local_update.called

    monkeypatch.setenv("PORTABLEFIX_DEV_UPDATE", "1")
    main_module._start_dev_update(window, args, tmp_path)
    window.start_local_update.assert_called_once_with(main_module.Path("p.zip"), "00")


def test_dev_update_switch_refuses_to_replace_a_git_working_tree(tmp_path, monkeypatch):
    # build.ps1 builds into the repo's own App\ - updating that "install"
    # would delete the working tree's Modules\ and Vendor\.
    from unittest.mock import MagicMock

    import main as main_module

    (tmp_path / ".git").mkdir()
    boxes = []
    monkeypatch.setattr(main_module, "_message_box", boxes.append)
    monkeypatch.setenv("PORTABLEFIX_DEV_UPDATE", "1")
    window = MagicMock()
    args = main_module._parse_startup_args(["PortableFix.exe", "--update-from-zip", "p.zip"])

    main_module._start_dev_update(window, args, tmp_path)

    assert not window.start_local_update.called
    assert len(boxes) == 1 and "git" in boxes[0]


def test_main_moves_a_frozen_build_off_the_app_folder(tmp_path, monkeypatch):
    # Started from App\ (a <= 1.11.4 shortcut, Explorer), every child the
    # app spawns would inherit App\ as its cwd - and one that outlives the
    # app (m02 restarts explorer.exe) blocks the next update's App rename.
    import os

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    (tmp_path / "App").mkdir()
    monkeypatch.chdir(tmp_path / "App")
    monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)

    main_module.main()

    assert os.path.samefile(os.getcwd(), tmp_path)


def test_leave_app_folder_keeps_a_relative_dev_zip_pointing_at_the_same_file(tmp_path, monkeypatch):
    import os

    import main as main_module

    (tmp_path / "App").mkdir()
    monkeypatch.chdir(tmp_path / "App")
    monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(main_module, "get_base_dir", lambda: tmp_path)
    args = main_module._parse_startup_args(["PortableFix.exe", "--update-from-zip", "p.zip"])

    main_module._leave_app_folder(args)

    assert os.path.samefile(os.getcwd(), tmp_path)
    assert main_module.Path(args.update_zip).resolve() == (tmp_path / "App" / "p.zip").resolve()


def test_leave_app_folder_is_a_no_op_when_running_from_source(tmp_path, monkeypatch):
    import os

    import main as main_module

    monkeypatch.chdir(tmp_path)
    monkeypatch.delattr(main_module.sys, "frozen", raising=False)
    monkeypatch.setattr(main_module, "get_base_dir", lambda: tmp_path / "elsewhere")

    main_module._leave_app_folder(main_module._parse_startup_args(["main.py"]))

    assert os.path.samefile(os.getcwd(), tmp_path)


def _age(path, days):
    import os
    import time

    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def test_cleanup_update_leftovers_removes_only_old_or_stale_items(tmp_path):
    from portablefix import updater

    temp = tmp_path / "TEMP"
    logs = temp / "PortableFixUpdate"
    install = tmp_path / "USB Fixer"
    logs.mkdir(parents=True)
    install.mkdir()
    old_download = temp / "PortableFixUpdate_old"
    new_download = temp / "PortableFixUpdate_new"
    for folder in (old_download, new_download):
        folder.mkdir()
        (folder / "PortableFix-update.zip").write_bytes(b"zip")
    _age(old_download, 2)
    legacy_script = temp / "portablefix_update_1234.ps1"
    legacy_script.write_text("x", encoding="ascii")
    old_log, new_log = logs / "launch_1.txt", logs / "launch_2.txt"
    old_popen, old_swap = logs / "popen_launch_1.log", logs / "swap_1_ab.ps1"
    for f in (old_log, new_log, old_popen, old_swap):
        f.write_text("x", encoding="ascii")
    for f in (old_log, old_popen, old_swap):
        _age(f, 15)
    unrelated = temp / "someone_elses.txt"
    unrelated.write_text("x", encoding="ascii")
    _age(unrelated, 30)

    removed = updater.cleanup_update_leftovers(install, temp_dir=temp, log_dir=logs, current_version="1.12.0")

    assert set(removed) == {old_download, legacy_script, old_log, old_popen, old_swap}
    assert new_download.exists() and new_log.exists() and unrelated.exists() and logs.is_dir()


def _make_stage(install, version, days_old=0):
    stage = install / "_update_stage"
    (stage / "PortableFix" / "App").mkdir(parents=True)
    if version is not None:
        (stage / "version.txt").write_text(version, encoding="utf-8")
    if days_old:
        _age(stage, days_old)
    return stage


@pytest.mark.parametrize(
    ("version", "days_old", "kept"),
    [
        ("1.13.0", 0, True),  # newer and fresh: a retry could still use it
        ("1.13.0", 2, False),  # abandoned
        ("1.12.0", 0, False),  # already installed (or older)
        (None, 0, False),  # unknown version
        ("1.\u00b3\u2070", 0, False),  # unreadable version: removed, never a startup crash
    ],
)
def test_cleanup_update_leftovers_keeps_only_a_fresh_newer_stage(tmp_path, version, days_old, kept):
    from portablefix import updater

    install = tmp_path / "install"
    stage = _make_stage(install, version, days_old)
    (tmp_path / "TEMP").mkdir()

    updater.cleanup_update_leftovers(install, temp_dir=tmp_path / "TEMP", log_dir=tmp_path / "none", current_version="1.12.0")

    assert stage.exists() is kept


# --- G03: continue a batch after a restart -------------------------------------

def _save_resume(base_dir, **overrides):
    from portablefix import batch_resume

    values = dict(run_id="20260925T090000-first", action_ids=["sfc_scannow"], restart_after="disk_full_scan_reboot")
    values.update(overrides)
    batch_resume.save_pending(base_dir, batch_resume.PendingBatch(**values))


def _answer_resume(main_module, answer):
    asked = []

    def question(parent, title, text, buttons):
        asked.append(text)
        return getattr(main_module.QMessageBox, answer)

    main_module.QMessageBox.question.side_effect = question
    return asked


def test_main_offers_a_saved_batch_and_continues_it_under_its_run_id(tmp_path, monkeypatch):
    from portablefix import batch_resume

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    _save_resume(tmp_path)
    asked = _answer_resume(main_module, "Yes")

    main_module.main()

    assert len(asked) == 1 and "sfc_scannow" in asked[0]
    window_kwargs = main_module.MainWindow.call_args.kwargs
    assert window_kwargs["run_id"] == "20260925T090000-first"
    # Only the review screen is opened - the window decides nothing alone.
    [call] = main_module.MainWindow.return_value.resume_batch.call_args_list
    assert call.args[0].action_ids == ["sfc_scannow"]
    # Consumed by the window when the batch starts, not here.
    assert batch_resume.resume_path(tmp_path).exists()


def test_main_discards_a_declined_batch_and_logs_the_answer(tmp_path, monkeypatch):
    from portablefix import batch_resume
    from portablefix.audit_log import audit_log_path

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    _save_resume(tmp_path)
    _answer_resume(main_module, "No")

    main_module.main()

    assert not batch_resume.resume_path(tmp_path).exists()
    assert main_module.MainWindow.call_args.kwargs["run_id"] != "20260925T090000-first"
    main_module.MainWindow.return_value.resume_batch.assert_not_called()
    lines = audit_log_path(tmp_path, "20260925T090000-first").read_text(encoding="utf-8").splitlines()
    [entry] = [json.loads(line) for line in lines]
    assert entry["action_id"] == "resume_declined" and entry["decision"] == "declined"


def test_main_never_offers_a_batch_saved_on_another_computer(tmp_path, monkeypatch):
    from portablefix import batch_resume

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    batch_resume.save_pending(
        tmp_path, batch_resume.PendingBatch(run_id="r", action_ids=["a"]), computer="SOME-OTHER-PC",
    )
    asked = _answer_resume(main_module, "Yes")

    main_module.main()

    assert asked == []
    assert not batch_resume.resume_path(tmp_path).exists()
    main_module.MainWindow.return_value.resume_batch.assert_not_called()


# --- G32: bundled fonts and the icon are parsed in-process -------------------

def test_frozen_app_loads_the_bundled_fonts_only_while_vendor_matches_the_signed_manifest(tmp_path, monkeypatch):
    import hashlib

    import main as main_module
    from signing_keys import VERSION_LINE, sign_for_tests

    fonts = tmp_path / "Vendor" / "Fonts"
    fonts.mkdir(parents=True)
    for name in main_module.FONT_FILES:
        (fonts / name).write_bytes(b"font " + name.encode())
    expected = [fonts / name for name in main_module.FONT_FILES]
    assert main_module._trusted_font_paths(tmp_path) == expected  # from source: no manifest to demand

    monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
    assert main_module._trusted_font_paths(tmp_path) == []  # no signed manifest
    (tmp_path / "Data").mkdir()
    lines = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  Vendor/Fonts/{p.name}\n" for p in expected)
    (tmp_path / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(VERSION_LINE + lines.encode()))
    assert main_module._trusted_font_paths(tmp_path) == expected

    expected[0].write_bytes(b"planted")
    assert main_module._trusted_font_paths(tmp_path) == []


def test_frozen_app_takes_its_icon_from_inside_the_exe_not_the_drive(tmp_path, monkeypatch):
    from portablefix import paths

    assert paths.app_icon_path(tmp_path) == tmp_path / "portablefix.ico"
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
    assert paths.app_icon_path(tmp_path) == tmp_path / "meipass" / "portablefix.ico"

def test_installer_app_mutex_is_the_single_instance_mutex():
    # Inno's AppMutex only works if it names the mutex the app really holds.
    import re
    from pathlib import Path

    import main as main_module

    iss = (Path(__file__).resolve().parent.parent / "installer" / "PortableFix.iss").read_text(encoding="utf-8")
    assert re.search(r"^AppMutex=(.+?)\s*$", iss, re.M).group(1) == main_module._SINGLE_INSTANCE_MUTEX_NAME


def test_main_takes_the_single_instance_mutex_exactly_once(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    calls = []
    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda *a, **k: calls.append(1) or True)

    assert main_module.main() == 0
    assert calls == [1]


def test_headless_run_puts_back_modules_stranded_by_an_interrupted_update(tmp_path, monkeypatch):
    # K11: without this the CLI reports an empty catalog after a cut-short swap.
    from portablefix import cli

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    (tmp_path / "Modules.old").mkdir()
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--preset", "x"])
    monkeypatch.setattr(cli, "run", lambda argv: events.append(sorted(p.name for p in tmp_path.iterdir())) or 0)

    assert main_module.main() == 0
    assert events[-1] == ["Modules"]


def test_headless_run_leaves_the_refusal_to_cli_and_never_repairs_beside_a_window(tmp_path, monkeypatch):
    # cli.run prints it (JSON with --json) and lets the read-only queries through.
    from portablefix import cli

    main_module = _fake_main_env(monkeypatch, tmp_path, [])
    (tmp_path / "Modules.old").mkdir()
    seen = []
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--list-actions", "--json"])
    monkeypatch.setattr(cli, "run", lambda argv, deps=None: seen.append((deps.refusal, deps.queries_allowed)) or 1)

    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", lambda *a, **k: False)
    assert main_module.main() == 1
    monkeypatch.setattr(main_module.update_swap, "update_mutex_present", lambda: True)
    assert main_module.main() == 1
    assert seen == [("PortableFix is already running.", True),
                    ("An update is being installed - try again in a minute.", False)]
    assert (tmp_path / "Modules.old").is_dir()


def test_headless_run_goes_to_pfx_without_the_lock_and_python_takes_it_back(tmp_path, monkeypatch):
    from portablefix import cli

    main_module = _fake_main_env(monkeypatch, tmp_path, [])
    monkeypatch.setattr(main_module.sys, "argv", ["PortableFix.exe", "--list-actions"])
    monkeypatch.setattr(main_module.update_swap, "update_mutex_present", lambda: False)
    monkeypatch.setattr(main_module.update_swap, "close_handle", lambda handle: None)
    free = [True, True, False]

    def acquire(*args, **kwargs):
        main_module._single_instance_handle = 5 if free.pop(0) else 0
        return bool(main_module._single_instance_handle)

    monkeypatch.setattr(main_module, "_acquire_single_instance_lock", acquire)
    monkeypatch.setattr(main_module, "_single_instance_handle", 0)
    held, answers = [], [4, None]

    def forward(argv, before_start=None):
        before_start()
        held.append(main_module._single_instance_handle)
        return answers.pop(0)

    ran = []
    monkeypatch.setattr(cli, "forward", forward)
    monkeypatch.setattr(cli, "run", lambda argv, deps=None: ran.append(deps and deps.refusal) or 0)
    assert main_module.main() == 4 and not ran
    # pfx did not start, and a window opened meanwhile: refused like any other time.
    assert main_module.main() == 0 and ran == ["PortableFix is already running."]
    assert held == [0, 0]


def test_qt_button_texts_follow_the_ui_language():
    # G8: Qt 6 asks for "&Yes" in the QPlatformTheme context, which
    # qtbase_sk.qm only has under QDialogButtonBox.
    from portablefix.settings import Settings

    import main as main_module

    settings = Settings(language="sk")
    translator = main_module._QtTextTranslator(settings)
    assert translator.translate("QPlatformTheme", "&Yes") == "Án&o"
    assert translator.translate("QPlatformTheme", "Cancel") == "Zrušiť"
    settings.language = "en"
    assert translator.translate("QPlatformTheme", "&Yes") == "&Yes"


def test_exit_gives_up_on_a_stuck_thread_without_letting_qt_abort(tmp_path, monkeypatch):
    # G3: a QThread still running at interpreter exit aborts with 0xC0000409;
    # the exit path waits a bounded time, then leaves through os._exit.
    from unittest.mock import MagicMock

    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    stuck = MagicMock()
    stuck.wait.return_value = False
    monkeypatch.setattr(main_module, "_ORPHANED_RUNNERS", [stuck])
    monkeypatch.setattr(main_module, "_EXIT_THREAD_WAIT_SEC", 0.01)

    def fake_exit(code):
        raise SystemExit(("os._exit", code))

    monkeypatch.setattr(main_module.os, "_exit", fake_exit)
    with pytest.raises(SystemExit) as exc:
        main_module.main()
    assert exc.value.code == ("os._exit", 0) and stuck.wait.called


def test_main_hardens_the_environment_before_anything_starts_a_process(tmp_path, monkeypatch):
    events = []
    main_module = _fake_main_env(monkeypatch, tmp_path, events)
    monkeypatch.setattr(main_module, "harden_environment", lambda: events.append("hardened"))
    monkeypatch.setenv("PORTABLEFIX_ROOT", "planted")
    main_module.main()
    assert events[0] == "hardened"
    # Where the catalog's scripts find the drive PortableFix runs from.
    assert os.environ["PORTABLEFIX_ROOT"] == str(main_module.get_base_dir())


def test_startup_failed_box_copies_the_report_and_opens_a_prefilled_issue(monkeypatch):
    import main as main_module

    real = main_module.QMessageBox
    clicks = iter([0, 1, 2, 3])  # copy, GitHub, send, Close
    copied, opened, sent = [], [], []

    class Button:
        def __init__(self, text):
            self.text = text

        def setText(self, text):
            self.text = text

        def setEnabled(self, enabled):
            self.enabled = enabled

    notes = []

    class FakeBox:
        Icon, ButtonRole, StandardButton = real.Icon, real.ButtonRole, real.StandardButton

        def __init__(self, *args):
            self.added = []

        def buttons(self):
            return []  # widths are checked on a real box, below

        def setStyleSheet(self, sheet):
            pass

        def setDetailedText(self, text):
            self.details = text

        def setInformativeText(self, text):
            notes.append(text)

        def addButton(self, *args):
            self.added.append(Button(args[0]))
            return self.added[-1]

        def exec(self):
            self.clicked = self.added[next(clicks)]

        def clickedButton(self):
            return self.clicked

    class Clipboard:
        def setText(self, text):
            copied.append(text)

    monkeypatch.setattr(main_module, "QMessageBox", FakeBox)
    monkeypatch.setattr(main_module.QApplication, "clipboard", staticmethod(lambda: Clipboard()))
    monkeypatch.setattr(main_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url)))
    monkeypatch.setattr(main_module.diagnostics, "REPORT_RELAY_URL", "https://relay.example/")
    monkeypatch.setattr(main_module.diagnostics, "send_report", lambda version, report: sent.append(report) or True)
    main_module._startup_failed_box("en", TypeError("boom"))
    assert len(copied) == 1 and "TypeError: boom" in copied[0]
    assert len(opened) == 1 and "issues/new" in opened[0].toString()
    assert sent == copied
    # Where a sent report goes is said before the button is pressed.
    assert len(notes) == 1 and "90" in notes[0]


def test_startup_failed_box_buttons_are_wide_enough_for_their_labels(qapp, monkeypatch):
    import main as main_module
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox

    widths = []

    def exec_(box):
        box.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        box.show()
        widths.extend((b.text(), b.width(), b.sizeHint().width()) for b in box.buttons())
        box.hide()

    monkeypatch.setattr(QMessageBox, "exec", exec_)
    main_module._startup_failed_box("sk", RuntimeError("x"))
    assert widths and [w for w in widths if w[1] < w[2]] == []

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import types
import warnings
from pathlib import Path

# Before any Qt import: test windows and dialogs that show() must not pop up
# on the developer's desktop and steal focus.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from portablefix import disk_health, preflight, signing, undo
from portablefix.version import APP_VERSION
from signing_keys import TEST_PUBLIC_KEY, sign_for_tests

try:
    from PySide6.QtCore import QEventLoop, QThread, QTimer
    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox

    from portablefix.gui import confirm_dialog, mw_reports
    from portablefix.gui.batch_review import BatchReviewDialog
    from portablefix.gui.items_dialog import ItemsDialog
except ImportError:  # pragma: no cover - non-GUI environments
    QThread = QMessageBox = QInputDialog = QFileDialog = BatchReviewDialog = ItemsDialog = None
    confirm_dialog = mw_reports = None
    QEventLoop = QTimer = QMenu = None

# A nested event loop no test should need for longer than this; past it the
# loop is quit and the test failed instead of hanging the run.
_EVENT_LOOP_LIMIT_MS = 30_000

# Threads that outlived even the teardown wait: kept referenced for the rest
# of the session, because dropping them would abort the whole process.
_LEAKED_THREADS = []


def pytest_sessionstart(session):
    # ~20 test files skip themselves without PowerShell; on CI that would be
    # a silently green run of a fraction of the suite.
    if os.environ.get("CI") and not (shutil.which("powershell") or shutil.which("pwsh")):
        pytest.exit("PowerShell missing on CI", returncode=1)


def pytest_report_header(config):
    # Informational: a local environment that drifted from the pins
    # (another Qt, no pytest-timeout) explains "passes here, fails on CI".
    from scripts.check_env import find_drift

    drift = find_drift()
    if drift:
        return ["WARNING: installed packages differ from requirements*.txt (scripts/check_env.py):"] + [f"  {d}" for d in drift]
    return None


class UnexpectedDialogError(AssertionError):
    pass


def _refuse(kind: str):
    def _raise(*args, **kwargs):
        text = " | ".join(str(a) for a in args[1:4] if isinstance(a, str))
        raise UnexpectedDialogError(f"unexpected modal {kind} in a test: {text!r}")

    return _raise


@pytest.fixture
def patch_popen(monkeypatch):
    """patch_popen(module, fake): `module.subprocess.Popen` becomes `fake` for that module only.

    `monkeypatch.setattr(module.subprocess, "Popen", ...)` would replace Popen process-wide (module.subprocess
    IS the subprocess module), so a background thread calling subprocess.run would get the fake too. This
    swaps the module's `subprocess` name for a namespace copy instead."""
    def apply(module, fake):
        shim = types.SimpleNamespace(**{k: v for k, v in vars(subprocess).items() if not k.startswith("__")})
        shim.Popen = fake
        monkeypatch.setattr(module, "subprocess", shim)
    return apply


_ONE_SAFE_ACTION = (
    "module_id: m01_diagnostics\n"
    "actions:\n"
    "  - {id: one, label_sk: Jedna, label_en: One, risk: SAFE, command: \"Write-Output 1\"}\n"
)


@pytest.fixture
def make_window(qtbot, tmp_path):
    """make_window(...) -> a MainWindow over a one-module catalog written under tmp_path.

    settings: a ready Settings, else Settings(language=language[, dry_run=dry_run]).
    module_id/actions_yaml: the catalog (default: one SAFE action in m01_diagnostics).
    files: {path relative to tmp_path: text} written before the window is built.
    A test module with its own defaults overrides this fixture with a functools.partial of it."""
    from portablefix.gui.main_window import MainWindow
    from portablefix.settings import Settings

    def build(settings=None, *, language="en", dry_run=None, run_id="run_test", target=None,
              module_id="m01_diagnostics", actions_yaml=_ONE_SAFE_ACTION, files=None):
        module_dir = tmp_path / "Modules" / module_id
        module_dir.mkdir(parents=True, exist_ok=True)
        (module_dir / "actions.yaml").write_text(actions_yaml, encoding="utf-8")
        for name, text in (files or {}).items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text, encoding="utf-8")
        if settings is None:
            settings = Settings(language=language, **({} if dry_run is None else {"dry_run": dry_run}))
        window = MainWindow(
            assets_dir=tmp_path, state_dir=tmp_path, settings=settings, is_admin=True, run_id=run_id,
            **({} if target is None else {"target": target}),
        )
        qtbot.addWidget(window)
        return window

    return build


def _give_app_folder_an_engine(base_dir, exe: bytes) -> None:
    """App\\pfx.exe and a manifest that vouches for it. pfx itself trusts only the
    release key, so its catalog must be one it takes by the folder: under Program Files."""
    (base_dir / "App").mkdir(exist_ok=True)
    (base_dir / "Data").mkdir(exist_ok=True)
    if not (base_dir / "App" / "pfx.exe").exists():
        (base_dir / "App" / "pfx.exe").write_bytes(exe)
    line = f"#portablefix-version:{APP_VERSION}\n{hashlib.sha256(exe).hexdigest()}  App/pfx.exe\n"
    (base_dir / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(line.encode()))


@pytest.fixture(autouse=True)
def _through_the_rust_engine(request, monkeypatch, _trust_the_test_signing_key):
    """With PFX_TEST_ENGINE=<pfx.exe> every window has `rust_engine` on, and an
    action that then runs in Python fails its test. For an elevated CI runner
    with --basetemp under Program Files (tests.yml, gui-engine)."""
    exe = os.environ.get("PFX_TEST_ENGINE")
    if not exe or QThread is None or request.node.path.name == "test_rust_engine.py":
        yield
        return
    from portablefix import paths, rust_engine
    from portablefix.gui.main_window import MainWindow

    data = Path(exe).read_bytes()
    problems = []
    start, window_init = rust_engine._engine_for, MainWindow.__init__

    def engine_for(job):
        if not paths.is_protected_install(job.base_dir):
            problems.append(f"{job.base_dir} is not under Program Files")
            raise rust_engine.EngineUnavailable(problems[-1])
        _give_app_folder_an_engine(job.base_dir, data)
        # Read by the engine when it starts; the window's own file is put back.
        settings = job.base_dir / "Data" / "settings.json"
        saved = settings.read_bytes() if settings.exists() else None
        settings.write_text('{"allow_modified_modules": true}', encoding="utf-8")
        try:
            engine = start(job)
        except rust_engine.EngineUnavailable as exc:
            problems.append(str(exc))
            raise
        finally:
            if saved is None:
                settings.unlink()
            else:
                settings.write_bytes(saved)
        with open(os.environ["PFX_TEST_ENGINE_LOG"], "a", encoding="utf-8") as log:
            log.write(f"{request.node.nodeid}: {job.action.id}\n")
        return engine

    def init(self, *args, **kwargs):
        # A session has one window, and its engine reads the catalog once.
        rust_engine.stop()
        window_init(self, *args, **kwargs)
        self.settings.rust_engine = True

    monkeypatch.setattr(rust_engine, "_engine_for", engine_for)
    # App\pfx.exe is put there only when it is about to start.
    monkeypatch.setattr(rust_engine, "chosen", lambda settings, base_dir: settings.rust_engine)
    monkeypatch.setattr(MainWindow, "__init__", init)
    yield
    rust_engine.stop()
    rust_engine._failed = None
    if problems:
        pytest.fail(f"the Python engine ran instead of pfx.exe: {problems}")


@pytest.fixture
def action_runner(tmp_path):
    """action_runner(command, dry_run=False, **limits) -> the ActionRunner a window would start for it,
    in the engine this test session is about (see _through_the_rust_engine)."""
    from portablefix import rust_engine
    from portablefix.executor import ActionRunner, build_execution_plan
    from portablefix.models import ActionDef, RiskLevel
    from portablefix.rust_engine import EngineJob
    from portablefix.target_user import detect

    def make(command, dry_run=False, **limits):
        plan, job = build_execution_plan(command, dry_run=dry_run), None
        if os.environ.get("PFX_TEST_ENGINE"):
            entry = {"id": "t", "label_sk": "T", "label_en": "T", "risk": "SAFE", "command": command, **limits}
            rust_engine.stop()  # the last one holds the catalog of the last call
            folder = tmp_path / "Modules" / "m01_t"
            folder.mkdir(parents=True, exist_ok=True)
            # JSON is YAML.
            (folder / "actions.yaml").write_text(json.dumps({"module_id": "m01_t", "actions": [entry]}), encoding="utf-8")
            action = ActionDef(id="t", label_sk="T", label_en="T", risk=RiskLevel.SAFE, command=command, **limits)
            job = EngineJob(
                action=action, dry_run=dry_run, base_dir=tmp_path, state_dir=tmp_path, run_id="window", language="en",
                target_user=detect(), allow_modified_modules=True,
            )
        return ActionRunner(plan, engine_job=job, **limits)

    return make


@pytest.fixture(autouse=True)
def _trust_the_test_signing_key(monkeypatch):
    """The release key's private half is a CI secret; tests sign with
    tests/signing_keys.TEST_SEED and the app trusts that key instead."""
    monkeypatch.setattr(signing, "PUBLIC_KEYS", (TEST_PUBLIC_KEY,))


@pytest.fixture(autouse=True)
def _no_undo_hashes_in_the_registry(monkeypatch):
    """undo.ps1 hashes go to HKLM on an elevated run (CI); tests keep them here."""
    recorded = {}
    monkeypatch.setattr(undo, "_record_sha256", recorded.__setitem__)
    monkeypatch.setattr(undo, "_recorded_sha256", recorded.get)
    monkeypatch.setattr(undo, "forget_sha256", lambda run_id: recorded.pop(run_id, None))


@pytest.fixture(autouse=True)
def _leave_the_real_old_state_alone(monkeypatch):
    """A test's fallback folder must not take over the developer's own
    %TEMP%\\PortableFix. tests/test_paths.py calls the real function."""
    monkeypatch.setattr("portablefix.paths._with_old_state", lambda new, move: new)


def _ask_through_message_box(parent, title, text, confirm_text, *, risk="", live=False, danger=False, **_options):
    """confirm_dialog.ask for tests of the code around it: they answer the
    static QMessageBox.warning (a red confirm: DESTRUCTIVE, live, danger) /
    question they patch. tests/test_gui_confirm_dialog.py drives the real dialog."""
    box = QMessageBox.warning if risk == "DESTRUCTIVE" or (live and not risk) or danger else QMessageBox.question
    return box(parent, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def _notify_through_message_box(parent, title, text, *, language, warning=False):
    """confirm_dialog.notify the same way: the static box tests patch."""
    (QMessageBox.warning if warning else QMessageBox.information)(parent, title, text)


def _choose_through_message_box(parent, title, text, confirm_text, secondary_text, **_options):
    """confirm_dialog.choose the same way: Retry is the third answer
    ("Check again"), Ignore the confirm, anything else Cancel."""
    answer = QMessageBox.warning(
        parent, title, text, QMessageBox.Retry | QMessageBox.Ignore | QMessageBox.Cancel, QMessageBox.Cancel,
    )
    return {QMessageBox.Retry: confirm_dialog.SECONDARY, QMessageBox.Ignore: confirm_dialog.CONFIRM}.get(
        answer, confirm_dialog.CANCEL)


@pytest.fixture(autouse=True)
def _no_blocking_modal_dialogs(monkeypatch):
    """Fail fast instead of hanging forever on an unexpected modal dialog.

    Headless (CI, offscreen) nobody can click a static QMessageBox, so a
    test that ended with a batch still running blocked in closeEvent's
    "a batch is running, close anyway?" question during qtbot teardown -
    the process never exited and the per-test CI loop hung until GitHub's
    6h job limit. Tests that expect a dialog still monkeypatch it
    themselves; that later patch overrides this default.
    """
    if QMessageBox is None:
        return
    for name in ("question", "warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, name, _refuse(f"QMessageBox.{name}"))
    # Instance dialogs (MainWindow._show_error) block on exec() just the same.
    monkeypatch.setattr(QMessageBox, "exec", _refuse("QMessageBox.exec"))
    for name in ("getText", "getItem", "getInt", "getDouble"):
        monkeypatch.setattr(QInputDialog, name, _refuse(f"QInputDialog.{name}"))
    for name in ("getSaveFileName", "getOpenFileName", "getExistingDirectory"):
        monkeypatch.setattr(QFileDialog, name, _refuse(f"QFileDialog.{name}"))
    # The pre-run review screen (G12) is modal too; tests that expect it
    # answer it through BatchReviewDialog.exec themselves.
    monkeypatch.setattr(BatchReviewDialog, "exec", _refuse("BatchReviewDialog.exec"))
    # So is the per-item checklist (G05).
    monkeypatch.setattr(ItemsDialog, "exec", _refuse("ItemsDialog.exec"))
    monkeypatch.setattr(confirm_dialog, "ask", _ask_through_message_box)
    monkeypatch.setattr(confirm_dialog, "choose", _choose_through_message_box)
    monkeypatch.setattr(confirm_dialog, "notify", _notify_through_message_box)
    monkeypatch.setattr(confirm_dialog.NoticeDialog, "exec", _refuse("NoticeDialog.exec"))
    monkeypatch.setattr(confirm_dialog.ConfirmDialog, "exec", _refuse("ConfirmDialog.exec"))
    # The client package dialog; tests that expect it answer PackageDialog.exec.
    monkeypatch.setattr(mw_reports.PackageDialog, "exec", _refuse("PackageDialog.exec"))
    # And a context menu: QMenu.exec blocks until someone picks an entry.
    monkeypatch.setattr(QMenu, "exec", _refuse("QMenu.exec"))


@pytest.fixture(autouse=True)
def _bounded_event_loops(monkeypatch):
    """QEventLoop.exec (MainWindow._run_in_background, pytest-qt's
    waitSignal) returns only when something quits it; a lost quit hung the
    run with no output. Each loop gets a safety quit, and a test whose loop
    needed it fails."""
    if QEventLoop is None:
        yield
        return
    expired = []
    original_exec = QEventLoop.exec

    def exec_(self, *args, **kwargs):
        started = time.monotonic()

        def give_up():
            waited = time.monotonic() - started
            if waited < _EVENT_LOOP_LIMIT_MS / 1000 - 0.5:
                # On the windows-2025 runner this timer was seen firing within
                # seconds of start() (a 30 s guard for a loop that took
                # <15 s, so the loop never really stalled). Quitting then
                # failed a healthy test; re-arm for the time left instead, and
                # leave a warning so a recurrence shows in the CI log.
                warnings.warn(
                    f"event-loop guard timer fired after {waited:.3f} s of "
                    f"{_EVENT_LOOP_LIMIT_MS // 1000} s, re-armed", stacklevel=1,
                )
                timer.start(int((_EVENT_LOOP_LIMIT_MS / 1000 - waited) * 1000) + 1)
                return
            # Runs inside the stuck loop, so the stack shows who waits in it.
            expired.append("".join(traceback.format_stack(limit=12)))
            self.quit()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(give_up)
        timer.start(_EVENT_LOOP_LIMIT_MS)
        try:
            return original_exec(self, *args, **kwargs)
        finally:
            timer.stop()

    monkeypatch.setattr(QEventLoop, "exec", exec_)
    yield
    if expired:
        pytest.fail(
            f"a QEventLoop.exec ran {_EVENT_LOOP_LIMIT_MS // 1000} s and was quit; waiting at:\n{expired[0]}"
        )


@pytest.fixture(autouse=True)
def _healthy_preflight_probes(request, monkeypatch):
    """A healthy machine for the pre-flight check unless a test asks otherwise.

    On Windows the real probes read the host's reboot flags, free space on
    %SystemDrive% and battery - a pending Windows Update restart on a CI
    runner or a developer's PC would put a blocker on the review screen and
    stall every real-batch GUI test. Tests that want a specific pre-flight
    state inject their own Probes; tests of the real probes opt out with
    @pytest.mark.real_preflight_probes.
    """
    if request.node.get_closest_marker("real_preflight_probes"):
        return
    monkeypatch.setattr(preflight, "_windows_power", lambda: preflight.PowerStatus(on_battery=False, percent=None))
    monkeypatch.setattr(preflight, "_windows_pending_reboot", lambda: [])
    monkeypatch.setattr(preflight, "_windows_system_free_bytes", lambda: 100 * 1024**3)
    # The disk health probe launches PowerShell (G13) - a healthy system
    # disk here, so no GUI test pays for it or trips over the host's disks.
    monkeypatch.setattr(
        preflight, "_windows_disk_health",
        lambda: [disk_health.DiskVerdict(disk="0", status=disk_health.OK, system=True)],
    )


@pytest.fixture(autouse=True)
def _no_real_sysinfo_probes(request, monkeypatch):
    """Instant, fixed sysinfo values for every Qt test.

    Each MainWindow starts sysinfo runners (PowerShell, ping.exe, the
    hardware monitor) parented to the window, and closeEvent waits only 5 s
    for them. On a loaded CI runner a cold PowerShell outlived that, qtbot
    then deleted the window with the QThread still running, and Qt's qFatal
    aborted the whole pytest process with no traceback. tests/test_sysinfo.py
    has no qtbot and still exercises the real functions.
    """
    if "qtbot" not in request.fixturenames:
        return
    from portablefix import sysinfo
    from portablefix.gui.main_window import MainWindow

    # The offscreen screen is 800 px wide, where "This PC" starts closed and
    # polls nothing: tests get the panel the way the settings say.
    monkeypatch.setattr(MainWindow, "NARROW_SCREEN_WIDTH", 0)
    monkeypatch.setattr(sysinfo, "get_static_info", lambda: sysinfo.StaticInfo(
        os_name="Windows 11 Pro", cpu_name="Test CPU", cpu_cores=4,
        local_ip="192.0.2.10", ram_speed_mhz=3200, disk_health_summary="OK",
    ))
    monkeypatch.setattr(sysinfo, "ping_once", lambda *a, **k: 12.0)
    monkeypatch.setattr(sysinfo, "check_vpn_status", lambda: "")
    monkeypatch.setattr(sysinfo, "read_hardware_sensors", lambda assets_dir: {
        key: None for key in (
            "cpu_clock_mhz", "gpu_name", "gpu_load_percent", "gpu_temp_c",
            "gpu_clock_mhz", "gpu_vram_used_gb", "gpu_vram_total_gb",
        )
    })


@pytest.fixture(autouse=True)
def _no_real_winget_scan(request, monkeypatch):
    """An instant, empty winget scan for every Qt test (GUI review G4).

    Each MainWindow starts a winget scan and closeEvent waits up to 65 s for
    it: slow teardown, network-dependent, real winget processes on the
    developer's PC, and an orphaned QThread when it outlives the wait. Tests
    of the scan patch list_outdated_packages themselves, which overrides this.
    """
    if "qtbot" not in request.fixturenames:
        return
    from portablefix import winget_updates

    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: [])


def pytest_sessionfinish(session, exitstatus):
    """Wait for QThreads that outlived their test before the interpreter exits.

    A QThread still running when Python tears down is Qt's qFatal
    (0xC0000409) after the summary was printed (GUI review G3); naming the
    class here points at the owner if the wait is not enough.
    """
    window_module = sys.modules.get("portablefix.gui.main_window")
    threads = _LEAKED_THREADS + list(getattr(window_module, "_ORPHANED_RUNNERS", []))
    for thread in threads:
        try:
            if not thread.wait(30_000):
                print(f"\nconftest: {type(thread).__name__} still running at session end", file=sys.stderr, flush=True)
        except RuntimeError:
            pass  # already deleted, so no longer running


@pytest.fixture(autouse=True)
def _join_parentless_threads(monkeypatch):
    """Let every parentless QThread a test started finish before it is freed.

    A test that waits for a runner's signal returns while run() is still
    unwinding. If the test held the only reference, the last one left is
    run()'s own `self`, so the QThread got destroyed on its own still-running
    thread - Qt's qFatal "QThread: Destroyed while thread is still running"
    killed the whole pytest process mid-suite with no summary (seen on CI,
    reproduced ~3 in 90 local runs). Runners created with a parent (as the
    app does) are owned by it, not by Python, so only parentless ones are
    tracked.
    """
    if QThread is None:
        yield
        return
    started = []
    original_start = QThread.start

    def start(self, *args, **kwargs):
        if self.parent() is None:
            started.append(self)
        return original_start(self, *args, **kwargs)

    monkeypatch.setattr(QThread, "start", start)
    yield
    hung = []
    for thread in started:
        try:
            if not thread.wait(10_000):
                hung.append(thread)
        except RuntimeError:
            # Already deleted by its finished->deleteLater, which Qt only
            # completes once the thread is done.
            pass
    started.clear()
    if hung:
        _LEAKED_THREADS.extend(hung)
        pytest.fail(f"{len(hung)} QThread(s) still running 10s after the test ended")

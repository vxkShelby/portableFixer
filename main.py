# ruff: noqa: E402 - the imports come after the environment is cleaned.
if __name__ == "__main__":
    # Before any other import: OpenSSL reads its config, and Qt and pythonnet
    # their variables, as soon as something loads them.
    from portablefix.elevation import harden_environment as _harden_first

    _harden_first()

import ctypes
import os
import socket
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QThread, QTranslator, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from portablefix import batch_resume, diagnostics, i18n, install_registry, update_swap, updater
from portablefix.audit_log import append_entry, make_entry
from portablefix.diagnostics import (
    build_bug_report_url,
    error_report,
    install_excepthook,
    install_native_logging,
    set_gui_notifier,
    write_crash_log,
)
from portablefix.elevation import harden_environment, is_admin
from portablefix.gui import first_run, style
from portablefix.gui.main_window import _ORPHANED_RUNNERS, CLOSING_MUTEX_NAME, MainWindow
from portablefix.gui.mw_common import plain_tooltip
from portablefix.integrity import IntegrityCheckRunner, check_integrity, format_mismatches
from portablefix.paths import (
    app_icon_path,
    get_base_dir,
    resolve_temp_root,
    resolve_windir_temp_root,
    resolve_writable_base_dir,
)
from portablefix.settings import load_settings, save_settings
from portablefix.version import APP_VERSION

# How long the exit path waits for worker threads before it gives up on them.
_EXIT_THREAD_WAIT_SEC = 30.0


class _QtTextTranslator(QTranslator):
    """Qt's own texts - the standard Yes/No/Retry/Cancel buttons, "Show
    Details..." - in the UI language (G8). Follows settings.language on every
    lookup, so the language toggle needs no hook. Qt 6 asks for the button
    texts in the "QPlatformTheme" context, which qtbase_sk.qm (Qt 5 era) lacks;
    its "QDialogButtonBox" context holds the same strings."""

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._sk = QTranslator(self)
        if not self._sk.load("qtbase_sk", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            # Frozen build: PyInstaller puts the .qm files next to the Qt DLLs.
            import PySide6

            self._sk.load("qtbase_sk", str(Path(PySide6.__file__).parent / "translations"))

    def translate(self, context, source_text, disambiguation=None, n=-1):
        if self._settings.language == "sk":
            text = self._sk.translate(context, source_text, disambiguation, n)
            if not text and context == "QPlatformTheme":
                text = self._sk.translate("QDialogButtonBox", source_text, disambiguation, n)
            if text:
                return text
        return source_text


def _write_startup_diagnostics(raw_base_dir, base_dir, used_fallback: bool, run_id: str, dry_run: bool) -> None:
    """Forensic breadcrumb: if the app's own folder ever gets wiped out from
    under it again, this is what it believed its paths were at the moment it
    started - answered by manual timestamp forensics last time, which
    shouldn't be necessary next time."""
    diag_entry = make_entry(
        "_system",
        "startup_diagnostics",
        "",
        0,
        f"base_dir={raw_base_dir} state_dir={base_dir} used_fallback={used_fallback} "
        f"temp_root={resolve_temp_root()} windir_temp_root={resolve_windir_temp_root()}",
        dry_run,
        run_id,
    )
    try:
        append_entry(base_dir, run_id, diag_entry)
    except OSError:
        pass


FONT_FILES = ("Sora-SemiBold.ttf",)  # wordmark, page titles, dialog headings


def _trusted_font_paths(base_dir: Path) -> list[Path]:
    """The bundled Sora font to load. Research G32: a font is parsed inside
    this (often elevated) process like the Vendor DLLs, so the shipped app
    loads them only while Vendor/ matches the signed manifest - otherwise
    none, and the Segoe UI fallback is used. Run from source: all present."""
    if getattr(sys, "frozen", False) and check_integrity(base_dir, dirs=("Vendor",), required=True):
        return []
    return [p for p in (base_dir / "Vendor" / "Fonts" / name for name in FONT_FILES) if p.exists()]


def _update_status_message(install_dir, language: str) -> str | None:
    """What to tell the user about an update that ran while no app was open
    to report on it (the detached swap script), or None. Runs before
    MainWindow loads Modules/: a swap interrupted by a pulled USB stick is
    finished when the new exe is in place, otherwise it can have left
    Modules/ stranded as Modules.old."""
    finished = updater.swap_in_progress(install_dir) and updater.finish_interrupted_swap(install_dir)
    # None: the repair failed. The status stays, so the next start tries again.
    status = updater.UPDATE_STATUS_IN_PROGRESS if finished is None else updater.consume_update_status(install_dir)
    if finished:
        return None
    restored = updater.recover_interrupted_swap(install_dir)
    key = updater.update_status_message_key(status, restored)
    if key is None:
        return None
    return i18n.translate(key, language).format(log_dir=updater.latest_log_dir() or "%TEMP%\\PortableFixUpdate")


def _styled_box(kind: str, title: str, text: str, buttons=QMessageBox.StandardButton.Ok):
    """A box with no parent window, styled itself: there is no app-wide
    stylesheet (review G10). kind: "question", "warning" or "critical". Returns the
    StandardButton value clicked (Esc = No / Ok)."""
    icon = {"question": QMessageBox.Icon.Question, "critical": QMessageBox.Icon.Critical}.get(kind, QMessageBox.Icon.Warning)
    box = QMessageBox(icon, title, plain_tooltip(text), buttons)
    try:
        box.setStyleSheet(style.stylesheet())
    except Exception:
        pass  # "Startup failed" may come from the styling itself: a plain box still shows
    return box.exec()


def _startup_failed_box(language: str, exc: BaseException) -> None:
    """"Startup failed" with what it takes to report it: the app never got far
    enough for the report buttons in Settings."""
    report = error_report(APP_VERSION, exc)
    box = QMessageBox(
        QMessageBox.Icon.Critical, "PortableFix",
        plain_tooltip(f"{i18n.translate('startup_failed', language)}:\n{exc}"),
    )
    try:
        box.setStyleSheet(style.stylesheet())
    except Exception:
        pass  # the failure may come from the styling itself
    box.setDetailedText(report)  # what would be sent, to read before sending
    copy = box.addButton(i18n.translate("startup_copy_error", language), QMessageBox.ButtonRole.ActionRole)
    github = box.addButton(i18n.translate("startup_report_github", language), QMessageBox.ButtonRole.ActionRole)
    send = None
    if diagnostics.REPORT_RELAY_URL:
        send = box.addButton(i18n.translate("startup_send_report", language), QMessageBox.ButtonRole.ActionRole)
        box.setInformativeText(i18n.translate("startup_send_note", language))
    box.addButton(QMessageBox.StandardButton.Close)
    while True:  # an action button closes the box; it comes back until Close
        # The stylesheet's min-width outranks a button's own size, and a message
        # box sizes itself to the minimum: without this the labels are cut off.
        for button in box.buttons():
            button.ensurePolished()
            button.setMinimumWidth(button.sizeHint().width())
        box.exec()
        if box.clickedButton() is copy:
            QApplication.clipboard().setText(report)
            copy.setText(i18n.translate("startup_copied", language))
        elif send is not None and box.clickedButton() is send:
            sent = diagnostics.send_report(APP_VERSION, report)
            send.setText(i18n.translate("startup_report_sent" if sent else "startup_report_not_sent", language))
            send.setEnabled(not sent)
        elif box.clickedButton() is github:
            QDesktopServices.openUrl(QUrl(build_bug_report_url(APP_VERSION, report)))
        else:
            return


def _offer_resume(base_dir: Path, language: str) -> "batch_resume.PendingBatch | None":
    """A batch that stopped for a restart (research G03): offered, never
    run by itself - "Yes" only opens the review screen for what was left,
    "No" discards it. Stale files and files from another PC are dropped by
    load_pending without asking."""
    pending = batch_resume.load_pending(base_dir)
    if pending is None:
        return None
    created = pending.created_at()
    text = i18n.translate("resume_offer", language).format(
        created=created.astimezone().strftime("%d.%m.%Y %H:%M") if created else "?",
        count=len(pending.action_ids),
        actions=", ".join(pending.action_ids),
    )
    answer = _styled_box(
        "question", i18n.translate("app_title", language), text, QMessageBox.Yes | QMessageBox.No,
    )
    if answer == QMessageBox.Yes:
        return pending
    batch_resume.discard_pending(base_dir)
    # On the first half's record: the batch was deliberately not continued.
    entry = make_entry(
        "_system", "resume_declined", "", None,
        f"Technician declined to continue the batch after the restart: {', '.join(pending.action_ids)}.",
        pending.dry_run, pending.run_id, decision="declined",
    )
    try:
        append_entry(base_dir, pending.run_id, entry)
    except OSError:
        pass
    return None


# Also installer/PortableFix.iss AppMutex= (Setup asks to close a running app).
# Held by the process running the app and gone with it, so the in-app update
# swap (which waits for that exit) is unaffected.
_SINGLE_INSTANCE_MUTEX_NAME = "Global\\PortableFix_SingleInstance_Mutex"
_ERROR_ALREADY_EXISTS = 183
# Kept for the process lifetime: closing the last handle would free the name.
_single_instance_handle = 0
# Per --wait-pid: the exiting app normally goes within seconds, but a close
# waits for its own background work first.
_WAIT_PID_TIMEOUT_SEC = 60.0
# A relaunch (after an update, or 'Restart as administrator') can start
# while the old instance still holds the mutex on its way out.
_RELAUNCH_RETRY_SEC = 30.0
_RETRY_INTERVAL_SEC = 0.25
_DEV_UPDATE_ENV = "PORTABLEFIX_DEV_UPDATE"


@dataclass
class StartupArgs:
    argv: list[str]
    post_update: bool = False
    wait_pids: list[int] = field(default_factory=list)
    update_zip: str | None = None
    update_sha256: str = ""

    @property
    def is_relaunch(self) -> bool:
        return self.post_update or bool(self.wait_pids)


def _parse_startup_args(argv: list[str]) -> StartupArgs:
    """Takes the app's own relaunch switches out of argv before Qt sees it:
    --post-update (started by the swap script), --wait-pid N (repeatable;
    'Restart as administrator') and the developer-only --update-from-zip
    ZIP --sha256 HEX. A malformed value is dropped, never fatal."""
    args = StartupArgs(argv=argv[:1])
    i = 1
    while i < len(argv):
        arg = argv[i]
        value = argv[i + 1] if i + 1 < len(argv) else None
        if arg == "--post-update":
            args.post_update = True
        elif arg in ("--wait-pid", "--update-from-zip", "--sha256"):
            i += 1
            if value is None:
                break
            if arg == "--wait-pid":
                try:
                    args.wait_pids.append(int(value))
                except ValueError:
                    pass
            elif arg == "--update-from-zip":
                args.update_zip = value
            else:
                args.update_sha256 = value
        else:
            args.argv.append(arg)
        i += 1
    return args


def _retry(attempt, retry_sec: float, *, clock=time.monotonic, sleep=time.sleep) -> bool:
    deadline = clock() + retry_sec
    while True:
        if attempt():
            return True
        if clock() >= deadline:
            return False
        sleep(_RETRY_INTERVAL_SEC)


def _try_single_instance_lock() -> bool:
    global _single_instance_handle
    handle, error = update_swap.create_mutex(_SINGLE_INSTANCE_MUTEX_NAME)
    if handle and error != _ERROR_ALREADY_EXISTS:
        _single_instance_handle = handle
        return True
    # A NULL handle means the name exists but is not ours to open - e.g. an
    # elevated instance's mutex (ERROR_ACCESS_DENIED): another instance runs.
    # Ours must be closed, or a retry would keep finding our own handle.
    update_swap.close_handle(handle)
    return False


def _acquire_single_instance_lock(retry_sec: float = 0.0) -> bool:
    """Named Win32 mutex, held for the process lifetime. Returns False when
    another instance already holds it, so a second launch can bail out before
    it locks the .exe file a running instance needs to be replaceable/updatable."""
    return _retry(_try_single_instance_lock, retry_sec)


def _release_single_instance_lock() -> None:
    global _single_instance_handle
    update_swap.close_handle(_single_instance_handle)
    _single_instance_handle = 0


def _other_instance_closing() -> bool:
    """True while another instance's window is closed but the process still
    waits for its background work (G2-9; CLOSING_MUTEX_NAME)."""
    return update_swap.mutex_present(CLOSING_MUTEX_NAME)


def _message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "PortableFix", 0x40)


def _leave_app_folder(args: StartupArgs) -> None:
    """Moves a frozen build's working directory to the install root. Started
    from App\\ (Explorer, or the shortcuts of <= 1.11.4 Setup installs), every
    process this app starts without its own cwd - repair PowerShells, what
    they Start-Process (m02 restarts explorer.exe), ShellExecute targets, the
    elevated copy - would inherit App\\ too. One of them outliving the app
    holds App\\ open, and the next update's App -> App.old rename fails."""
    if not getattr(sys, "frozen", False):
        return
    # A relative --update-from-zip path was meant relative to where the
    # developer typed it.
    if args.update_zip:
        args.update_zip = os.path.abspath(args.update_zip)
    try:
        os.chdir(get_base_dir())
    except OSError:
        pass


def _start_dev_update(window, args: StartupArgs, install_dir: Path) -> None:
    # Developer-only, so a stray argument in a shortcut can never make an
    # end user's copy install an arbitrary local zip.
    if not args.update_zip or os.environ.get(_DEV_UPDATE_ENV) != "1":
        return
    # build.ps1 puts the exe into the repo's own App\: an update run from
    # there would replace the working tree's Modules\ and Vendor\ and then
    # delete the old ones, uncommitted edits included.
    if (install_dir / ".git").exists():
        _message_box(f"--update-from-zip refused: {install_dir} is a git working tree. Copy the built folder elsewhere first.")
        return
    window.start_local_update(Path(args.update_zip), args.update_sha256)


def _attach_parent_console() -> None:
    # The frozen exe is a windowed app: started from cmd/PowerShell it has
    # no stdout, so the headless run borrows the parent's console, if any.
    # A caller that redirected the output already gave it a stdout.
    if sys.stdout is not None or not getattr(sys, "frozen", False):
        return
    if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
        try:
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")  # noqa: SIM115
        except OSError:
            pass


def _main_cli() -> int:
    """The headless run (research G21, portablefix/cli.py) - same mutexes as
    the window, so nothing that changes anything runs beside a window or an
    update. cli.run prints the refusal, as JSON with --json. Unless `rust_engine`
    is off in settings.json pfx.exe does the work (cli.forward), after the same checks."""
    from portablefix import cli

    _attach_parent_console()
    # Same crash.log as the window, for whatever escapes cli.run's own guard.
    previous_hook = sys.excepthook
    install_excepthook(resolve_writable_base_dir(get_base_dir())[0])
    if "--visits" in sys.argv:
        # Only reads Reports/ and writes a CSV/HTML beside it: no reason to
        # wait for a window or an update to finish.
        code = cli.forward(sys.argv)
        return cli.run(sys.argv) if code is None else code
    if update_swap.update_mutex_present():
        return cli.run(sys.argv, deps=cli.Deps(refusal="An update is being installed - try again in a minute."))
    # --list-actions and --symptom only read the catalog: they still answer.
    beside_a_window = cli.Deps(refusal="PortableFix is already running.", queries_allowed=True)
    if not _acquire_single_instance_lock():
        return cli.run(sys.argv, deps=beside_a_window)
    # With the lock held an old state folder may be moved; crash.log goes with it.
    sys.excepthook = previous_hook
    install_excepthook(resolve_writable_base_dir(get_base_dir(), take_over=True)[0])
    # As the window does: a swap cut short can leave Modules\ as Modules.old.
    if not (updater.swap_in_progress(get_base_dir()) and updater.finish_interrupted_swap(get_base_dir())):
        updater.recover_interrupted_swap(get_base_dir())
    code = cli.forward(sys.argv, before_start=_release_single_instance_lock)
    if code is not None:
        return code
    if not _single_instance_handle and not _acquire_single_instance_lock():
        return cli.run(sys.argv, deps=beside_a_window)
    return cli.run(sys.argv)


def main() -> int:
    from portablefix.cli import wants_cli

    harden_environment()
    # Not the working folder: the catalog's scripts take the drive PortableFix runs from here, as pfx.exe's do.
    os.environ["PORTABLEFIX_ROOT"] = str(get_base_dir())
    if wants_cli(sys.argv):
        return _main_cli()
    args = _parse_startup_args(sys.argv)
    sys.argv[:] = args.argv
    _leave_app_folder(args)
    for pid in args.wait_pids:
        update_swap.wait_for_process_exit(pid, _WAIT_PID_TIMEOUT_SEC)
    # A running swap is renaming App\, Modules\ and Vendor\ - an instance
    # started now would lock them or load half-replaced modules.
    retry_sec = _RELAUNCH_RETRY_SEC if args.is_relaunch else 0.0
    if not _retry(lambda: not update_swap.update_mutex_present(), retry_sec):
        if not args.is_relaunch:
            _message_box(
                i18n.translate("update_in_progress_running", "sk") + "\n" + i18n.translate("update_in_progress_running", "en")
            )
        return 0
    locked = _acquire_single_instance_lock(retry_sec)
    if not locked and _other_instance_closing():
        # The old window is already gone from the screen; it exits once its
        # runners are done - "already running" would show no window at all.
        locked = _acquire_single_instance_lock(_WAIT_PID_TIMEOUT_SEC)
    if not locked:
        # A relaunch that still finds an instance after the retry lost to a
        # manual start - that instance is what the user sees; no box.
        if not args.is_relaunch:
            _message_box(i18n.translate("already_running", "sk") + "\n" + i18n.translate("already_running", "en"))
        return 0
    crash_log_dir = None
    settings = None
    try:
        app = QApplication(sys.argv)
        # The native Windows style (windowsvista/windows11) paints its own
        # chrome and ignores/misrenders QSS border-radius, gradients and
        # hover states on most widgets - Fusion is the standard Qt style
        # that actually respects a custom stylesheet.
        app.setStyle("Fusion")

        raw_base_dir = get_base_dir()
        # Segoe UI (the system fallback) reads as generic - Sora gives
        # headings/the wordmark the same distinct look as the approved
        # mockup. Bundled rather than loaded from Google Fonts since this
        # is an offline portable app with no guaranteed internet access.
        for font_path in _trusted_font_paths(raw_base_dir):
            QFontDatabase.addApplicationFont(str(font_path))
        icon_path = app_icon_path(raw_base_dir)
        if icon_path.exists():
            app.setWindowIcon(QIcon(str(icon_path)))
        base_dir, used_fallback = resolve_writable_base_dir(raw_base_dir, take_over=True)
        crash_log_dir = base_dir
        install_excepthook(base_dir)
        install_native_logging(base_dir)
        settings = load_settings(base_dir)
        preview_reset = settings.start_on_host(socket.gethostname())
        qt_texts = _QtTextTranslator(settings)  # a local: must outlive app.exec()
        app.installTranslator(qt_texts)
        # style.stylesheet(), not style.STYLE: empty under Windows High
        # Contrast so the user's system colors win (see style.py). Applied
        # once the theme setting (auto/light/dark) is known.
        style.set_theme(settings.theme)
        # Windows' "Text size" slider: the stylesheet's pt sizes follow it.
        style.set_text_scale(style.system_text_scale())
        # No app.setStyleSheet (review G10): it doubled the window build
        # time. The window, its dialogs and the parentless boxes below
        # (_styled_box) each carry the sheet themselves.

        if used_fallback:
            _styled_box(
                "warning",
                i18n.translate("app_title", settings.language),
                # The fallback isn't always %TEMP% any more (see
                # resolve_writable_base_dir), so name the real folder.
                i18n.translate("fallback_banner_path", settings.language).format(path=base_dir),
            )
        update_message = _update_status_message(raw_base_dir, settings.language)
        try:
            updater.cleanup_update_leftovers(raw_base_dir)
        except Exception:
            # Housekeeping only - never a reason not to start.
            pass

        # Timestamp prefix makes Reports/Logs/Backups filenames sort
        # chronologically - a bare random id doesn't, which breaks the
        # "same technician, same machine, multiple visits" use case.
        run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        # A continued batch keeps its run_id: one audit log, one report and
        # one undo.ps1 for the whole job across the restart.
        resume = _offer_resume(base_dir, settings.language)
        if resume is not None:
            run_id = resume.run_id
        _write_startup_diagnostics(raw_base_dir, base_dir, used_fallback, run_id, settings.dry_run)
        # U4: before the window is built, so it starts in the chosen language
        # and view. Not over a batch being continued after a restart.
        wizard_shown = resume is None and first_run.run_once(settings)
        if wizard_shown:
            try:
                save_settings(base_dir, settings)
            except OSError:
                pass  # read-only stick: the wizard shows again next time, nothing lost

        window = MainWindow(
            assets_dir=raw_base_dir,
            state_dir=base_dir,
            settings=settings,
            is_admin=is_admin(),
            run_id=run_id,
        )
        if wizard_shown:
            # The wizard has just set first_run_seen, which hides the card.
            window.first_run_banner.setVisible(True)
        if preview_reset:
            message = i18n.translate("preview_reset_new_pc", settings.language)
            window._append_console(message)
            window.statusBar().showMessage(message, 15000)  # the console starts folded
        # A slot that raises would otherwise vanish in this --noconsole build.
        set_gui_notifier(window.internal_error.emit)
        target = window.target_user
        install_registry.sync_display_version(raw_base_dir, APP_VERSION, target.target_sid if target.differs else None)
        if window.prefer_maximized:
            window.showMaximized()
        else:
            window.show()

        def _on_integrity_checked(mismatches: list) -> None:
            window.integrity_mismatches = mismatches
            if mismatches:
                QMessageBox.warning(
                    window,
                    i18n.translate("app_title", settings.language),
                    plain_tooltip(
                        i18n.translate("integrity_warning", settings.language)
                        + "\n"
                        + format_mismatches(mismatches, i18n.translate("integrity_more", settings.language))
                    ),
                )

        # Hashing every shipped file can take a visible moment on slow USB
        # media - runs after the window is already on screen instead of
        # stalling launch on a blank screen.
        integrity_runner = IntegrityCheckRunner(raw_base_dir, parent=window)
        integrity_runner.check_finished.connect(_on_integrity_checked)
        integrity_runner.start()
        # After the integrity runner is started, so reading this modal
        # doesn't also hold up the background check.
        if update_message:
            QMessageBox.warning(window, i18n.translate("app_title", settings.language), plain_tooltip(update_message))
        _start_dev_update(window, args, raw_base_dir)
        if resume is not None:
            window.resume_batch(resume)

        exit_code = app.exec()
        integrity_runner.stop()
        # Last resort: a QThread still running when it is destroyed aborts
        # the process (qFatal, 0xC0000409) - the window's children and the
        # runners closeEvent orphaned (G3). Bounded: a hung DNS lookup or
        # winget scan must not keep an invisible process alive for good.
        deadline = time.monotonic() + _EXIT_THREAD_WAIT_SEC
        stuck = False
        for thread in [*window.findChildren(QThread), *_ORPHANED_RUNNERS]:
            try:
                if not thread.wait(max(0, int((deadline - time.monotonic()) * 1000))):
                    stuck = True
            except RuntimeError:
                pass
        try:
            save_settings(base_dir, settings)
        except OSError:
            # Losing a language/dry-run preference is harmless; a write
            # failure here (e.g. the USB drive was pulled right at exit)
            # must not be reported as "Startup failed" for a session that
            # actually completed successfully.
            pass
        if stuck:
            # Skip the interpreter's teardown, which would destroy the
            # running QThread and abort; the OS ends the stuck thread.
            os._exit(exit_code)
        return exit_code
    except Exception as exc:
        if crash_log_dir is not None:
            write_crash_log(crash_log_dir, exc)
        language = settings.language if settings is not None else "en"
        _startup_failed_box(language, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())

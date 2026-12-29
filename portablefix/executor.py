import codecs
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import pfjson
from .backup_acl import HARDEN_PS, references_backup_dir
from .items import ITEMS_VARIABLE
from .items import prelude as items_prelude
from .ops import STATE_VARIABLE, ps_str
from .ps_helpers import helpers_for

# Live in paths.py so the Qt-free updater core can use them; re-exported
# here for the modules and tests that have always imported them from here.
from .paths import PIPE_DRAIN_SEC, kill_process_tree, powershell_argv, powershell_executable, run_bounded  # noqa: F401
from .target_user import TargetUser

POWERSHELL_PREFIX = powershell_argv("-Command")

# No output for this long means the command is hung (not just slow) -
# real progress (DISM, chkdsk, scans) redraws a line every few seconds.
INACTIVITY_TIMEOUT_SEC = 300
# Absolute ceiling regardless of activity, for commands that spin forever
# without ever exiting (e.g. waiting on a service that never responds).
HARD_CAP_SEC = 7200
WATCHDOG_POLL_SEC = 5
# The cleanup_command of a killed action (ExecutionPlan.cleanup_argv).
CLEANUP_TIMEOUT_SEC = 120

READ_CHUNK_SIZE = 4096


@dataclass
class ExecutionPlan:
    mode: str
    display_command: str
    argv: list[str] | None
    # Run when the command was killed (timeout, cancel): a PowerShell
    # finally never runs after taskkill /F, so this is where an action
    # removes what a killed tool leaves (cipher /w's EFSTMPWP, research M2).
    cleanup_argv: list[str] | None = None


def build_execution_plan(
    command: str, dry_run: bool, temp_protect: Path | None = None, ops_state: Path | None = None,
    target_user: TargetUser | None = None, items_file: Path | None = None, item_ids: list[str] | None = None,
    variables: dict[str, str] | None = None, harden_backups: bool = True, cleanup_command: str | None = None,
) -> ExecutionPlan:
    if dry_run:
        display = command
        if items_file is not None:
            # The ids the command would get - what a DRY-RUN of a per-item
            # action (research G05) is actually about.
            display += f"  # {ITEMS_VARIABLE} = {', '.join(item_ids or []) or '-'}"
        return ExecutionPlan(mode="dry_run", display_command=display, argv=None)
    # First, so that what the prefix itself prints (a path in a refusal) is UTF-8 too.
    prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    if harden_backups and references_backup_dir(command):
        # Backups live in %ProgramData%\PortableFix and undo commands import
        # them elevated: lock the folder to SYSTEM/Administrators first and
        # fail closed (portablefix/backup_acl.py). Read-only callers (checks,
        # listings, previews) pass harden_backups=False. It starts with the same line.
        prefix = HARDEN_PS
    if items_file is not None:
        # The selected ids, read from their file - never pasted into the
        # command text (research G05, portablefix/items.py). Without
        # item_ids the file must be empty.
        prefix += items_prelude(items_file, item_ids or [])
    if target_user is not None:
        # $__pfUserHive / $__pfUserSid (research G25): the signed-in user's
        # hive, which is not HKCU when the technician elevated with their
        # own account. Empty when detection did not work - commands then
        # fall back to HKCU: on their own.
        prefix += target_user.prelude()
    if temp_protect is not None:
        # ps_str, not an f-string into quotes: the real path can contain $,
        # backticks or a typographic apostrophe (C:\Users\D’Arcy, K8).
        prefix += f"$__pfProtect = {ps_str(str(temp_protect))}; "
    if ops_state is not None:
        # Where an `ops:` command saves the state it captures (research G10);
        # without it the command refuses to change anything.
        prefix += f"{STATE_VARIABLE} = {ps_str(str(ops_state))}; "
    for name, value in (variables or {}).items():
        # Paths PortableFix owns (the m24 scanner folders, research G28).
        prefix += f"${name} = {ps_str(value)}; "
    # The shared helper functions the command (or its cleanup) calls (A1).
    prefix += helpers_for(command + "\n" + (cleanup_command or ""))
    cleanup_argv = None
    if cleanup_command:
        # The same prelude: a cleanup sees $__pfUserProfile, $__pfProtect,
        # the variables... exactly as its command did (C2-12).
        cleanup_argv = POWERSHELL_PREFIX + [prefix + cleanup_command]
    return ExecutionPlan(
        mode="run", display_command=command, argv=POWERSHELL_PREFIX + [prefix + command], cleanup_argv=cleanup_argv,
    )


def _clean_line(raw_line: str) -> str:
    return raw_line.replace("\x00", "").rstrip("\n")


# A run of \r before \n still ends a real line: sfc.exe writes "\r\r\n".
_LINE_END = re.compile(r"\r*\n|\r+")
# DISM's progress bar, e.g. "[===  62.2%==  ]": a redraw even when it ends in a newline.
_PROGRESS_BAR = re.compile(r"^\s*\[[= ]*(\d{1,3})[.,]\d%[= ]*\]\s*$")


def _thin_progress(emit):
    """Passes a progress bar on only when it enters another 10 %."""
    last = None

    def thinned(line: str) -> None:
        nonlocal last
        bar = _PROGRESS_BAR.match(line)
        if bar:
            step = int(bar.group(1)) // 10
            if step == last:
                return
            last = step
        emit(line)

    return thinned


def _looks_utf16(chunk: bytes, utf16: bool = False) -> bool:
    """sfc.exe (and a few other console tools) write UTF-16LE into a pipe.
    Every ASCII character (spaces, digits, punctuation, Latin letters) then
    carries a NUL byte - UTF-8 output has none. 10 % still catches mostly
    Cyrillic text (research M3); a UTF-16 space or newline catches the rest
    (a Russian sfc line has 8.8 %, C2-6). Once in UTF-16, any NUL keeps it."""
    if utf16:
        return 0 in chunk or len(chunk) < 2
    return len(chunk) >= 2 and (chunk.count(0) * 10 >= len(chunk) or b" \x00" in chunk or b"\n\x00" in chunk)


def _iter_output_segments(fd: int):
    """Read raw bytes and split on \\r or \\n, yielding (text, is_real_line).

    Tools like DISM/chkdsk redraw progress with a bare \\r instead of a
    newline; splitting on \\n only left that progress invisible for the
    whole run, which looked identical to a genuine hang. A bare-\\r segment
    is a transient progress redraw (is_real_line=False) - callers still see
    it live but shouldn't treat it as a persistent line of output, or a
    single DISM run turns into hundreds of near-duplicate audit-log/report
    entries.

    Output is UTF-8 (the prefix sets it), except from a tool that writes
    UTF-16LE itself (sfc): each chunk is checked and decoded accordingly,
    so its lines and verdict reach the report and audit log.
    """
    utf16 = False
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    while True:
        chunk = os.read(fd, READ_CHUNK_SIZE)
        if not chunk:
            break
        if _looks_utf16(chunk, utf16) != utf16:
            utf16 = not utf16
            buf += decoder.decode(b"", final=True)
            decoder = codecs.getincrementaldecoder("utf-16-le" if utf16 else "utf-8")("replace")
        buf += decoder.decode(chunk)
        while True:
            match = _LINE_END.search(buf)
            if match is None:
                break
            is_real_line = match.group().endswith("\n")
            if not is_real_line and match.end() == len(buf):
                # Trailing \r with nothing after it yet - it may be the first
                # half of a \r\n split across two read() chunks. Wait for
                # more data instead of guessing wrong and losing the line.
                break
            text = buf[: match.start()]
            yield text, is_real_line and _PROGRESS_BAR.match(text) is None
            buf = buf[match.end() :]
    buf += decoder.decode(b"", final=True)
    if buf.rstrip("\r"):
        yield buf.rstrip("\r"), True


TIMEOUT_EXIT_CODE = -2
CANCELLED_EXIT_CODE = -3
POWERSHELL_NOT_FOUND_EXIT_CODE = -4


CHECK_STATES = ("APPLIED", "NOT_APPLIED", "UNKNOWN")
# A state check only reads - it must never hold a batch for long.
CHECK_INACTIVITY_SEC = 60
CHECK_HARD_CAP_SEC = 120


def parse_check_state(lines: list[str]) -> str:
    """The answer of a check_command (research G09): its last non-empty line
    when that is one of CHECK_STATES, otherwise UNKNOWN."""
    for line in reversed(lines):
        text = line.strip().upper()
        if text:
            return text if text in CHECK_STATES else "UNKNOWN"
    return "UNKNOWN"


class ProcessCanceller:
    """Lets another thread end a subprocess the worker thread is blocked on.

    The worker calls attach(process) right after Popen and detach() once it
    has the result; cancel() (any thread) kills the whole process tree.
    A cancel that arrives before attach() is remembered, so the process is
    killed the moment it starts - a click can never be lost to that race."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self.cancelled = False

    def attach(self, process: subprocess.Popen) -> None:
        with self._lock:
            self._process = process
            kill_now = self.cancelled
        if kill_now:
            kill_process_tree(process)

    def detach(self) -> None:
        with self._lock:
            self._process = None

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            process = self._process
        if process is not None:
            kill_process_tree(process)


class PlanRun:
    """Runs one ExecutionPlan to completion on the calling thread - the
    Qt-free core that ActionRunner puts on a QThread and the headless CLI
    (research G21) calls directly, so both paths run commands, watch for
    hangs and split out PFJSON lines the same way.

    captured_output holds the persistent lines (no progress redraws, no
    PFJSON lines); pfjson holds the parsed PFJSON objects (portablefix/pfjson.py).

    check_plan (research G09): the action's "already applied?" check, run
    first; when it answers APPLIED the plan itself never runs, skipped_applied
    is set and the run counts as a success. After a successful run it is
    asked again, so check_state is the state after the run."""

    def __init__(
        self, plan: ExecutionPlan, inactivity_timeout_sec: int | None = None, hard_cap_sec: int | None = None,
        check_plan: ExecutionPlan | None = None,
    ):
        self._plan = plan
        self._check_plan = check_plan
        self._check_run: "PlanRun | None" = None
        self._cleanup_canceller: ProcessCanceller | None = None
        self.check_state: str | None = None
        self.skipped_applied = False
        self.captured_output: list[str] = []
        self.pfjson: list[dict] = []
        self.process: subprocess.Popen | None = None
        self.cancel_requested = False
        self._timed_out = False
        self._last_activity = time.monotonic()
        self._watchdog_stop = threading.Event()
        # None means "use the module default" - looked up live in _watchdog
        # (not snapshotted here) so tests can still patch INACTIVITY_TIMEOUT_SEC
        # after construction, same as they already do for WATCHDOG_POLL_SEC.
        self._inactivity_timeout_override = inactivity_timeout_sec
        self._hard_cap_override = hard_cap_sec

    def cancel(self) -> None:
        self.cancel_requested = True
        if self._check_run is not None:
            self._check_run.cancel()
        if self._cleanup_canceller is not None:
            self._cleanup_canceller.cancel()
        if self.process is not None:
            kill_process_tree(self.process)

    def _check(self) -> str:
        check = PlanRun(self._check_plan, inactivity_timeout_sec=CHECK_INACTIVITY_SEC, hard_cap_sec=CHECK_HARD_CAP_SEC)
        self._check_run = check
        code = check.run()
        self._check_run = None
        self.check_state = parse_check_state(check.captured_output) if code == 0 else "UNKNOWN"
        return self.check_state

    def _run_check(self, emit) -> bool:
        """True when the check says the change is already in place."""
        if self._check() != "APPLIED":
            return False
        line = "[PortableFix] Already applied - nothing to do (state check: APPLIED). Skipped."
        self.captured_output.append(line)
        emit(line)
        return True

    def _watchdog(self) -> None:
        start = time.monotonic()
        while not self._watchdog_stop.wait(WATCHDOG_POLL_SEC):
            now = time.monotonic()
            timeout = (
                self._inactivity_timeout_override
                if self._inactivity_timeout_override is not None
                else INACTIVITY_TIMEOUT_SEC
            )
            hard_cap = self._hard_cap_override if self._hard_cap_override is not None else HARD_CAP_SEC
            if now - self._last_activity > timeout or now - start > hard_cap:
                self._timed_out = True
                if self.process is not None:
                    kill_process_tree(self.process)
                break

    @staticmethod
    def _segments(process: subprocess.Popen):
        """_iter_output_segments of the process's stdout, read on a helper
        thread, ending once the PROCESS has ended and the pipe has had
        PIPE_DRAIN_SEC to reach EOF (research K5). Ending at EOF alone hung
        the batch for good when a process the command started outlived
        PowerShell holding the inherited pipe: the watchdog then had no
        PowerShell left to kill and Cancel did nothing."""
        segments: queue.Queue = queue.Queue()

        def pump():
            try:
                for item in _iter_output_segments(process.stdout.fileno()):
                    segments.put(item)
                segments.put(None)
            except BaseException as exc:  # handed to the run's own error path
                segments.put(exc)

        # shortcut: the pump left blocked on an orphan's pipe stays behind as
        # a daemon thread - one per such run, ends with the orphan.
        threading.Thread(target=pump, daemon=True).start()
        exited_at = None
        while True:
            try:
                item = segments.get(timeout=0.5)
            except queue.Empty:
                item = ()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            if item:
                yield item
            # Checked on every pass, not only when the pipe is quiet: an
            # orphan that keeps writing must not keep the run alive (C2-5).
            if process.poll() is not None:
                exited_at = exited_at or time.monotonic()
                if time.monotonic() - exited_at >= PIPE_DRAIN_SEC:
                    return

    def _cleanup(self, emit) -> None:
        if not self._plan.cleanup_argv:
            return
        # Said first, so a cancelled action that waits here does not look stuck.
        emit(f"[PortableFix] Cleaning up after termination (at most {CLEANUP_TIMEOUT_SEC} s)...")
        # A cancel() that comes now (a second click, the app closing) ends the cleanup too.
        self._cleanup_canceller = ProcessCanceller()
        try:
            result = run_bounded(
                self._plan.cleanup_argv, timeout=CLEANUP_TIMEOUT_SEC, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                canceller=self._cleanup_canceller,
            )
            emit(f"[PortableFix] Cleanup after termination finished (exit {result.returncode}).")
        except (OSError, subprocess.SubprocessError):
            emit("[PortableFix] Cleanup after termination did not finish.")

    def run(self, emit=lambda line: None) -> int:
        """Runs the plan, passing every live line to emit(); returns the exit
        code (or one of the negative codes above)."""
        if self._plan.mode == "dry_run":
            line = f"[DRY-RUN] {self._plan.display_command}"
            self.captured_output.append(line)
            emit(line)
            return 0

        if self._check_plan is not None and self._plan.mode == "run":
            if self._run_check(emit):
                self.skipped_applied = True
                return 0
            if self.cancel_requested:
                emit("[PortableFix] Action cancelled by user.")
                return CANCELLED_EXIT_CODE

        try:
            process = subprocess.Popen(
                self._plan.argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            emit("[PortableFix] PowerShell was not found on this system.")
            return POWERSHELL_NOT_FOUND_EXIT_CODE
        self.process = process
        if self.cancel_requested:
            # cancel() came between the state check and the line above, saw
            # no process and killed nothing - end it here instead.
            kill_process_tree(process)
        self._last_activity = time.monotonic()
        watchdog = threading.Thread(target=self._watchdog, daemon=True)
        watchdog.start()
        try:
            assert process.stdout is not None
            for segment, is_real_line in self._segments(process):
                self._last_activity = time.monotonic()
                line = _clean_line(segment)
                if not line:
                    continue
                if is_real_line and pfjson.is_pfjson(line):
                    # Machine-readable records (research G02/G05) - kept
                    # out of the console and the audit log's output text.
                    payload = pfjson.parse_line(line)
                    if payload is not None:
                        self.pfjson.append(payload)
                    continue
                emit(line)
                if is_real_line:
                    self.captured_output.append(line)
            process.wait()
            self._watchdog_stop.set()
            if self._timed_out:
                emit("[PortableFix] Action timed out and was terminated.")
                self._cleanup(emit)
                return TIMEOUT_EXIT_CODE
            if self.cancel_requested:
                emit("[PortableFix] Action cancelled by user.")
                self._cleanup(emit)
                return CANCELLED_EXIT_CODE
            if process.returncode == 0 and self._check_plan is not None:
                # Looked at again after the change: check_state is then what
                # is in place now, which the snapshot keeps so the next visit
                # sees what Windows turned back (G09 drift).
                self._check()
            return process.returncode
        except Exception:
            self._watchdog_stop.set()
            kill_process_tree(process)
            process.wait()
            return -1


class ActionRunner(QThread):
    output_line = Signal(str)
    finished_with_code = Signal(int)

    TIMEOUT_EXIT_CODE = TIMEOUT_EXIT_CODE
    CANCELLED_EXIT_CODE = CANCELLED_EXIT_CODE
    POWERSHELL_NOT_FOUND_EXIT_CODE = POWERSHELL_NOT_FOUND_EXIT_CODE

    def __init__(
        self,
        plan: ExecutionPlan,
        parent=None,
        inactivity_timeout_sec: int | None = None,
        hard_cap_sec: int | None = None,
        check_plan: ExecutionPlan | None = None,
        engine_job=None,
    ):
        """engine_job (rust_engine.EngineJob): run the action through pfx.exe;
        the plan is then only for when that cannot be used."""
        super().__init__(parent)
        limits = {"inactivity_timeout_sec": inactivity_timeout_sec, "hard_cap_sec": hard_cap_sec}
        if engine_job is None:
            self._core = PlanRun(plan, check_plan=check_plan, **limits)
        else:
            from .rust_engine import EngineRun  # it imports this module

            self._core = EngineRun(engine_job, plan, check_plan=check_plan, **limits)
        self.finished.connect(self.deleteLater)

    @property
    def captured_output(self) -> list[str]:
        return self._core.captured_output

    @property
    def skipped_applied(self) -> bool:
        return self._core.skipped_applied

    @property
    def check_state(self) -> str | None:
        return self._core.check_state

    @property
    def pfjson(self) -> list[dict]:
        return self._core.pfjson

    @property
    def undo(self):
        """The run's UndoOutcome when pfx.exe ran it, else None."""
        return getattr(self._core, "undo", None)

    @property
    def recorded(self) -> bool:
        return getattr(self._core, "recorded", True)

    @property
    def engine_run_id(self) -> str:
        return getattr(self._core, "engine_run_id", "")

    @property
    def _process(self):
        return self._core.process

    @property
    def _cancel_requested(self) -> bool:
        return self._core.cancel_requested

    def cancel(self) -> None:
        self._core.cancel()

    def run(self) -> None:
        self.finished_with_code.emit(self._core.run(_thin_progress(self.output_line.emit)))


"""Runs an action of the window through App\\pfx.exe instead of executor.PlanRun
(setting `rust_engine`, on by default; the protocol: "pfx engine" in rust/README.md), and the
command line of cli.py (run_command_line).

pfx.exe runs with this process's rights, often as an administrator, from a
folder a standard user may be able to write. So its bytes are read once,
checked against the signed Data/SHA256SUMS, and a copy of those same bytes is
started from a new folder that only administrators (not elevated: this user)
can write. A manifest of another version does not count: with an older signed
release's files on the stick, that release's pfx.exe would be started. Nothing beside App\\pfx.exe - a DLL, a manifest - is there.

The Python engine takes over only while no request was sent, or no command
line started (EngineUnavailable). A refusal is final, also one instead of a
greeting, and so is a run that got lost: it may have changed something.
"""

import ctypes
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from . import action_service, elevation, ops, paths
from .executor import (
    CANCELLED_EXIT_CODE,
    CHECK_HARD_CAP_SEC,
    CLEANUP_TIMEOUT_SEC,
    HARD_CAP_SEC,
    TIMEOUT_EXIT_CODE,
    PlanRun,
)
from .models import ActionDef
from .module_engine import USER_MODULES_DIR
from .settings import Settings
from .target_user import TargetUser, is_valid_sid
from .update_swap import installed_app_files
from .version import APP_VERSION

ENGINE_EXE = "App/pfx.exe"
MAX_EXE_BYTES = 64 * 1024 * 1024
PROTOCOL = 1
# It reads and hashes the catalog before its first line; slow sticks take seconds.
START_TIMEOUT_SEC = 60
STOP_TIMEOUT_SEC = 10
# What pfx itself uses for a run its gate refused (pfx-core/src/exec.rs).
REFUSED_EXIT_CODE = -5
# Exit codes with which Windows ends a program it could not load: access denied, not
# a valid image, a missing DLL, ordinal or entry point, a DLL that failed to start,
# a file the code integrity policy refuses. Not one instruction of main ran.
NOT_LOADED = {0xC0000022, 0xC000007B, 0xC0000135, 0xC0000138, 0xC0000139, 0xC0000142, 0xC0000428}


class EngineUnavailable(Exception):
    """pfx.exe cannot be used at all, and nothing was asked of it."""


class EngineRefused(Exception):
    """pfx.exe started and refused to work now (an update, another window):
    the answer for this action. The next one may ask again."""


@dataclass(frozen=True)
class EngineJob:
    """One run as the window wants it. accept_risk holds what the technician
    confirmed, restore_point and hive_backup what became of each ("done",
    "declined", "declined_confirmed"), "" when nothing was confirmed; the
    engine refuses without them."""
    action: ActionDef
    dry_run: bool
    base_dir: Path
    state_dir: Path
    run_id: str
    language: str
    target_user: TargetUser | None
    allow_modified_modules: bool = False
    item_ids: list[str] | None = None
    accept_risk: str = ""
    restore_point: str = ""
    hive_backup: str = ""

    def wanted(self) -> tuple:
        """The arguments an engine for this job starts with, and the one setting
        it reads from settings.json by itself: another value needs another engine."""
        user = self.target_user
        if user is None or not is_valid_sid(user.target_sid):
            # Asked without a user, pfx would look for one itself.
            raise EngineUnavailable("the signed-in user is not known")
        return ((
            "--root", str(self.base_dir), "--state-dir", str(self.state_dir), "--language", self.language,
            "--user", user.target_sid, *(("--profile", user.profile) if user.profile else ()),
            *(("--admin-protection",) if user.admin_protection else ()),
        ), self.allow_modified_modules)


def chosen(settings: Settings, base_dir: Path) -> bool:
    """Whether pfx.exe is asked at all. Not from a checkout, which has none. And
    not where it would refuse what this program runs: without administrator
    rights pfx loads signed files only, no UserModules/ and no edited catalog."""
    base = Path(base_dir)
    if not settings.rust_engine or not (getattr(sys, "frozen", False) or (base / ENGINE_EXE).is_file()):
        return False
    return elevation.is_admin() or not (
        settings.allow_modified_modules or any((base / USER_MODULES_DIR).glob("*/actions.yaml"))
    )


def verified_copy(base_dir: Path) -> Path:
    """A private copy of App\\pfx.exe, made of the bytes that were checked."""
    expected = installed_app_files(Path(base_dir)).get(ENGINE_EXE)
    if expected is None:
        raise EngineUnavailable(f"App\\pfx.exe is not in a signed Data\\SHA256SUMS of version {APP_VERSION}")
    folder = None
    try:
        with open(Path(base_dir) / ENGINE_EXE, "rb") as handle:
            data = handle.read(MAX_EXE_BYTES + 1)
        if hashlib.sha256(data).hexdigest() != expected:
            raise EngineUnavailable("App\\pfx.exe does not match the signed Data\\SHA256SUMS")
        elevated = elevation.is_admin()
        # Never the user's own %TEMP% when elevated.
        parent = paths.resolve_windir_temp_root() if elevated else Path(tempfile.gettempdir())
        if parent is None:
            raise EngineUnavailable("the Windows Temp folder was not found")
        folder = Path(tempfile.mkdtemp(prefix="PortableFix-engine-", dir=parent))
        # Asked before the file is there: from here on nobody else can put one in.
        if elevated and not paths.admin_only(str(folder)):
            raise EngineUnavailable(f"{folder} is not for administrators only")
        exe = folder / "pfx.exe"
        exe.write_bytes(data)
        return exe
    except (OSError, EngineUnavailable) as exc:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        raise EngineUnavailable(str(exc)) from exc


def _start_tied(argv: list[str], flags: int, **pipes) -> subprocess.Popen:
    """Starts argv in a Job Object that ends it (and pfx its own children) when
    this process is ended. What an action starts on purpose is not in it.
    EngineUnavailable: not one instruction of it ran."""
    kernel32, resume = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll").NtResumeProcess
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    resume.argtypes = [wintypes.HANDLE]
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION (class 9) of 64-bit Windows, with LimitFlags =
    # KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK. The handle stays open until this process ends.
    limits = (ctypes.c_uint32 * 36)()
    limits[4] = 0x2000 | 0x1000
    job = kernel32.CreateJobObjectW(None, None)
    if not job or not kernel32.SetInformationJobObject(job, 9, limits, ctypes.sizeof(limits)):
        raise EngineUnavailable("no Job Object for pfx.exe")
    try:
        # CREATE_SUSPENDED: it runs only once it is in the job.
        process = subprocess.Popen(argv, creationflags=flags | 0x4, **pipes)
    except OSError as exc:
        raise EngineUnavailable(f"pfx.exe does not start: {exc}") from exc
    if not kernel32.AssignProcessToJobObject(job, int(process._handle)) or resume(int(process._handle)):
        process.kill()
        process.communicate()
        raise EngineUnavailable("pfx.exe could not be put into a Job Object")
    return process


def run_command_line(base_dir: Path, argv: list[str], say, before_start) -> tuple[int, str]:
    """`argv` (PortableFix.exe's own switches) through pfx.exe, its lines to
    say(). Returns its exit code and what it wrote to stderr. before_start()
    comes last before the start. It keeps this process's current folder: the
    file names in argv may be relative to it."""
    exe = verified_copy(base_dir)
    errors = exe.with_name("stderr.txt")
    try:
        before_start()
        # Without a console of its own to share (a windowed exe) it would open one.
        flags = 0 if ctypes.WinDLL("kernel32").GetConsoleCP() else subprocess.CREATE_NO_WINDOW
        with open(errors, "wb") as stderr:
            process = _start_tied(
                [str(exe), "--root", str(base_dir), *argv], flags,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
            )
        while True:
            try:
                for line in process.stdout:
                    say(line.decode("utf-8", "replace").removesuffix("\n").removesuffix("\r"))
                return process.wait(), errors.read_text(encoding="utf-8", errors="replace").strip()[:500]
            except KeyboardInterrupt:
                pass  # pfx got the Ctrl+C too: it ends the action, records it and says so
    finally:
        shutil.rmtree(exe.parent, ignore_errors=True)


class _Engine:
    """One running `pfx engine`."""

    def __init__(self, job: EngineJob):
        self.wanted = job.wanted()
        self.busy = False
        self.errors: list[str] = []
        self._seq = 0
        self._send_lock = threading.Lock()
        self._replies: queue.Queue = queue.Queue()
        self._stderr = ""
        exe = verified_copy(job.base_dir)
        try:
            with open(exe.with_name("stderr.txt"), "wb") as errors:
                self.process = subprocess.Popen(
                    [str(exe), "engine", *self.wanted[0]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    # Not the window's folder, maybe on the stick: PowerShell and cmd look there for programs.
                    cwd=paths._system32_dir() if os.name == "nt" else None,
                )
        except OSError as exc:  # also what a policy or an antivirus blocks
            shutil.rmtree(exe.parent, ignore_errors=True)
            raise EngineUnavailable(f"pfx.exe does not start: {exc}") from exc
        self._reader = threading.Thread(target=self._read, args=(exe.parent,), daemon=True)
        self._reader.start()
        hello = self.next(START_TIMEOUT_SEC)
        if hello is None and self.process.returncode == 1 and "refused:" in self._stderr:
            raise EngineRefused(self._stderr)
        hello = hello or {}
        if (hello.get("type"), hello.get("protocol"), hello.get("version")) != ("hello", PROTOCOL, APP_VERSION):
            self.kill()
            self._reader.join(STOP_TIMEOUT_SEC)
            raise EngineUnavailable(self._stderr or "pfx.exe gave no valid greeting")
        self.errors = [str(error) for error in hello.get("errors") or []]

    def _read(self, folder: Path) -> None:
        """Always reading, so that neither side waits for the other. Ends with
        the engine, and puts None behind its last reply."""
        try:
            for line in self.process.stdout:
                self._replies.put(dict(json.loads(line)))
        except (OSError, TypeError, ValueError):
            self.process.kill()
        self.process.wait()
        try:
            self._stderr = (folder / "stderr.txt").read_text(encoding="utf-8", errors="replace").strip()[:500]
        except OSError:
            pass
        # shortcut: the copy (about 3 MB) stays behind when this process ends before the engine.
        shutil.rmtree(folder, ignore_errors=True)
        self._replies.put(None)

    def next(self, timeout: float) -> dict | None:
        """The next reply, {} when the time is up, None when the engine has ended."""
        try:
            return self._replies.get(timeout=max(timeout, 0))
        except queue.Empty:
            return {}

    def send(self, kind: str, **fields) -> int:
        with self._send_lock:
            self._seq += 1
            self.process.stdin.write(json.dumps({"type": kind, "seq": self._seq, **fields}).encode("ascii") + b"\n")
            self.process.stdin.flush()
            return self._seq

    def kill(self) -> None:
        """The processes it started end with it (its Job Object)."""
        self.process.kill()
        try:
            self.process.wait(STOP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            pass

    def stop(self) -> None:
        """The end of its input ends the engine. A run in progress is cancelled
        by it, cleaned up and recorded, so that is waited for."""
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(CLEANUP_TIMEOUT_SEC + 60 if self.busy else STOP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            self.kill()


# One engine for the window's whole session: it runs one action at a time, like
# the window. A start that failed is not tried again for the same settings.
_current: _Engine | None = None
_failed: tuple[tuple, str] | None = None
# The window stops the engine from its own thread, a run starts it from another.
_lock = threading.RLock()


def stop() -> None:
    """Before an update, before "Restart as administrator" and when the window
    closes: the engine holds the window's mutex until it ends."""
    global _current
    with _lock:
        engine, _current = _current, None
        if engine is not None:
            engine.stop()


def _engine_for(job: EngineJob) -> _Engine:
    """The engine for this job, marked busy: the caller clears that."""
    global _current, _failed
    wanted = job.wanted()
    with _lock:
        if _failed is not None and _failed[0] == wanted:
            raise EngineUnavailable(_failed[1])
        if _current is not None and (_current.wanted != wanted or _current.process.poll() is not None):
            stop()
        if _current is None:
            try:
                _current = _Engine(job)
            except EngineUnavailable as exc:
                _failed = (wanted, str(exc))
                raise
        _current.busy = True
        return _current


class EngineRun(PlanRun):
    """A PlanRun whose action runs in pfx.exe; the plan is for the fallback.
    `undo` is what action_service.undo_outcome is for a run in Python, None
    when Python ran it. recorded False: the engine could not write its own
    records, so nothing more should be changed. engine_run_id: whose folder in
    Backups\\ holds the logs of a scanner, "" when Python ran it."""

    def __init__(self, job: EngineJob, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._job = job
        self._engine: _Engine | None = None
        self.engine_run_id = ""
        self._cancel_lock = threading.Lock()
        self.undo: action_service.UndoOutcome | None = None
        self.recorded = True

    def cancel(self) -> None:
        with self._cancel_lock:
            super().cancel()
            self._forward_cancel()

    def _forward_cancel(self) -> None:
        # Once per click: a second one ends the cleanup too.
        if self.engine_run_id:
            try:
                self._engine.send("cancel", run_id=self.engine_run_id)
            except (OSError, ValueError):
                pass  # the engine is gone, and its processes with it

    def run(self, emit=lambda line: None) -> int:
        try:
            self._engine = _engine_for(self._job)
        except EngineUnavailable as exc:
            emit(f"[PortableFix] The Rust engine cannot be used ({exc}) - the Python engine runs this action.")
            return super().run(emit)
        except EngineRefused as exc:
            return self._refused(str(exc), emit)
        try:
            if self.cancel_requested:
                emit("[PortableFix] Action cancelled by user.")
                self.undo = action_service.UndoOutcome()
                return CANCELLED_EXIT_CODE
            while self._engine.errors:
                emit(f"[PortableFix] Rust engine: {self._engine.errors.pop(0)}")
            return self._ask(emit)
        except Exception:
            # Nothing past this point may reach the Python engine.
            return self._lost("The Rust engine stopped answering")
        finally:
            self._engine.busy = False

    def _ask(self, emit) -> int:
        job, action = self._job, self._job.action
        fields = {"items": list(job.item_ids)} if job.item_ids else {}
        if not job.dry_run:
            fields["language"] = job.language
            fields |= {k: v for k, v in (
                ("accept_risk", job.accept_risk), ("restore_point", job.restore_point), ("hive_backup", job.hive_backup)) if v}
        # The item listing, the checks before and after, the action and its cleanup, each at its own limit.
        deadline = time.monotonic() + (
            (HARD_CAP_SEC if action.hard_cap_sec is None else action.hard_cap_sec)
            + action_service.ITEMS_LIST_HARD_CAP_SEC + 2 * CHECK_HARD_CAP_SEC + CLEANUP_TIMEOUT_SEC + 60
        )
        seq = self._engine.send("preview" if job.dry_run else "run", action=action.id, **fields)
        cancelled = False
        while True:
            reply = self._engine.next(1)
            if self.cancel_requested and not cancelled:
                cancelled = True
                deadline = min(deadline, time.monotonic() + CLEANUP_TIMEOUT_SEC + 60)
            late = reply == {} and time.monotonic() >= deadline
            if reply is None or late:
                self._lost("The Rust engine did not end in time" if late else "The Rust engine ended without a result")
                emit(self.captured_output[-1])
                return TIMEOUT_EXIT_CODE if late else -1
            if reply.get("seq") != seq:
                continue
            kind = reply["type"]
            if kind == "started":
                with self._cancel_lock:
                    self.engine_run_id = reply["run_id"]
                    if self.cancel_requested:
                        self._forward_cancel()
                emit(f"[PortableFix] Rust engine, run {self.engine_run_id}")
            elif kind == "line":
                self.captured_output.append(reply["text"])
                emit(reply["text"])
            elif kind == "error" and reply["code"] != "internal_error":
                if reply["code"] == "unknown_action":
                    # The window has it: this engine read another catalog. The next action starts a new one.
                    self._engine.busy = False
                    self._engine.stop()
                return self._refused(reply["text"], emit)
            elif kind == "error":
                self._lost(f"The Rust engine failed ({reply['text']})")
                emit(self.captured_output[-1])
                return -1
            elif kind == "result":
                code, output, undo = int(reply["exit_code"]), list(reply["output"]), action_service.UndoOutcome(
                    steps=list(reply["undo_steps"]), irreversible=str(reply["irreversible"]))
                self.pfjson, self.check_state = list(reply["pfjson"]), reply["check_state"]
                self.skipped_applied, self.recorded = reply["already_applied"] is True, reply["recorded"] is True
                self.captured_output, self.undo = output, undo
                return code

    def _refused(self, why: str, emit) -> int:
        line = f"[PortableFix] Refused by the Rust engine, nothing was changed: {why}"
        self.captured_output = [line]
        self.undo = action_service.UndoOutcome()
        emit(line)
        return REFUSED_EXIT_CODE

    def _lost(self, what: str) -> int:
        """No answer to a run that may have started: its processes end with the
        engine, and whatever it changed is listed like after a failed run."""
        job = self._job
        self._engine.kill()
        self.captured_output.append(f"[PortableFix] {what} - the action may have changed something.")
        self.undo = action_service.UndoOutcome()
        if not job.dry_run:
            # The name it has while there is no file: one action per run id.
            folder = Path(job.state_dir) / "Backups" / self.engine_run_id / "state"
            saved = folder / f"{ops.state_file_stem(job.action.id)}.json"
            self.undo = action_service.undo_outcome(
                job.action, -1, language=job.language, target_user=job.target_user, item_ids=job.item_ids,
                ops_state=saved if self.engine_run_id and saved.is_file() else None,
            )
        return -1

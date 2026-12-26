import hashlib
import os
import re
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

from .audit_log import audit_log_path
from .backup_acl import HARDEN_PS, references_backup_dir
from .ops import ps_str
from .paths import PROFILE_LIST_KEY, powershell_executable


_TITLE_LINE = "# PortableFix undo script"
_NO_STEPS_LINE = "# No reversible changes were made in this run."
# Far above any real script; read on the GUI thread for the run history.
_MAX_SCRIPT_BYTES = 10 * 1024 * 1024
# SHA-256 of each script by run id. HKLM, because the state folder may be
# writable without administrator rights and this key is not; unlike the locked
# %ProgramData%\PortableFix it can still be read without them.
_HASH_KEY = r"SOFTWARE\PortableFix\UndoScripts"
# Programs from the Windows folders, modules also from Program Files, as for an
# elevated action (paths.elevated_environment): PATH and the module path of the
# window an undo is started from can name folders a standard user can write.
# So can its ProgramData, from which the steps import their backups. The folders
# come from HKLM (.NET expands %SystemDrive% in the value, hence that one first).
# No cmdlet in it, and none before it: finding one would already use the old
# module path.
SAFE_PATHS_PS = (
    "$__pfWin = [Environment]::SystemDirectory; $env:PSModulePath = $PSHOME + '\\Modules;' + $__pfWin + '\\WindowsPowerShell\\v1.0\\Modules;' + "
    "[Microsoft.Win32.Registry]::GetValue('HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion', 'ProgramFilesDir', $__pfWin) + '\\WindowsPowerShell\\Modules'; "
    "$env:PATH = $__pfWin + ';' + [IO.Path]::GetDirectoryName($__pfWin) + ';' + $__pfWin + '\\Wbem;' + $__pfWin + '\\WindowsPowerShell\\v1.0'; "
    "$env:SystemRoot = $env:windir = [IO.Path]::GetDirectoryName($__pfWin); $env:SystemDrive = $__pfWin.Substring(0, 2); "
    f"$env:ProgramData = [Microsoft.Win32.Registry]::GetValue('HKEY_LOCAL_MACHINE\\{PROFILE_LIST_KEY}', 'ProgramData', $env:SystemDrive + '\\ProgramData'); "
)
# undo.ps1 may run in the user's own window, which keeps its environment after `exit`.
SAVE_PATHS_PS = (
    "$__pfOldPath = $env:PATH; $__pfOldModules = $env:PSModulePath; "
    "$__pfOldEnv = $env:SystemRoot, $env:windir, $env:SystemDrive, $env:ProgramData; "
)
RESTORE_PATHS_PS = (
    "$env:PATH = $__pfOldPath; $env:PSModulePath = $__pfOldModules; "
    "$env:SystemRoot, $env:windir, $env:SystemDrive, $env:ProgramData = $__pfOldEnv; "
)
SECURE_BACKUP_DIR_PS = HARDEN_PS.rstrip().replace("exit 1", RESTORE_PATHS_PS + "exit 1")


def _record_sha256(run_id: str, sha256: str) -> None:
    """Not possible without administrator rights: that script stays unverified."""
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE, _HASH_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
        ) as key:
            winreg.SetValueEx(key, run_id, 0, winreg.REG_SZ, sha256)
    except (ImportError, OSError):
        pass


def forget_sha256(run_id: str) -> None:
    """For a run whose Backups folder was deleted. Without administrator rights
    the value stays: a hash, which no script matches any more."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, _HASH_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY,
        ) as key:
            winreg.DeleteValue(key, run_id)
    except (ImportError, OSError):
        pass


def _recorded_sha256(run_id: str) -> str | None:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, _HASH_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            return winreg.QueryValueEx(key, run_id)[0]
    except (ImportError, OSError):
        return None


def undo_script_path(base_dir: Path, run_id: str) -> Path:
    return base_dir / "Backups" / run_id / "undo.ps1"


def read_run_script(base_dir: Path, run_id: str) -> tuple[str, str | None] | None:
    """The text and SHA-256 of the undo.ps1 of `run_id` on this PC, or None
    when there is none or it has nothing to undo. The SHA-256 is None when it
    is not the one recorded as administrator when the script was written: the
    file was changed or planted, or the run was made without administrator
    rights or by an earlier version.

    `run_id` may come from a report file on the stick, so it must be a plain
    folder name, and the script's own header must name the same run."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        return None
    path = undo_script_path(base_dir, run_id)
    try:
        if path.stat().st_size > _MAX_SCRIPT_BYTES:
            return None
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    if lines[:2] != [_TITLE_LINE, f"# run_id: {run_id}"] or _NO_STEPS_LINE in lines:
        return None
    # Scripts of the first versions name no computer.
    computer = "# computer: "
    if len(lines) > 2 and lines[2].startswith(computer) and lines[2] != computer + socket.gethostname():
        return None
    sha256 = hashlib.sha256(raw).hexdigest()
    return text, sha256 if sha256 == _recorded_sha256(run_id) else None


def script_outline(text: str) -> tuple[list[str], list[str]] | None:
    """What an undo.ps1 written by create_undo_script does, for the undo
    view: the code of its steps in the order they run (newest change first)
    and its "NOT reversible" lines. None when the text has neither - then
    only the script itself can be shown. Read-only: nothing is run."""
    lines = text.splitlines()
    steps: list[str] = []
    irreversible: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if re.fullmatch(r"# undo step \d+ of \d+", line) and lines[index + 1:index + 2] == ["& { try {"]:
            index += 2
            body = []
            while index < len(lines) and not lines[index].startswith("} catch { $script:__pfUndoFailed++; "):
                body.append(lines[index])
                index += 1
            steps.append("\n".join(body).strip())
        elif line.startswith("# NOT reversible"):
            while lines[index + 1:index + 2] and lines[index + 1].startswith("#   - "):
                index += 1
                irreversible.append(lines[index][6:])
        index += 1
    return (steps, irreversible) if steps or irreversible else None


def saved_steps_verified(base_dir: Path, run_id: str, steps: list[str]) -> bool:
    """True when `steps` (newest first), read back from the resume file, are
    those of the run's verified undo.ps1. That file lies in the same folder,
    so its steps must not get into a recorded script unchecked."""
    if not steps:
        return True
    script = read_run_script(base_dir, run_id)
    return (
        script is not None and script[1] is not None
        and "\n".join(_step_lines(steps)) in script[0].replace("\r\n", "\n")
    )


def run_command(path: Path, sha256: str) -> str:
    """The PowerShell line that runs exactly the script that was reviewed.

    The folder can be writable without administrator rights, so the file may
    change between the review and the elevated run: it is read once, and the
    same bytes are checked and run. Dot-sourced at the top level because the
    script counts failed steps in $script: scope; a child powershell because
    it ends with `exit`. No double quotes, they would not survive the shell."""
    return (
        f"{powershell_executable()} -NoProfile -ExecutionPolicy Bypass -Command {{ "
        f"{SAFE_PATHS_PS}"
        f"$b = [IO.File]::ReadAllBytes({ps_str(str(path))}); "
        "$h = [BitConverter]::ToString((New-Object Security.Cryptography.SHA256CryptoServiceProvider).ComputeHash($b)) -replace '-'; "
        f"if ($h -ne '{sha256}') {{ Write-Output 'undo.ps1 changed since it was reviewed - not run.'; exit 1 }}; "
        ". ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF))) }"
    )


def _step_lines(steps: list[str]) -> list[str]:
    # Review3 H1: each step in its own scope and try/catch, so a failing
    # step (catalog undos throw, never exit) cannot skip the older ones.
    # items/ops steps catch per item and count into the same total.
    lines = []
    total = len(steps)
    for number, step in enumerate(steps, 1):
        lines.extend([
            f"# undo step {number} of {total}",
            "& { try {",
            step,
            "} catch { $script:__pfUndoFailed++; "
            f"Write-Output ('FAILED: undo step {number} of {total}: ' + $_.Exception.Message) }} }}",
        ])
    return lines


def create_undo_script(
    base_dir: Path,
    run_id: str,
    steps: list[str] | None = None,
    irreversible: list[str] | None = None,
    hive_backups: list[Path] | None = None,
    verified: bool = True,
) -> Path:
    """`verified=False`: some step comes from a file that could have been
    changed, so the script's hash is not recorded."""
    steps = steps or []
    irreversible = irreversible or []
    hive_backups = hive_backups or []
    hostname = socket.gethostname()
    # undo.ps1 is meant to be found and run on its own, possibly by a
    # different technician days later - point back to the full record of the
    # run (same naming as report.generate_report / audit_log.audit_log_path)
    # so "nothing to undo" is never mistaken for "nothing happened".
    report_path = base_dir / "Reports" / f"{hostname}_{run_id}.html"
    lines = [
        _TITLE_LINE,
        f"# run_id: {run_id}",
        f"# computer: {hostname}",
        f"# generated: {datetime.now(timezone.utc).isoformat()}",
        f"# full report: {report_path}",
        f"# audit log:   {audit_log_path(base_dir, run_id)}",
        "",
    ]
    if irreversible:
        # Only comments - these changes have no rollback command, so the
        # script can't undo them; saying so stops anyone assuming it did.
        lines.append("# NOT reversible - ran in this run but has no rollback available:")
        # A line break inside a label would end the comment and turn the
        # rest of it into executable PowerShell - flatten to one line.
        lines.extend(f"#   - {' '.join(str(item).split())}" for item in irreversible)
        lines.append("")
    for folder in hive_backups:
        # A hint, never a step: swapping a hive back rolls back EVERY
        # registry change since the backup (not just PortableFix's) and is
        # only possible offline, so running this script must never do it.
        # A line break in the path would end the comment and make the rest
        # executable - replaced, but spaces (Program Files) are kept as-is.
        where = str(folder).replace("\r", " ").replace("\n", " ")
        lines.extend([
            "# FULL REGISTRY HIVE BACKUP - manual restore only, never run by this script:",
            f"#   {where}  (SOFTWARE.hiv, SYSTEM.hiv)",
            "#   Last resort if Windows no longer starts and the restore point cannot help.",
            "#   Offline only (WinRE > Troubleshoot > Command Prompt; drive letters may differ there):",
            "#   rename <Windows>\\System32\\config\\SOFTWARE and SYSTEM (e.g. to *.old), copy SOFTWARE.hiv",
            "#   and SYSTEM.hiv in their place without the .hiv extension, then restart.",
            "#   This undoes every registry change made since the backup, not just PortableFix's.",
            "",
        ])
    if steps:
        lines.extend([
            "# Programs and modules from the Windows and Program Files folders only, until this script ends:",
            SAVE_PATHS_PS + SAFE_PATHS_PS.rstrip(),
            "",
        ])
        if any(references_backup_dir(step) for step in steps):
            # The steps re-import backups from %ProgramData%\PortableFix as an
            # administrator: refuse to run (exit 1) unless that folder is
            # locked to SYSTEM/Administrators and free of planted files.
            lines.extend(["# Secure the backup folder before importing from it:",  SECURE_BACKUP_DIR_PS, ""])
        lines.append("$__pfUndoFailed = 0")
        lines.extend(_step_lines(steps))
        lines.extend([
            "if ($__pfUndoFailed) { Write-Output ('Undo finished with ' + $__pfUndoFailed"
            f" + ' failure(s) - see the FAILED lines above.'); {RESTORE_PATHS_PS}exit 1 }}",
            f"Write-Output 'Undo finished: all {len(steps)} step(s) ran without a failure.'",
            RESTORE_PATHS_PS + "exit 0",
        ])
    else:
        lines.append(_NO_STEPS_LINE)

    path = undo_script_path(base_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig (BOM): Windows PowerShell 5.1 reads a BOM-less .ps1 in the
    # ANSI codepage, garbling the Slovak labels above and any non-ASCII in an
    # undo command. The file is always rewritten whole (LIFO puts the newest
    # step on top), so the BOM appears exactly once, at the start.
    # Hashed from memory, never read back from the folder.
    # "replace": a program's name in the registry can hold half a surrogate pair.
    raw = ("\n".join(lines) + "\n").replace("\n", os.linesep).encode("utf-8-sig", errors="replace")
    # Beside it first: a full disk must not cost the steps already saved.
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # A scanner or an editor can hold the old file open for a moment.
                if attempt == 2:
                    raise
                time.sleep(0.1)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if verified:
        _record_sha256(run_id, hashlib.sha256(raw).hexdigest())
    return path

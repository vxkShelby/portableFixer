import hashlib
import re
import socket
from datetime import datetime, timezone
from pathlib import Path

from .audit_log import audit_log_path
from .backup_acl import HARDEN_PS, references_backup_dir
from .ops import ps_str


_TITLE_LINE = "# PortableFix undo script"
_NO_STEPS_LINE = "# No reversible changes were made in this run."
# Far above any real script; read on the GUI thread for the run history.
_MAX_SCRIPT_BYTES = 10 * 1024 * 1024


def undo_script_path(base_dir: Path, run_id: str) -> Path:
    return base_dir / "Backups" / run_id / "undo.ps1"


def read_run_script(base_dir: Path, run_id: str) -> tuple[str, str] | None:
    """The text and SHA-256 of the undo.ps1 create_undo_script wrote for `run_id` on this
    PC, or None when there is none or it has nothing to undo.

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
    return text, hashlib.sha256(raw).hexdigest()


def run_command(path: Path, sha256: str) -> str:
    """The PowerShell line that runs exactly the script that was reviewed.

    The folder can be writable without administrator rights, so the file may
    change between the review and the elevated run: it is read once, and the
    same bytes are checked and run. Dot-sourced at the top level because the
    script counts failed steps in $script: scope; a child powershell because
    it ends with `exit`. No double quotes, they would not survive the shell."""
    return (
        "powershell -NoProfile -ExecutionPolicy Bypass -Command { "
        f"$b = [IO.File]::ReadAllBytes({ps_str(str(path))}); "
        "$h = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)) -replace '-'; "
        f"if ($h -ne '{sha256}') {{ Write-Output 'undo.ps1 changed since it was reviewed - not run.'; exit 1 }}; "
        ". ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF))) }"
    )


def create_undo_script(
    base_dir: Path,
    run_id: str,
    steps: list[str] | None = None,
    irreversible: list[str] | None = None,
    hive_backups: list[Path] | None = None,
) -> Path:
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
        if any(references_backup_dir(step) for step in steps):
            # The steps re-import backups from %ProgramData%\PortableFix as an
            # administrator: refuse to run (exit 1) unless that folder is
            # locked to SYSTEM/Administrators and free of planted files.
            lines.extend(["# Secure the backup folder before importing from it:", HARDEN_PS.rstrip(), ""])
        # Review3 H1: each step in its own scope and try/catch, so a failing
        # step (catalog undos throw, never exit) cannot skip the older ones.
        # items/ops steps catch per item and count into the same total.
        lines.append("$__pfUndoFailed = 0")
        total = len(steps)
        for number, step in enumerate(steps, 1):
            lines.extend([
                f"# undo step {number} of {total}",
                "& { try {",
                step,
                "} catch { $script:__pfUndoFailed++; "
                f"Write-Output ('FAILED: undo step {number} of {total}: ' + $_.Exception.Message) }} }}",
            ])
        lines.extend([
            "if ($__pfUndoFailed) { Write-Output ('Undo finished with ' + $__pfUndoFailed"
            " + ' failure(s) - see the FAILED lines above.'); exit 1 }",
            f"Write-Output 'Undo finished: all {total} step(s) ran without a failure.'",
            "exit 0",
        ])
    else:
        lines.append(_NO_STEPS_LINE)

    path = undo_script_path(base_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig (BOM): Windows PowerShell 5.1 reads a BOM-less .ps1 in the
    # ANSI codepage, garbling the Slovak labels above and any non-ASCII in an
    # undo command. The file is always rewritten whole (LIFO puts the newest
    # step on top), so the BOM appears exactly once, at the start.
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return path

import json
import socket
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class AuditEntry:
    timestamp: str
    module_id: str
    action_id: str
    command: str
    exit_code: int | None
    output: str
    dry_run: bool
    hostname: str
    run_id: str
    risk: str = ""
    warned: bool = False
    elevated: bool = False
    # Fields below were added after logs already existed in the field - they
    # all have defaults so older entries (and readers of older logs) keep
    # working; report.py treats a missing key as "not recorded".
    # The exact confirmation text the technician was shown and answered -
    # proof of *what* they were warned about, not just that a dialog fired.
    warning_text: str = ""
    # "module_id/action_id" a _system event is about (e.g. the action a
    # declined confirmation or a restore point was guarding).
    subject: str = ""
    # Technician's answer to a safety prompt: "declined" (risk warning),
    # "proceed" / "skip" (restore point failed - continue without one?).
    decision: str = ""
    # For a created restore point: its SequenceNumber and WMI CreationTime as
    # Get-ComputerRestorePoint reports them - identifies *which* point in
    # rstrui's list this run made. None/"" when it could not be looked up.
    restore_point_sequence: int | None = None
    restore_point_created: str = ""
    # Every subject one panel restore point guarded when the technician
    # picked several programs/packages at once; `subject` is the first of
    # them. [] = the point guarded just `subject`.
    subjects: list[str] = field(default_factory=list)
    # Whose registry hive per-user settings went to (research G25): the
    # signed-in client's when the technician elevated with their own
    # account. "" = not recorded / could not be detected; status is
    # target_user.SAME / DIFFERENT / AMBIGUOUS / NO_USER / UNKNOWN.
    target_user: str = ""
    target_user_sid: str = ""
    target_user_status: str = ""
    # The exact ids a per-item action (research G05) was run on; [] = not
    # a per-item action.
    items: list[str] = field(default_factory=list)
    # Structured findings the action reported (research G02,
    # portablefix/pfjson.py), already validated.
    findings: list[dict] = field(default_factory=list)
    # Device metrics for the trends across visits (P-12, pfjson.metrics).
    metrics: list[dict] = field(default_factory=list)
    # Wall-clock seconds the action ran (research #17), set by the runner
    # after make_entry like `command`. None = not timed (_system events,
    # logs written before the field existed).
    duration_sec: float | None = None
    # The run id pfx.exe used for this action (portablefix/rust_engine.py):
    # its own log and Backups folder. Left out of the line when Python ran it.
    engine_run: str = ""


def make_entry(
    module_id: str,
    action_id: str,
    command: str,
    exit_code: int | None,
    output: str,
    dry_run: bool,
    run_id: str,
    risk: str = "",
    warned: bool = False,
    elevated: bool = False,
    warning_text: str = "",
    subject: str = "",
    decision: str = "",
    restore_point_sequence: int | None = None,
    restore_point_created: str = "",
    subjects: list[str] | None = None,
    target_user: str = "",
    target_user_sid: str = "",
    target_user_status: str = "",
    items: list[str] | None = None,
    findings: list[dict] | None = None,
    metrics: list[dict] | None = None,
) -> AuditEntry:
    return AuditEntry(
        timestamp=datetime.now(timezone.utc).isoformat(),
        module_id=module_id,
        action_id=action_id,
        command=command,
        exit_code=exit_code,
        output=output,
        dry_run=dry_run,
        hostname=socket.gethostname(),
        run_id=run_id,
        risk=risk,
        warned=warned,
        elevated=elevated,
        warning_text=warning_text,
        subject=subject,
        decision=decision,
        restore_point_sequence=restore_point_sequence,
        restore_point_created=restore_point_created,
        subjects=list(subjects or []),
        target_user=target_user,
        target_user_sid=target_user_sid,
        target_user_status=target_user_status,
        items=list(items or []),
        findings=list(findings or []),
        metrics=list(metrics or []),
    )


def audit_log_path(base_dir: Path, run_id: str) -> Path:
    return base_dir / "Logs" / f"{run_id}.jsonl"


def entry_line(entry: AuditEntry) -> str:
    data = asdict(entry)
    if not entry.engine_run:
        del data["engine_run"]
    return json.dumps(data)


def append_entry(base_dir: Path, run_id: str, entry: AuditEntry) -> None:
    path = audit_log_path(base_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(entry_line(entry) + "\n")

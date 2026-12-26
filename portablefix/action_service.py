"""What running one catalog action means, without any GUI (research G21).

The window (portablefix/gui/main_window.py) and the headless CLI
(portablefix/cli.py) both go through these functions, so a batch started
either way builds the same PowerShell plan, writes the same audit entry and
the same undo.ps1 steps:

* temp_protection()  - the %TEMP% self-protection of the two temp cleanups;
* prepare_plan()     - the ExecutionPlan, with the ops state file (G10) and
                       the selected-items file (G05) it needs;
* audit_entry()      - the audit record of a finished run, findings (G02)
                       and item ids included;
* undo_outcome()     - the undo.ps1 steps, or the "not reversible" line.

Qt-free: the CLI imports it before any QApplication exists.
"""

import atexit
import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import elevation, ops, paths, pfjson, signing
from . import items as items_mod
from .audit_log import AuditEntry, make_entry
from .executor import (
    CHECK_HARD_CAP_SEC,
    CHECK_INACTIVITY_SEC,
    ExecutionPlan,
    PlanRun,
    build_execution_plan,
    parse_check_state,
)
from .models import ActionDef, RiskLevel
from .ps_helpers import helpers_for
from .sha256sums import parse_sha256sums_text
from .target_user import TargetUser

USER_TEMP_ID = "user_temp"
SYSTEM_TEMP_ID = "system_temp"


def temp_protection(action: ActionDef, app_dir: Path | None = None) -> tuple[Path | None, str | None]:
    """(the %TEMP% child the action must never delete, refusal i18n key).

    A refusal key means the app's own root IS the temp root, or the root is
    redirected through a junction - there is no single safe child to spare,
    so the action must not run at all."""
    app_dir = app_dir or paths.get_base_dir()
    temp_protect = paths.compute_temp_protected_child(app_dir)
    old_state = Path(paths._raw_temp_dir()) / "PortableFix"
    refusal = "user_temp_blocked_app_is_temp_root"
    if temp_protect is None and paths._has_state(old_state):
        # Reports, backups and undo.ps1 of 1.25 and older (paths._with_old_state).
        temp_protect = paths.compute_temp_protected_child(old_state)
        refusal = "user_temp_blocked_old_state"
    windir_temp_protect = paths.compute_windir_temp_protected_child(app_dir)
    if action.id == USER_TEMP_ID and temp_protect is not None and temp_protect == paths.resolve_temp_root():
        return None, refusal
    if (
        action.id == SYSTEM_TEMP_ID
        and windir_temp_protect is not None
        and windir_temp_protect == paths.resolve_windir_temp_root()
    ):
        return None, "system_temp_blocked_app_is_temp_root"
    return (windir_temp_protect if action.id == SYSTEM_TEMP_ID else temp_protect), None


# The listing is SAFE and reads the system only; a hang there must not
# hold the batch for the default 5 minutes of silence.
ITEMS_LIST_INACTIVITY_SEC = 120
ITEMS_LIST_HARD_CAP_SEC = 600


def list_items(action: ActionDef, target_user: TargetUser | None, holder: list | None = None) -> list | None:
    """Runs the action's items_command (research G05) and returns its items,
    or None when the listing failed (non-zero exit). `holder` receives the
    PlanRun, so a caller on another thread can cancel it."""
    plan = build_execution_plan(action.items_command, dry_run=False, target_user=target_user, harden_backups=False)
    run = PlanRun(plan, inactivity_timeout_sec=ITEMS_LIST_INACTIVITY_SEC, hard_cap_sec=ITEMS_LIST_HARD_CAP_SEC)
    if holder is not None:
        holder.append(run)
    if run.run() != 0:
        return None
    return items_mod.parse_items(run.captured_output)


ALREADY_APPLIED = "already_applied"


def check_plan(action: ActionDef, *, dry_run: bool, target_user: TargetUser | None) -> ExecutionPlan | None:
    """The "already applied?" check a real run starts with (research G09),
    or None: a DRY-RUN previews instead, and most actions have no check."""
    if dry_run or not action.check_command:
        return None
    return build_execution_plan(
        action.check_command, dry_run=False, target_user=target_user, harden_backups=False,
    )


def check_state(action: ActionDef, target_user: TargetUser | None, holder: list | None = None) -> str:
    """APPLIED / NOT_APPLIED / UNKNOWN for one action, for the status chip
    and the snapshot. `holder` receives the PlanRun so it can be cancelled."""
    plan = build_execution_plan(
        action.check_command, dry_run=False, target_user=target_user, harden_backups=False,
    )
    run = PlanRun(plan, inactivity_timeout_sec=CHECK_INACTIVITY_SEC, hard_cap_sec=CHECK_HARD_CAP_SEC)
    if holder is not None:
        holder.append(run)
    if run.run() != 0:
        return "UNKNOWN"
    return parse_check_state(run.captured_output)


SCANNERS_LIB_VARIABLE = "__pfScannersLib"
SCANNER_CACHE_DIR = "ScannerCache"
SCANNERS_LIB_REL = "Modules/m24_scanners/scanners.ps1"
# app_dir -> the verified copy this process made (S6 G4); one per process.
_verified_scanners_lib: dict[str, str] = {}


def _verified_scanners_copy(app_dir: Path) -> str:
    """S6 (G4): an elevated process on a user-writable install must not
    dot-source the stick's scanners.ps1 by path - it can change after the
    load-time check. Its bytes are read once, checked against the signed
    Data/SHA256SUMS, and those same bytes run from a copy in the Windows
    Temp folder, whose files a standard user can neither read nor change.
    Raises OSError when the file does not match."""
    cached = _verified_scanners_lib.get(str(app_dir))
    if cached:
        return cached
    body = signing.installed_body((app_dir / "Data" / "SHA256SUMS").read_bytes())
    expected = parse_sha256sums_text(body.decode("utf-8", "replace")).get(SCANNERS_LIB_REL) if body else None
    data = (app_dir / SCANNERS_LIB_REL).read_bytes()
    if expected is None or hashlib.sha256(data).hexdigest() != expected:
        raise OSError(f"{SCANNERS_LIB_REL} does not match the signed Data/SHA256SUMS - not run as administrator")
    temp_root = paths.resolve_windir_temp_root()
    if temp_root is None:
        raise OSError("the Windows Temp folder was not found")
    fd, copy = tempfile.mkstemp(prefix="PortableFix-scanners-", suffix=".ps1", dir=temp_root)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    atexit.register(_remove_quietly, copy)
    _verified_scanners_lib[str(app_dir)] = copy
    return copy


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def scanner_job_dir(state_dir: Path, run_id: str, action_id: str) -> Path:
    """Where an m24 scanner (research G28) works and leaves its logs\\ -
    under Backups/<run_id>/ like the run's other files, so the handoff ZIP
    finds them (portablefix/handoff.py)."""
    return Path(state_dir) / "Backups" / run_id / "scanners" / action_id


def scanner_variables(action: ActionDef, state_dir: Path, run_id: str, app_dir: Path | None = None) -> dict[str, str]:
    """The folders an m24 scanner command needs, or {} for every other
    action. The cache lives in the state dir, not Vendor/: Vendor/ is
    release-owned - hashed by the integrity check and replaced by updates."""
    scripts = (action.command, action.preview_command or "")
    if not any("$" + SCANNERS_LIB_VARIABLE in s for s in scripts):
        return {}
    app_dir = app_dir or paths.get_base_dir()
    lib = str(app_dir / SCANNERS_LIB_REL)
    if elevation.must_verify_elevated(app_dir):
        lib = _verified_scanners_copy(app_dir)
    return {
        SCANNERS_LIB_VARIABLE: lib,
        "__pfScannerCache": str(Path(state_dir) / SCANNER_CACHE_DIR),
        "__pfJobDir": str(scanner_job_dir(state_dir, run_id, action.id)),
    }


@dataclass
class PreparedRun:
    plan: ExecutionPlan
    ops_state: Path | None = None
    items_file: Path | None = None


def prepare_plan(
    action: ActionDef, *, dry_run: bool, state_dir: Path, run_id: str, target_user: TargetUser | None,
    temp_protect: Path | None = None, item_ids: list[str] | None = None,
) -> PreparedRun:
    """The plan for one run of `action`. A per-item action gets its ids
    written to a fresh file under Backups/<run_id>/items/ first (raises
    items.ItemsError for an invalid id); a real run of an `ops:` action gets
    a fresh state file path."""
    items_file = None
    variables = scanner_variables(action, state_dir, run_id)
    if action.items_command:
        item_ids = items_mod.check_ids(list(item_ids or []))
        items_file = items_mod.write_items_file(items_mod.items_file_path(state_dir, run_id, action.id), item_ids)
    if dry_run and action.preview_command:
        plan = build_execution_plan(
            action.preview_command, dry_run=False, temp_protect=temp_protect, target_user=target_user,
            items_file=items_file, item_ids=item_ids, variables=variables, harden_backups=False,
        )
        return PreparedRun(plan, None, items_file)
    ops_state = None
    if action.ops and not dry_run:
        # A fresh file per run of the action: a second run in the same
        # session must not overwrite the first capture.
        ops_state = ops.state_file_path(state_dir, run_id, action.id)
    plan = build_execution_plan(
        action.command, dry_run, temp_protect=temp_protect, ops_state=ops_state, target_user=target_user,
        items_file=items_file, item_ids=item_ids, variables=variables, cleanup_command=action.cleanup_command,
    )
    return PreparedRun(plan, ops_state, items_file)


def audit_entry(
    module_id: str, action: ActionDef, exit_code: int, output_lines: list[str], *, dry_run: bool, run_id: str,
    elevated: bool, warning_text: str = "", target_user: TargetUser | None = None,
    payloads: list[dict] | None = None, item_ids: list[str] | None = None, decision: str = "",
) -> AuditEntry:
    # warned/warning_text come from the confirmation actually shown and
    # accepted, not re-derived from the risk.
    return make_entry(
        module_id, action.id, action.command, exit_code, "\n".join(output_lines), dry_run, run_id,
        risk=action.risk.value, warned=bool(warning_text), elevated=elevated, warning_text=warning_text,
        decision=decision, items=list(item_ids or []), findings=pfjson.findings(payloads),
        metrics=pfjson.metrics(payloads),
        **(target_user.audit_fields() if target_user is not None else {}),
    )


@dataclass
class UndoOutcome:
    steps: list[str] = field(default_factory=list)
    # One "not reversible" line for undo.ps1's header, or "".
    irreversible: str = ""
    # False: a step holds values read from a file in the state folder, which
    # may be writable without administrator rights, and the run did not print
    # that file's SHA-256 (ops.saved_state_sha256) - undo.ps1 stays unverified.
    verified: bool = True


def _irreversible_text(action: ActionDef, language: str, exit_code: int, problem: str = "") -> str:
    text = f"[{action.risk.value}] {action.label(language)} ({action.id})"
    if problem:
        text += f" - {problem}"
    if exit_code != 0:
        # A failed run may still have changed part of the system, so it is
        # listed too - with its exit code, not hidden.
        text += f" - exit {exit_code}"
    return text


def _user_prelude(step: str, target_user: TargetUser | None) -> str:
    if "$__pfUser" not in step:
        return ""
    # undo.ps1 runs later, maybe as someone else entirely - it must restore
    # the same profile the change went to. Always clear what an earlier
    # step's prelude left in undo.ps1's one shared scope first (review M22):
    # a prelude without a profile or admin protection must not inherit them,
    # and an unknown target falls back to HKCU: as it did at run time.
    prelude = target_user.prelude() if target_user is not None else ""
    return "Remove-Variable __pfUserHive,__pfUserSid,__pfUserProfile,__pfUserAdminProt -EA SilentlyContinue; " + prelude


def undo_outcome(
    action: ActionDef, exit_code: int, *, language: str, target_user: TargetUser | None = None,
    ops_state: Path | None = None, item_ids: list[str] | None = None, payloads: list[dict] | None = None,
) -> UndoOutcome:
    """What a real (not DRY-RUN) run of `action` adds to undo.ps1."""
    if action.ops:
        # Research G10: generated from the state the command captured - also
        # after a failure, since the ops applied before it are in the capture.
        try:
            saved = ops.saved_state_sha256(payloads)
            step = ops.undo_step(action.id, action.ops, ops_state, saved)
        except ops.OpsStateError as exc:
            return UndoOutcome(irreversible=_irreversible_text(action, language, exit_code, str(exc)))
        if step is not None:
            return UndoOutcome(steps=[step], verified=saved is not None)
        if exit_code != 0:
            # Refused before capturing anything - so nothing changed.
            return UndoOutcome()
        return UndoOutcome(irreversible=_irreversible_text(
            action, language, exit_code, "the state file with the previous values is missing",
        ))
    if action.items_command:
        # Research G05: one step per item the command reported as changed.
        if action.undo_command:
            records = items_mod.undo_records(payloads, item_ids or [])
            prelude = _user_prelude(action.undo_command, target_user) + helpers_for(action.undo_command)
            steps = [
                items_mod.undo_step(action.id, action.undo_command, item_id, prior, user_prelude=prelude)
                for item_id, prior in records
            ]
            if steps:
                return UndoOutcome(steps=steps)
            if exit_code == 0:
                # Nothing reported as changed: nothing to put back.
                return UndoOutcome()
            return UndoOutcome(irreversible=_irreversible_text(
                action, language, exit_code, "no item reported what it changed",
            ))
        if action.risk == RiskLevel.SAFE:
            return UndoOutcome()
        return UndoOutcome(irreversible=_irreversible_text(
            action, language, exit_code, "items: " + ", ".join(item_ids or []),
        ))
    if action.undo_command:
        if exit_code != 0:
            # A failed, cancelled or timed-out run may have changed part of
            # the system, and its undo step is not known to be safe on a
            # partial change - so it is listed, with its exit code, not added.
            return UndoOutcome(irreversible=_irreversible_text(
                action, language, exit_code, "failed, so its undo step was not added",
            ))
        return UndoOutcome(steps=[
            _user_prelude(action.undo_command, target_user) + helpers_for(action.undo_command) + action.undo_command,
        ])
    if action.risk != RiskLevel.SAFE:
        return UndoOutcome(irreversible=_irreversible_text(action, language, exit_code))
    return UndoOutcome()

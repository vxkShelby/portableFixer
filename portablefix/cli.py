"""Headless batch run (research G21):

    PortableFix.exe --preset <name|file.json> [--live] [--out DIR]
                    [--accept-risk MODERATE|DESTRUCTIVE] [--job-client X]
                    [--language sk|en]
    PortableFix.exe --export-preset <name> <file.json>
    PortableFix.exe --visits [--csv FILE] [--html FILE] [--since YYYY-MM-DD]
    PortableFix.exe --purge-client-data [--older-than DAYS] [--pc NAME] [--yes]
    PortableFix.exe --list-actions [--language sk|en]
    PortableFix.exe --symptom "<text>" [--language sk|en]
    PortableFix.exe --help

--list-actions prints every action of the catalog: id, risk, module, name.
--symptom prints what the "What is not working?" box would suggest for a
complaint or an error code: the closest problems, their SAFE diagnostics and
the fixes with their risk. Both run nothing, so they also work while the
window is open (not during an update: the catalog is being replaced).

--json, with any of the above but --help, prints one JSON object at the end
instead of text - also when the run is refused because the window is open or
an update is being installed: "exit_code", "messages" (the text lines) and,
by command,
"actions" (--list-actions), "symptoms" (--symptom) or "run_id", "dry_run",
"results", "findings" and "report" (--preset).

--visits lists every past run of every PC on the stick (from Reports/*.json):
date, computer, technician, customer, actions, failures, work time. It writes
Reports/visits.csv (';' separated, UTF-8 with BOM, opens in Excel) and
Reports/visits.html, or only the file(s) named by --csv / --html; masked like
the report when "Redact for the client" is on. It runs nothing, so it also
works while the window is open.

--purge-client-data lists what the stick keeps about client PCs (reports,
audit logs, registry hive and other backups, the m18 user-file backups and
plain-text Wi-Fi/OEM keys - see retention.py), optionally only runs older
than DAYS and/or of computer NAME, with sizes. It deletes nothing unless
--yes is given.

DRY-RUN unless --live. A live run refuses up front when the preset holds an
action above --accept-risk (none given: SAFE only; MODERATE also covers
REQUIRES_REBOOT), or a pre-flight blocker.
--preset takes a built-in name first, then a saved one; a value is a file only
when it ends in .json or contains \\ or /.
Every action goes through portablefix/action_service.py like in the window,
so the audit log, undo.ps1 and the report are the same files.

Exit codes follow Tron's convention: 0 OK, 1 error (an action failed or the
run was refused), 2 warning (something was skipped, no problem matches the
--symptom text, part of the catalog did not load, or a diagnostic found
a problem - an Attention/Critical finding, research G02), 3 unsupported OS,
4 a restart is pending (a live run refused by the pre-flight check, or a
successful action that needs one), 5 running from %TEMP%.

The exe is a windowed app: from cmd use `start /wait "" PortableFix.exe ...`
and from PowerShell `(Start-Process PortableFix.exe -Wait -PassThru).ExitCode`,
or the prompt returns before the run ends and the exit code is lost.

A live run with a DESTRUCTIVE action saves the registry hives right before
the first one (research G24) - the backup the window's review screen offers;
unattended there is no one to ask, so it is always taken, and when it fails
the DESTRUCTIVE actions are skipped (exit 2), like after a failed restore point.

A preset file is {"name": "...", "actions": [ids], "items": {id: [item ids]}};
"items" picks the items of per-item actions (research G05) - such an action
without them is skipped, never run on everything.
"""

import argparse
import json
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import (
    action_service, diagnostics, health, hive_backup, intake, paths, preflight, report, restore_point, retention,
    snapshot, symptoms, undo, visits,
)
from . import items as items_mod
from .audit_log import append_entry, make_entry
from .executor import PlanRun
from .models import ActionDef, ModuleDef, RiskLevel
from .module_engine import load_catalog
from .settings import PRESETS, Settings, load_settings

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_WARNING = 2
EXIT_UNSUPPORTED_OS = 3
EXIT_REBOOT_PENDING = 4
EXIT_FROM_TEMP = 5

CLI_SWITCHES = ("--preset", "--export-preset", "--visits", "--purge-client-data", "--list-actions", "--symptom", "--help", "-h")
# What --accept-risk allows; REQUIRES_REBOOT counts as MODERATE.
_RISK_RANK = {RiskLevel.SAFE: 0, RiskLevel.MODERATE: 1, RiskLevel.REQUIRES_REBOOT: 1, RiskLevel.DESTRUCTIVE: 2}
_MAX_PRESET_ACTIONS = 500


def wants_cli(argv: list[str]) -> bool:
    """True when the command line asks for the headless run, not the window."""
    return any(arg == s or arg.startswith(s + "=") for arg in argv[1:] for s in CLI_SWITCHES)


class CliError(Exception):
    """A refused command line or preset - exit 1 with this message."""


class _Parser(argparse.ArgumentParser):
    # argparse exits with 2 on a bad argument, which is "warning" here.
    def error(self, message):
        raise CliError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="PortableFix", add_help=False)
    parser.add_argument("--preset")
    parser.add_argument("--export-preset", nargs=2, metavar=("NAME", "FILE"))
    parser.add_argument("--visits", action="store_true")
    parser.add_argument("--csv")
    parser.add_argument("--html")
    parser.add_argument("--since")
    parser.add_argument("--purge-client-data", action="store_true")
    parser.add_argument("--older-than", type=int, metavar="DAYS")
    parser.add_argument("--pc")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--list-actions", action="store_true")
    parser.add_argument("--symptom", metavar="TEXT")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--out")
    parser.add_argument("--accept-risk", choices=("MODERATE", "DESTRUCTIVE"))
    parser.add_argument("--job-client", default="")
    parser.add_argument("--language", choices=("sk", "en"))
    return parser


@dataclass
class Preset:
    name: str
    action_ids: list[str]
    items: dict[str, list[str]] = field(default_factory=dict)


def _clean_ids(raw, what: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(i, str) and i for i in raw):
        raise CliError(f"{what} must be a list of ids")
    if len(raw) > _MAX_PRESET_ACTIONS:
        raise CliError(f"{what}: at most {_MAX_PRESET_ACTIONS}")
    return list(dict.fromkeys(raw))


def load_preset(value: str, settings: Settings) -> Preset:
    """A built-in preset, one of the technician's saved presets, or a JSON
    file. Names first: a file called quick_clean in the current folder must
    not replace the built-in preset."""
    if value in PRESETS:
        return Preset(value, list(PRESETS[value]))
    if value in settings.custom_presets:
        return Preset(value, list(settings.custom_presets[value]))
    if value.lower().endswith(".json") or "/" in value or "\\" in value:
        path = Path(value)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CliError(f"cannot read preset file {value}: {exc}") from exc
        if not isinstance(raw, dict):
            raise CliError(f"{value}: a preset file is a JSON object")
        items_raw = raw.get("items") or {}
        if not isinstance(items_raw, dict):
            raise CliError(f"{value}: \"items\" must map action ids to item ids")
        try:
            chosen = {aid: items_mod.check_ids(ids) for aid, ids in items_raw.items()}
        except items_mod.ItemsError as exc:
            raise CliError(f"{value}: {exc}") from exc
        name = raw.get("name") if isinstance(raw.get("name"), str) else path.stem
        return Preset(name, _clean_ids(raw.get("actions"), f"{value}: \"actions\""), chosen)
    known = ", ".join(list(PRESETS) + list(settings.custom_presets))
    raise CliError(f"unknown preset {value!r} (known: {known})")


def export_preset(name: str, dest: Path, settings: Settings) -> Path:
    preset = load_preset(name, settings)
    dest.write_text(json.dumps({"name": preset.name, "actions": preset.action_ids, "items": preset.items},
                               indent=2, ensure_ascii=False), encoding="utf-8")
    return dest


def _unsupported_os() -> bool:
    if sys.platform != "win32":
        return True
    return sys.getwindowsversion().major < 10


def _running_from_temp(app_dir: Path) -> bool:
    # The same test the temp cleanup protects itself with: a %TEMP% child
    # holding the app exists exactly when the app lives inside %TEMP%.
    return paths.compute_temp_protected_child(app_dir) is not None


@dataclass
class Deps:
    """What the run touches outside PowerShell - replaced in the tests."""
    unsupported_os: object = _unsupported_os
    running_from_temp: object = _running_from_temp
    is_admin: object = None
    target_user: object = None
    probes: object = None
    create_restore_point: object = restore_point.create_restore_point
    save_hives: object = hive_backup.save_hives
    take_snapshot: object = None
    out: object = None
    # What --json prints besides the exit code and the text lines.
    result: dict = field(default_factory=dict)
    # Set by main.py when the run must not start: the reason, and whether
    # the two queries that run nothing may go ahead anyway (window open).
    refusal: str = ""
    queries_allowed: bool = False


class _Run:
    def __init__(self, args, preset: Preset, modules: list[ModuleDef], state_dir: Path, settings: Settings,
                 language: str, deps: Deps, storage_fallback: bool):
        self.args, self.preset, self.modules, self.state_dir = args, preset, modules, state_dir
        self.settings, self.language, self.deps = settings, language, deps
        self.storage_fallback = storage_fallback
        self.dry_run = not args.live
        self.run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
        self.admin = bool(deps.is_admin())
        self.target = deps.target_user()
        self.undo_steps: list[str] = []
        self.undo_verified = True
        self.undo_lost = False
        self.irreversible: list[str] = []
        self.hive_backups: list[Path] = []
        self.checks: dict[str, str] = {}
        self.findings: dict[str, dict] = {}
        self.selected: dict[str, list[str]] = {}
        self.results: list[dict] = []
        deps.result.update(run_id=self.run_id, dry_run=self.dry_run, results=self.results)
        self.failed = False
        self.warned = False
        self.reboot_pending = False
        self.last_skipped = False
        self._actions = {a.id: (m, a) for m in modules for a in m.actions}

    def say(self, line: str) -> None:
        self.deps.out(line)

    def find(self, action_id: str) -> tuple[ModuleDef, ActionDef]:
        return self._actions[action_id]

    def log_system(self, action_id: str, exit_code, output: str, **fields) -> bool:
        entry = make_entry(
            "_system", action_id, fields.pop("command", ""), exit_code, output, self.dry_run, self.run_id,
            elevated=self.admin, **{**self.target.audit_fields(), **fields},
        )
        return self._append(entry)

    def _append(self, entry) -> bool:
        try:
            append_entry(self.state_dir, self.run_id, entry)
        except OSError:
            self.say("[PortableFix] Could not write the audit log.")
            self.failed = True
            return False
        return True

    def write_undo(self) -> bool:
        try:
            undo.create_undo_script(
                self.state_dir, self.run_id, steps=list(reversed(self.undo_steps)), irreversible=self.irreversible,
                hive_backups=self.hive_backups, verified=self.undo_verified,
            )
        except (OSError, ValueError):
            self.say("[PortableFix] Could not write undo.ps1.")
            self.failed = self.undo_lost = True
        return not self.undo_lost

    def skip_without_undo(self, module: ModuleDef, action: ActionDef, queue: list[str]) -> list[str]:
        """Without undo.ps1 nothing more may change the system."""
        why = "Headless run: undo.ps1 could not be written, so the remaining actions that change the system were skipped."
        self.log_system("undo_decision", 0, why, subject=f"{module.module_id}/{action.id}", decision="skip")
        self.say(f"[PortableFix] {why}")
        self.warned = True
        return [aid for aid in queue if not preflight.needs_restore_point(*self.find(aid))]

    # --- before the batch ---

    def plan_queue(self) -> list[str]:
        unknown = [aid for aid in self.preset.action_ids if aid not in self._actions]
        if unknown:
            raise CliError("not in the catalog: " + ", ".join(unknown))
        queue = list(self.preset.action_ids)
        restarting = [aid for aid in queue if self.find(aid)[1].restarts_pc]
        if restarting:
            # Unattended, a restart would cut off the report and undo.ps1
            # the window writes first - and whoever started the run.
            raise CliError("restarts Windows, not run headless: " + ", ".join(restarting))
        if not self.dry_run:
            limit = _RISK_RANK[RiskLevel(self.args.accept_risk)] if self.args.accept_risk else 0
            over = [aid for aid in queue if _RISK_RANK[self.find(aid)[1].risk] > limit]
            if over:
                raise CliError(
                    "above the accepted risk (--accept-risk " + (self.args.accept_risk or "not given, SAFE only") + "): "
                    + ", ".join(f"{aid} [{self.find(aid)[1].risk.value}]" for aid in over)
                )
        return queue

    def choose_items(self, queue: list[str]) -> list[str]:
        """Per-item actions (G05): the preset's ids, limited to what the
        listing shows now. Nothing left to work on: skipped, with a warning."""
        result = []
        for aid in queue:
            action = self.find(aid)[1]
            if not action.items_command:
                result.append(aid)
                continue
            wanted = self.preset.items.get(aid, [])
            if not wanted:
                self.say(f"[PortableFix] {aid}: the preset picks no items - skipped.")
                self.warned = True
                continue
            listed = action_service.list_items(action, self.target)
            if listed is None:
                self.say(f"[PortableFix] {aid}: the item list could not be read - skipped.")
                self.warned = True
                continue
            present = {item.id for item in listed}
            gone = [i for i in wanted if i not in present]
            if gone:
                self.say(f"[PortableFix] {aid}: not listed any more, skipped: {', '.join(gone)}")
                self.warned = True
            chosen = [i for i in wanted if i in present]
            if not chosen:
                continue
            self.selected[aid] = chosen
            result.append(aid)
        return result

    def run_preflight(self, queue: list[str]) -> int | None:
        """An exit code when a blocker refuses the batch, else None."""
        if self.dry_run:
            return None
        result = preflight.run_preflight(preflight.profile_for([self.find(aid) for aid in queue]), self.deps.probes())
        logged = self.log_system("preflight", 1 if result.blockers else 0, result.summary())
        for issue in result.issues:
            self.say(f"[PortableFix] Pre-flight {issue.severity}: {issue.text(self.language)}")
        if result.warnings:
            self.warned = True
        if not result.blockers:
            # A real run that leaves no record must not start.
            return None if logged else EXIT_ERROR
        if any(issue.code == "pending_reboot" for issue in result.blockers):
            return EXIT_REBOOT_PENDING
        return EXIT_ERROR

    # --- the batch ---

    def take_restore_point(self, module: ModuleDef, action: ActionDef, queue: list[str]) -> list[str]:
        """The one restore point before the first system change. Unattended,
        a failure cannot be asked about: the actions it guarded are skipped."""
        if not self.write_undo():
            return self.skip_without_undo(module, action, queue)
        success, detail = result = self.deps.create_restore_point(f"PortableFix {self.run_id}")
        info = getattr(result, "info", {}) or {}
        sequence = info.get("sequence_number") if success else None
        output = f"System Restore Point created (#{sequence})." if sequence is not None else (
            "System Restore Point created." if success else f"System Restore Point creation failed: {detail}".rstrip(": ")
        )
        subject = f"{module.module_id}/{action.id}"
        self.log_system(
            "restore_point", 0 if success else 1, output,
            command=f"Checkpoint-Computer -Description 'PortableFix {self.run_id}'", subject=subject,
            restore_point_sequence=sequence, restore_point_created=info.get("creation_time", "") if success else "",
        )
        self.say(f"[PortableFix] {output}")
        if success:
            return queue
        self.log_system(
            "restore_point_decision", 0,
            "Headless run: no restore point, so the actions that needed one were skipped.",
            subject=subject, decision="skip",
        )
        self.warned = True
        return [aid for aid in queue if not preflight.needs_restore_point(*self.find(aid))]

    def take_hive_backup(self, module: ModuleDef, action: ActionDef, queue: list[str]) -> list[str]:
        """The registry hive backup right before the first DESTRUCTIVE action
        (G24), as the window does after its review. A failure cannot be asked
        about: the DESTRUCTIVE actions it guarded are skipped."""
        dest = hive_backup.backup_dir(self.state_dir, self.run_id)
        self.say(f"[PortableFix] Saving the registry hives to {dest} ...")
        result = self.deps.save_hives(dest)
        subject = f"{module.module_id}/{action.id}"
        if result.success:
            output = f"Registry hive backup saved: {dest} ({', '.join(h + hive_backup.HIVE_FILE_SUFFIX for h in hive_backup.HIVES)})."
        else:
            output = f"Registry hive backup failed: {result.detail}" if result.detail else "Registry hive backup failed."
        self.log_system("hive_backup", 0 if result.success else 1, output,
                        command=hive_backup.command_text(dest), subject=subject)
        self.say(f"[PortableFix] {output}")
        if result.success:
            self.hive_backups.append(Path(dest))
            return queue if self.write_undo() else self.skip_without_undo(module, action, queue)
        self.log_system(
            "hive_backup_decision", 0,
            "Headless run: no registry hive backup, so the DESTRUCTIVE actions were skipped.",
            subject=subject, decision="skip",
        )
        self.warned = True
        return [aid for aid in queue if self.find(aid)[1].risk != RiskLevel.DESTRUCTIVE]

    def run_action(self, module: ModuleDef, action: ActionDef) -> int | None:
        """Runs one action; its exit code, or None when it was refused."""
        temp_protect, refusal = action_service.temp_protection(action)
        if refusal:
            self.say(f"[PortableFix] {action.id}: refused - the app's own folder is the temp folder.")
            self.failed = True
            return None
        item_ids = self.selected.get(action.id) if action.items_command else None
        try:
            prepared = action_service.prepare_plan(
                action, dry_run=self.dry_run, state_dir=self.state_dir, run_id=self.run_id,
                target_user=self.target, temp_protect=temp_protect, item_ids=item_ids,
            )
        except (OSError, items_mod.ItemsError) as exc:
            self.say(f"[PortableFix] {action.id}: could not prepare the run: {exc}")
            self.failed = True
            return None
        run = PlanRun(
            prepared.plan, inactivity_timeout_sec=action.inactivity_timeout_sec, hard_cap_sec=action.hard_cap_sec,
            check_plan=action_service.check_plan(action, dry_run=self.dry_run, target_user=self.target),
        )
        started = time.monotonic()
        try:
            code = run.run(self.say)
        except BaseException:
            run.cancel()  # Ctrl+C: never leave the PowerShell child running
            raise
        self.last_skipped = run.skipped_applied
        duration = time.monotonic() - started
        entry = action_service.audit_entry(
            module.module_id, action, code, run.captured_output, dry_run=self.dry_run, run_id=self.run_id,
            elevated=self.admin, target_user=self.target, payloads=run.pfjson, item_ids=item_ids,
            decision=action_service.ALREADY_APPLIED if run.skipped_applied else "",
        )
        entry.command = prepared.plan.display_command
        entry.duration_sec = round(duration, 2)
        self._append(entry)
        for finding in entry.findings:
            self.findings.pop(finding["id"], None)
            self.findings[finding["id"]] = finding
            self.say(f"[PortableFix] Finding {finding['id']}: {finding['severity']} - {finding['msg_en']}")
        if run.check_state and code == 0:
            self.checks[action.id] = run.check_state
        if not self.dry_run and not run.skipped_applied:
            outcome = action_service.undo_outcome(
                action, code, language=self.language, target_user=self.target, ops_state=prepared.ops_state,
                item_ids=item_ids, payloads=run.pfjson,
            )
            if outcome.steps or outcome.irreversible:
                self.undo_steps.extend(outcome.steps)
                self.undo_verified = self.undo_verified and outcome.verified
                if outcome.irreversible:
                    self.irreversible.append(outcome.irreversible)
                self.write_undo()
        status = "already applied - skipped" if run.skipped_applied else ("OK" if code == 0 else f"FAILED (exit {code})")
        self.say(f"[PortableFix] {action.id}: {status}")
        self.results.append({"id": action.id, "exit_code": code, "already_applied": run.skipped_applied})
        return code

    def execute(self) -> int:
        queue = self.choose_items(self.plan_queue())
        refused = self.run_preflight(queue)
        if refused is not None:
            self.say("[PortableFix] Refused by the pre-flight check - nothing was run.")
            return refused
        started = time.monotonic()
        snapshot_before = self.deps.take_snapshot()
        restore_point_done = hive_backup_done = False
        while queue:
            aid = queue.pop(0)
            module, action = self.find(aid)
            if self.undo_lost and preflight.needs_restore_point(module, action):
                queue = self.skip_without_undo(module, action, queue)
                continue
            if not self.dry_run and not restore_point_done and preflight.needs_restore_point(module, action):
                restore_point_done = True
                remaining = self.take_restore_point(module, action, [aid] + queue)
                queue = remaining[1:] if remaining[:1] == [aid] else remaining
                if remaining[:1] != [aid]:
                    continue
            if not self.dry_run and not hive_backup_done and action.risk == RiskLevel.DESTRUCTIVE:
                # After the restore point, so it holds the state this action changes.
                hive_backup_done = True
                remaining = self.take_hive_backup(module, action, [aid] + queue)
                queue = remaining[1:] if remaining[:1] == [aid] else remaining
                if remaining[:1] != [aid]:
                    continue
            self.say(f"[PortableFix] {aid} ...")
            code = self.run_action(module, action)
            if code is None:
                continue
            if code != 0:
                self.failed = True
            elif not self.dry_run and not self.last_skipped and (action.restart_before_next or action.risk == RiskLevel.REQUIRES_REBOOT):
                self.reboot_pending = True
                if action.restart_before_next and queue:
                    # Research G03: the rest must not run before the restart.
                    self.log_system(
                        "restart_pending", 0,
                        f"Headless run stopped for a restart after {aid}; not run: {', '.join(queue)}.",
                    )
                    self.say(f"[PortableFix] Restart needed after {aid} - not run: {', '.join(queue)}")
                    self.warned = True
                    break
        self.log_system(intake.BATCH_DURATION_EVENT, 0, intake.batch_duration_output(time.monotonic() - started))
        self.deps.result["findings"] = list(self.findings.values())
        snapshot_after = self.deps.take_snapshot(checks=self.checks)
        try:
            html_path, _ = report.generate_report(
                self.state_dir, self.run_id, self.modules, self.language, snapshot_before, snapshot_after,
                job={"technician": self.settings.technician_name, "client": self.args.job_client[:120], "note": ""},
                storage_fallback=self.storage_fallback, redact=self.settings.redact_for_client,
                branding=self.settings.branding_info(),
            )
            self.say(f"[PortableFix] Report: {html_path}")
            self.deps.result["report"] = str(html_path)
        except OSError as exc:
            self.say(f"[PortableFix] Could not write the report: {exc}")
            self.failed = True
        if self.failed:
            return EXIT_ERROR
        if self.reboot_pending:
            return EXIT_REBOOT_PENDING
        # A problem a diagnostic found (latest state per finding) is what an
        # RMM that ran the preset wants to hear about.
        return EXIT_WARNING if self.warned or health.problems(self.findings) else EXIT_OK


def export_visits(args, state_dir: Path, settings: Settings, out) -> int:
    """--visits: the visits log of every PC on the stick (see visits.py)."""
    try:
        since = datetime.strptime(args.since, "%Y-%m-%d").date() if args.since else None
    except ValueError as exc:
        raise CliError(f"--since: {exc}") from exc
    rows = visits.collect_visits(state_dir / "Reports", since, redact=settings.redact_for_client)
    language = args.language or settings.language
    # Neither file named: both, next to the reports.
    csv_path, html_path = args.csv, args.html
    if not csv_path and not html_path:
        csv_path, html_path = state_dir / "Reports" / "visits.csv", state_dir / "Reports" / "visits.html"
    if csv_path:
        out(f"[PortableFix] Visits ({len(rows)}): {visits.write_csv(rows, Path(csv_path), language)}")
    if html_path:
        out(f"[PortableFix] Visits ({len(rows)}): {visits.write_html(rows, Path(html_path), language)}")
    return EXIT_OK


def list_actions(modules: list[ModuleDef], language: str, deps: Deps) -> int:
    """--list-actions: the catalog, one action per line."""
    deps.result["actions"] = [
        {"id": a.id, "module": m.module_id, "risk": a.risk.value, "label": a.label(language),
         "description": a.description(language), "picks_items": bool(a.items_command)}
        for m in modules for a in m.actions
    ]
    for entry in deps.result["actions"]:
        deps.out(f"{entry['id']} [{entry['risk']}] {entry['module']} - {entry['label']}")
    return EXIT_OK


def suggest_symptoms(text: str, modules: list[ModuleDef], assets_dir: Path, language: str, deps: Deps) -> int:
    """--symptom: the window's suggestions for a complaint; runs nothing."""
    actions = {a.id: a for m in modules for a in m.actions}
    table, errors = symptoms.load(Path(assets_dir) / "Modules" / symptoms.SYMPTOMS_FILE, actions)
    for error in errors:
        deps.out(f"[PortableFix] {error}")
    found = deps.result["symptoms"] = [
        {**symptoms.plan(match.symptom, actions, language), "score": match.score, "matched": list(match.matched_words)}
        for match in symptoms.suggest(table, text)
    ]
    for entry in found:
        deps.out(f"{entry['title']} ({entry['symptom']})")
        deps.out(f"  {entry['why']}")
        for kind, key in (("diagnostic", "diagnostics"), ("fix", "fixes")):
            for action in entry[key]:
                deps.out(f"  {kind}: {action['id']} [{action['risk']}] {action['label']}")
    if not found:
        deps.out("[PortableFix] No known problem matches this text.")
    return EXIT_WARNING if errors or not found else EXIT_OK


def purge_client_data(args, state_dir: Path, stick_root: Path, out) -> int:
    """--purge-client-data: list (and with --yes delete) client data, see retention.py.
    `stick_root`: the root of the drive the app runs from (m18 writes there)."""
    if args.older_than is not None and args.older_than < 0:
        raise CliError("--older-than: DAYS must be 0 or more")
    if args.pc is not None and not args.pc.strip():
        # An empty variable in a script, not "every PC".
        raise CliError("--pc: NAME must not be empty")
    if retention.bitlocker_unprotected(state_dir):
        out("[PortableFix] WARNING: this drive is not BitLocker-protected - client data on it is readable by anyone who has it.")
    found = retention.find_artefacts(state_dir, stick_root, older_than_days=args.older_than, pc=args.pc)
    for artefact in found:
        out(f"[PortableFix]   {retention.describe(artefact)}")
    total = retention.format_size(sum(a.size for a in found))
    if not args.yes:
        out(f"[PortableFix] DRY-RUN: {len(found)} item(s), {total} would be deleted - add --yes to delete them.")
        return EXIT_OK
    deleted, failed = retention.purge(found)
    for path, error in failed:
        out(f"[PortableFix] Not deleted: {path}: {error}")
    out(f"[PortableFix] Deleted {len(deleted)} of {len(found)} item(s) ({total} listed).")
    return EXIT_ERROR if failed else EXIT_OK


def say(line: str) -> None:
    # A windowed (frozen) exe has no stdout unless the caller redirected it.
    if sys.stdout is not None:
        try:
            print(line, flush=True)
        except (OSError, UnicodeError):
            pass


def run(argv: list[str], *, assets_dir: Path | None = None, deps: Deps | None = None) -> int:
    """The headless run for sys.argv-style `argv`; returns the exit code."""
    deps = deps or Deps()
    out = deps.out = deps.out or say
    # Read from argv, not args: a refused command line is JSON too.
    if "--json" not in argv[1:] or "--help" in argv[1:] or "-h" in argv[1:]:
        return _run_command(argv, assets_dir, deps)
    lines: list[str] = []
    deps.out = lines.append
    code = _run_command(argv, assets_dir, deps)
    deps.out = out
    # ASCII only (\uXXXX): survives any code page the caller decodes with.
    out(json.dumps({"exit_code": code, **deps.result, "messages": lines}, indent=2))
    return code


def forward(argv: list[str], before_start=lambda: None) -> int | None:
    """The same command line through App\\pfx.exe when that engine is chosen
    (rust_engine.chosen): its exit code, or None when nothing was started and run()
    has to do it. before_start(): pfx takes the window's mutex itself, so the
    caller lets go of it there."""
    from . import rust_engine

    base_dir = paths.get_base_dir()
    # pfx's own options, which this program refuses: not a way to another catalog.
    if any(arg.split("=", 1)[0] in ("--root", "--unverified") for arg in argv[1:]):
        return None
    if not rust_engine.chosen(load_settings(paths.resolve_writable_base_dir(base_dir)[0]), base_dir):
        return None
    _use_utf8_when_redirected()
    as_json = "--json" in argv[1:] and "--help" not in argv[1:] and "-h" not in argv[1:]
    said = []

    def relay(line: str) -> None:
        said.append(True)
        say(line)

    try:
        code, errors = rust_engine.run_command_line(base_dir, argv[1:], relay, before_start)
    except rust_engine.EngineUnavailable as exc:
        if not as_json:
            say(f"[PortableFix] The Rust engine cannot be used ({exc}) - the Python engine does it.")
        return None
    # A live --json run says nothing until its end: ended from outside with such a code, it may have changed the PC.
    silent_live = as_json and "--live" in argv[1:]
    if code in rust_engine.NOT_LOADED and not said and not errors and not silent_live:
        if not as_json:
            say(f"[PortableFix] pfx.exe does not start on this PC (exit {code:#x}) - the Python engine does it.")
        return None
    if EXIT_OK <= code <= EXIT_FROM_TEMP and said:
        return code
    # It died, or said nothing (every command says something). Not done again here: part of it may have run.
    line = f"[PortableFix] pfx.exe ended unexpectedly (exit {code:#x}) - what it had started is in Logs. {errors}".rstrip()
    say(json.dumps({"exit_code": EXIT_ERROR, "messages": [line]}, indent=2) if as_json else line)
    return EXIT_ERROR


def _use_utf8_when_redirected() -> None:
    # Redirected to a file or an RMM agent, stdout is the locale code page
    # with strict errors: a line with "→" or a Cyrillic program name then
    # vanished without a trace (say() swallows the UnicodeEncodeError).
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        try:
            tty = sys.stdout.isatty()
        except (OSError, ValueError):
            tty = True
        sys.stdout.reconfigure(errors="replace", **({} if tty else {"encoding": "utf-8"}))


def _run_command(argv: list[str], assets_dir: Path | None, deps: Deps) -> int:
    out = deps.out
    state_dir = None
    _use_utf8_when_redirected()
    try:
        if any(arg in ("--help", "-h") for arg in argv[1:]):
            out(__doc__.strip())
            return EXIT_OK
        args = build_parser().parse_args(argv[1:])
        query = args.list_actions or args.symptom is not None
        # From the parsed line: --purge-client-data is handled before a query.
        runs_nothing = query and not (args.export_preset or args.visits or args.purge_client_data)
        if deps.refusal and not (deps.queries_allowed and runs_nothing):
            out(f"[PortableFix] {deps.refusal}")
            return EXIT_ERROR
        if deps.unsupported_os():
            out("[PortableFix] Windows 10 or later is required.")
            return EXIT_UNSUPPORTED_OS
        assets_dir = assets_dir or paths.get_base_dir()
        if deps.running_from_temp(assets_dir):
            out("[PortableFix] Refusing to run from the temp folder - copy PortableFix elsewhere first.")
            return EXIT_FROM_TEMP
        # Settings (presets, redaction, branding) always come from the app's
        # own Data folder; --out only moves Reports, Logs and Backups.
        state_dir, storage_fallback = paths.resolve_writable_base_dir(assets_dir)
        settings = load_settings(state_dir)
        if args.out:
            state_dir, storage_fallback = Path(args.out), False
            state_dir.mkdir(parents=True, exist_ok=True)
        if args.export_preset:
            name, dest = args.export_preset
            out(f"[PortableFix] Preset saved: {export_preset(name, Path(dest), settings)}")
            return EXIT_OK
        if args.visits:
            return export_visits(args, state_dir, settings, out)
        if args.purge_client_data:
            return purge_client_data(args, state_dir, Path(Path(assets_dir).anchor or assets_dir), out)
        if not query and not args.preset:
            raise CliError("--preset is required")
        preset = None if query else load_preset(args.preset, settings)
        modules, errors = load_catalog(assets_dir, settings.allow_modified_modules)
        for error in errors:
            out(f"[PortableFix] Module not loaded: {error}")
        language = args.language or settings.language
        if query:
            code = (list_actions(modules, language, deps) if args.list_actions
                    else suggest_symptoms(args.symptom, modules, assets_dir, language, deps))
            return EXIT_WARNING if errors else code
        if deps.is_admin is None:
            from .elevation import is_admin
            deps.is_admin = is_admin
        if deps.target_user is None:
            from .target_user import detect
            deps.target_user = detect
        if deps.probes is None:
            deps.probes = lambda: preflight.system_probes(is_admin=deps.is_admin, busy_tasks=lambda: [])
        if deps.take_snapshot is None:
            deps.take_snapshot = lambda checks=None: snapshot.take_snapshot(disk_usage=shutil.disk_usage, checks=checks)
        batch = _Run(args, preset, modules, state_dir, settings, language, deps, storage_fallback)
        out(f"[PortableFix] {'LIVE' if args.live else 'DRY-RUN'} preset {preset.name}, run {batch.run_id}")
        code = batch.execute()
        if errors and code == EXIT_OK:
            code = EXIT_WARNING
        return code
    except CliError as exc:
        out(f"[PortableFix] {exc}")
        return EXIT_ERROR
    except KeyboardInterrupt:
        out("[PortableFix] Interrupted.")
        return EXIT_ERROR
    except OSError as exc:
        out(f"[PortableFix] {exc}")
        return EXIT_ERROR
    except Exception as exc:
        # A bug (a corrupt previous report, a module edge case) escaping here
        # ends in the windowed bootloader's error box - which an unattended
        # RMM run waits on forever. crash.log is the only trace otherwise.
        if state_dir is not None:
            diagnostics.write_crash_log(state_dir, exc)
        out(f"[PortableFix] internal error: {exc!r}")
        return EXIT_ERROR

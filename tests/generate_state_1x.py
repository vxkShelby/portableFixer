"""Writes tests/fixtures/state_1x/: state folders as PortableFix 1.x leaves them,
for the readers of both the Python app and the Rust port. Not shipped.

    python tests/generate_state_1x.py        (Windows, a clone with the tags)

    Modules/    the small catalog everything was made with (hand-written input)
    settings/   settings.json variants: valid_*, edited_* (by hand), damaged_*
    v1.5.0/     written by that tag's code: before undo headers and report schema_version
    v1.23.0/    written by that tag's code: the last release with `ops:` state version 1
    current/    written by the working tree this script was last run in
    damaged/    logs, reports, a pending batch and ops state no reader may trip over

v1.23.0 and current are real `--preset --live` runs (cli.run) of the fixture
catalog; v1.5.0 has no command line, so its functions are called in the order
its main_window.py did. What only the window writes (pending_batch.json, the
job forms, the client copy) goes through the same functions the window calls.

Nothing comes from this PC: clock, host, OS, accounts, disk and memory values
are invented here, the registry, services and tasks are tests/ops_rig.py's
in-memory ones, no restore point or hive is made, and undo hashes go to
undo_sha256.json instead of HKLM. The state is written under C:\\Users\\Public,
because its own path ends up in undo.ps1, and check_private() refuses the
result if a name of this PC is in it. Never run the undo.ps1 files.
"""
import dataclasses
import datetime as datetime_module
import io
import itertools
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "fixtures" / "state_1x"
APP_DIR = Path(r"C:\Users\Public\PortableFix")
HOST = "DIELNA-PC01"
TAGS = ("v1.5.0", "v1.23.0")
# A 1x1 PNG, the technician's logo.
LOGO = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
JOB = {"technician": "Ján Vzorový", "client": "Eva Ukážková", "note": "Pomalý štart, <b>zákazka 0001</b>"}
SETTINGS = {
    "language": "sk", "dry_run": False, "winget_ignored_ids": ["Acme.Editor"],
    "winget_updated_unknown": {"Acme.Player": "2.0"}, "winget_auto_check_minutes": 60,
    "custom_presets": {"Moja sada": ["fx_disk_report", "fx_service_note"]}, "technician_name": JOB["technician"],
    "quiet_mode": True, "redact_for_client": True, "branding_company": "Vzorový servis s.r.o.",
    "branding_company_id": "IČO 00000000", "branding_contact": "servis@example.com", "branding_logo": LOGO,
    "sysinfo_collapsed": True, "first_run_seen": True, "home_mode": False, "theme": "dark", "last_host": HOST,
}
BASIC = ["fx_disk_report", "fx_failing", "fx_service_note", "fx_irreversible"]
STATE = ["fx_ops_user", "fx_ops_machine", "fx_items", "fx_wipe", "fx_needs_restart", "fx_restart_first"]
WAITING = ["fx_check_later", "fx_items_later"]
ITEMS = ["Acme.Updater", "{00000000-0000-0000-0000-000000000001}"]
PICKS = {"fx_items": ITEMS, "fx_items_later": ITEMS[:1]}


# --- the invented PC (runs in one child process per version) ------------------

_REAL = datetime_module.datetime
_CET = datetime_module.timezone(datetime_module.timedelta(hours=1))


class Clock(_REAL):
    """datetime whose now() starts where at() put it and moves 1 s per call;
    "local time" is always UTC+1."""
    _next = None

    @classmethod
    def at(cls, text):
        Clock._next = cls.fromisoformat(text)

    @classmethod
    def now(cls, tz=None):
        Clock._next += datetime_module.timedelta(seconds=1)
        moment = Clock._next.astimezone(tz or _CET)
        return moment if tz else moment.replace(tzinfo=None)

    def astimezone(self, tz=None):
        return super().astimezone(tz or _CET)


def invent_pc() -> None:
    """Before the first portablefix import, which binds these names."""
    datetime_module.datetime = Clock
    socket.gethostname = lambda: HOST
    platform.platform = lambda *a, **k: "Windows-11-10.0.26100-SP0"
    sys.getwindowsversion = lambda: types.SimpleNamespace(
        major=10, minor=0, build=26100, product_type=1, service_pack_major=0)
    numbers = itertools.count(1)
    uuid.uuid4 = lambda: uuid.UUID(int=next(numbers) << 96)
    # Only the QThread wrappers need Qt.
    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QThread = type("QThread", (), {})
    qtcore.Signal = lambda *a, **k: None
    sys.modules["PySide6"] = types.ModuleType("PySide6")
    sys.modules["PySide6.QtCore"] = qtcore


def write_settings(**changes) -> None:
    from portablefix import settings

    known = {f.name for f in dataclasses.fields(settings.Settings)}
    values = {k: v for k, v in {**SETTINGS, **changes}.items() if k in known}
    settings.save_settings(APP_DIR, settings.Settings(**values))


def write_v1_5_0() -> None:
    from portablefix import report, undo
    from portablefix.audit_log import append_entry, make_entry
    from portablefix.module_engine import load_all_modules

    modules, _errors = load_all_modules(APP_DIR / "Modules")
    actions = {a.id: a for m in modules for a in m.actions}
    write_settings()
    outputs = {"fx_disk_report": "Disk: ACME SSD 512GB\nžltý kôň", "fx_failing": "Prístup odmietnutý."}
    for start, run_id, dry_run, ids in (
        ("2026-08-03T08:00:00.123456+00:00", "20260803T080000-00000001", False, [*BASIC, "fx_needs_restart"]),
        ("2026-08-10T08:00:00.123456+00:00", "20260810T080000-00000002", True, ["fx_disk_report"]),
    ):
        Clock.at(start)
        steps = []

        def log(module_id, action_id, command, code, output, **fields):
            append_entry(APP_DIR, run_id, make_entry(
                module_id, action_id, command, code, output, dry_run, run_id, elevated=True, **fields))

        undo.create_undo_script(APP_DIR, run_id, steps=[])
        if not dry_run:
            log("_system", "restore_point", f"Checkpoint-Computer -Description 'PortableFix {run_id}'", 0,
                "System Restore Point created.")
        for action_id in ids:
            action = actions[action_id]
            code = 7 if action_id == "fx_failing" else 0
            output = f"[DRY-RUN] {action.command}" if dry_run else outputs.get(action_id, "ok")
            log("m01_fixture_basic", action_id, action.command, code, output,
                risk=action.risk.value, warned=action.risk.value != "SAFE")
            if action.undo_command and not dry_run:
                steps.append(action.undo_command)
                undo.create_undo_script(APP_DIR, run_id, steps=list(reversed(steps)))
        report.generate_report(APP_DIR, run_id, modules, "sk", {"free_gb": 100.0, "total_gb": 476.0},
                               {"free_gb": 101.5, "total_gb": 476.0})


def write_with_cli(start: str, work: Path) -> None:
    """Two real runs, then the restart the second one stopped for."""
    import ops_rig

    from portablefix import batch_resume, cli, hive_backup, preflight, redaction, report, restore_point, snapshot, undo
    from portablefix import intake
    from portablefix.audit_log import append_entry, make_entry
    from portablefix.target_user import DIFFERENT, SAME, TargetUser

    hashes = {}
    undo._record_sha256 = hashes.__setitem__  # never HKLM (unused before 1.26)
    redaction.local_hostnames = lambda: [HOST]
    redaction.local_profile_names = lambda *a: ["technik", "zakaznik"]
    redaction.local_account_names = lambda: ["technik", "zakaznik"]
    seconds = itertools.count(0, 0.5)
    cli.time = types.SimpleNamespace(monotonic=lambda: float(next(seconds)))

    # ops state version 1 wrote to the process's own HKCU, 2 to the client's hive.
    over_the_shoulder = "hkcu_sid" in ops_rig.Machine.__init__.__code__.co_varnames
    (tech, tech_sid), (client, client_sid) = ops_rig.TECH, ops_rig.OTHER
    target = TargetUser(DIFFERENT, tech_sid, tech, client_sid, client) if over_the_shoulder else (
        TargetUser(SAME, tech_sid, tech, tech_sid, tech))
    machine = ops_rig.Machine(
        work,
        registry={
            r"HKCU\Software\PortableFixFixture": {"Existing": ("DWord", 0), "Removed": ("String", "pôvodná ’hodnota’")},
            r"HKCU\Software\Classes\Existing": {},
            r"HKLM\SOFTWARE\PortableFixFixture": {
                "Bytes": ("Binary", [255, 0]), "List": ("MultiString", ["a", "b"]),
                "Expand": ("ExpandString", r"%TEMP%\old"), "Big": ("QWord", 2**40),
            },
        },
        services={"PFFixtureSvc": (2, True)}, tasks={r"\PortableFixFixture\Task": "Ready"},
        **({"hkcu_sid": client_sid} if over_the_shoulder else {}),
    )

    def on_fake_machine(plan):
        """The plan with the rig's stubs in front of its script."""
        if plan is None or plan.argv is None:
            return plan
        seen = []
        ops_rig.subprocess = types.SimpleNamespace(
            run=lambda argv, **k: seen.append(argv[-1]) or subprocess.CompletedProcess(argv, 0), CREATE_NO_WINDOW=0)
        machine.run(plan.argv[-1])
        return dataclasses.replace(plan, argv=[*plan.argv[:-1], seen[0]])

    class RigRun(cli.PlanRun):
        def __init__(self, plan, *args, check_plan=None, **kwargs):
            super().__init__(on_fake_machine(plan), *args, check_plan=on_fake_machine(check_plan), **kwargs)

    batches = []

    class KeptRun(cli._Run):
        def __init__(self, *args):
            super().__init__(*args)
            batches.append(self)

    cli.PlanRun, cli._Run = RigRun, KeptRun
    free = itertools.count(100 * 2**30, 2**29)

    def take_snapshot(checks=None):
        return snapshot.take_snapshot(
            env={"SystemDrive": "C:"}, platform="win32", checks=checks, clock=lambda: 0.0,
            disk_usage=lambda _drive: types.SimpleNamespace(free=next(free), total=476 * 2**30),
            temp_dirs=(None, None), memory=lambda: (8 * 2**30, 16 * 2**30), recycle_bin=lambda: (5 * 2**20, 3),
            startup_entries=lambda: 4, autostart=lambda: ["Run (user): Acme Updater"],
        )

    def save_hives(dest):
        dest.mkdir(parents=True)
        for hive in hive_backup.HIVES:
            (dest / f"{hive}{hive_backup.HIVE_FILE_SUFFIX}").write_bytes(b"regf (fixture, not a hive)")
        return hive_backup.HiveBackupResult(True, "", dest)

    lines = []

    def run(name, actions, *args):
        preset = work / f"{name}.json"
        preset.write_text(json.dumps({"name": name, "actions": actions, "items": PICKS}), encoding="utf-8")
        cli.run(["PortableFix.exe", "--preset", str(preset), "--job-client", JOB["client"], *args],
                assets_dir=APP_DIR, deps=cli.Deps(
            unsupported_os=lambda: False, running_from_temp=lambda _dir: False, is_admin=lambda: True,
            target_user=lambda: target, probes=preflight.Probes, take_snapshot=take_snapshot, save_hives=save_hives,
            create_restore_point=lambda _description: restore_point.RestorePointResult(
                True, "", {"sequence_number": 42, "creation_time": "20260101000000.000000-000"}),
            out=lines.append,
        ))
        return batches[-1]

    write_settings(redact_for_client=False)
    Clock.at(f"{start}T08:00:00.123456+00:00")
    run("basic", BASIC)
    Clock.at(f"{start}T09:00:00.123456+00:00")
    batch = run("full", BASIC + STATE + WAITING, "--live", "--accept-risk", "DESTRUCTIVE")
    problems = [line for line in lines if re.search("not loaded|internal error|Refus|Could not|FAILED \\((?!exit 7)", line)]
    if problems or len(batches) != 2 or not any("not run: " + ", ".join(WAITING) in line for line in lines):
        raise SystemExit("\n".join(["the runs did not go as planned:", *lines]))

    # What the window adds: the job forms, the timer, the report again (with
    # the client copy) and the batch waiting for the restart.
    for kind, output, decision in (
        (intake.INTAKE_EVENT, intake.form_to_output(intake.IntakeForm(
            problem="Notebook sa nezapne", condition="Škrabanec na veku", condition_flags=["scratches"],
            accessories="nabíjačka", backup="waiver", password_handling="given_by_client")), ""),
        (intake.WORK_TIMER_EVENT, "Manual work timer started.", intake.TIMER_START),
        (intake.WORK_TIMER_EVENT, "Manual work timer stopped.", intake.TIMER_STOP),
        (intake.OUTTAKE_EVENT, intake.form_to_output(intake.OuttakeForm(
            checks={"wifi": "pass", "camera": "na"}, handed_to=JOB["client"], handed_at="2026-01-01 12:00")), ""),
    ):
        append_entry(APP_DIR, batch.run_id, make_entry(
            "_system", kind, "", 0, output, False, batch.run_id, elevated=True, decision=decision,
            **target.audit_fields()))
    write_settings()
    report.generate_report(
        APP_DIR, batch.run_id, batch.modules, "sk", take_snapshot(), take_snapshot(checks=batch.checks), job=JOB,
        redact=True, branding=batch.settings.branding_info())
    batch_resume.save_pending(APP_DIR, batch_resume.PendingBatch(
        run_id=batch.run_id, action_ids=WAITING, restart_after="fx_restart_first", job=JOB,
        undo_steps=batch.undo_steps, irreversible=batch.irreversible,
        hive_backups=batch_resume.saved_hive_paths(APP_DIR, batch.hive_backups), items={"fx_items_later": PICKS["fx_items_later"]},
        snapshot_before=take_snapshot()))
    if hashes:
        (APP_DIR / "undo_sha256.json").write_text(json.dumps(hashes, indent=2), encoding="utf-8")


def child(version: str, code_dir: str, work: str) -> None:
    # The version's own portablefix and ops_rig, not the working tree's.
    sys.path[:0] = [code_dir, str(Path(code_dir) / "tests")]
    invent_pc()
    if version == "v1.5.0":
        write_v1_5_0()
    else:
        write_with_cli("2026-11-02" if version == "v1.23.0" else "2026-12-07", Path(work))


# --- variants made from those files -------------------------------------------

def write_settings_variants(folder: Path) -> None:
    sys.path.insert(0, str(ROOT))
    from portablefix.settings import Settings, save_settings, settings_path

    folder.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        for name, settings in (("valid_defaults", Settings()), ("valid_full", Settings(**SETTINGS))):
            save_settings(Path(tmp), settings)
            shutil.copy(settings_path(Path(tmp)), folder / f"{name}.json")
    full = (folder / "valid_full.json").read_bytes()
    text = full.decode("utf-8")
    edited = {
        "wrong_types": {**SETTINGS, "dry_run": "false", "quiet_mode": "false", "redact_for_client": 1,
                        "allow_modified_modules": "true", "winget_ignored_ids": ["Acme.Editor", 7, None],
                        "winget_updated_unknown": {"Acme.Player": 2}, "winget_auto_check_minutes": True,
                        "custom_presets": {"ok": ["a", 1], "empty": [], "text": "a", " ": ["a"]},
                        "technician_name": None, "theme": "DARK", "last_host": 5, "branding_company": {}},
        "out_of_range": {**SETTINGS, "language": "de", "winget_auto_check_minutes": -5,
                         "technician_name": "  " + "x" * 80, "branding_logo": "bm90IGFuIGltYWdl",
                         "custom_presets": {**{f"p{i}": ["a"] for i in range(25)}, "n" * 41: ["a"]}},
        "unknown_and_missing_keys": {"dry_run": False, "future_key": {"a": [1]}},
        "float_minutes": {**SETTINGS, "winget_auto_check_minutes": 60.0},
        "big_minutes": {**SETTINGS, "winget_auto_check_minutes": 2**70},
        # json.dumps writes these as NaN and \ud800: Python's reader takes both.
        "nan": {**SETTINGS, "winget_auto_check_minutes": float("nan")},
        "lone_surrogate": {**SETTINGS, "technician_name": "J\ud800n"},
    }
    for name, value in edited.items():
        (folder / f"edited_{name}.json").write_text(json.dumps(value, indent=2), encoding="utf-8")
    (folder / "edited_duplicate_key.json").write_text(
        text.replace('"dry_run": false', '"dry_run": true,\n  "dry_run": false'), encoding="utf-8")
    for name, data in {
        "empty": b"", "cut_short": full[:len(full) // 2], "nul_bytes": bytes(len(full)),
        "utf8_bom": b"\xef\xbb\xbf" + full, "utf16": text.encode("utf-16"),
        "cp1250": json.dumps(SETTINGS, ensure_ascii=False).encode("cp1250"),
        "trailing_comma": text.rstrip().rstrip("}").rstrip().encode() + b",\n}", "list": b"[]", "null": b"null",
    }.items():
        (folder / f"damaged_{name}.json").write_bytes(data)


def write_damaged(source: Path, folder: Path) -> None:
    """Half-written and foreign files, cut from `source`'s good ones."""
    log = max((source / "Logs").glob("*.jsonl"))
    run_id = log.stem
    lines = log.read_bytes().splitlines(keepends=True)
    (folder / "Logs").mkdir(parents=True)
    (folder / "Logs" / log.name).write_bytes(b"".join([
        lines[0], b"\r\n", b'{"module_id": "m01_fixture_basic", "action_id": "fx_disk_report"}\r\n', b"[]\r\n",
        '{"output": "Prístup"}\r\n'.encode("cp1250"), lines[1], lines[2][:len(lines[2]) // 2],
    ]))
    (folder / "Reports").mkdir()
    good = (source / "Reports" / f"{HOST}_{run_id}.json").read_bytes()
    for number, data in enumerate((good[:len(good) // 2], b"[]", b'{"actions": null}', b'{"actions": [1, {}]}'), 1):
        (folder / "Reports" / f"{HOST}_20260101T00000{number}-0000000{number}.json").write_bytes(data)
    (folder / "Data").mkdir()
    pending = (source / "Data" / "pending_batch.json").read_bytes()
    (folder / "Data" / "pending_batch.json").write_bytes(pending[:len(pending) // 2])
    state = json.loads((source / "Backups" / run_id / "state" / "fx_ops_user.json").read_text(encoding="utf-8"))
    states = folder / "Backups" / run_id / "state"
    states.mkdir(parents=True)
    for name, value in {
        "fx_ops_user": {**state, "version": 3}, "fx_ops_user-2": {**state, "entries": state["entries"][:-1]},
        "fx_ops_user-3": {**state, "sid": "S-1-5-21-x'; exit"},
        # What Windows PowerShell 5.1 writes for a wrapped array.
        "fx_ops_user-4": {**state, "entries": {"value": state["entries"], "Count": len(state["entries"])}},
    }.items():
        (states / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def check_private(folder: Path) -> None:
    """The repository is public: no name of this PC, no SID but the rig's."""
    names = {os.environ.get(v, "") for v in ("USERNAME", "COMPUTERNAME", "USERDOMAIN")} | {
        socket.gethostname(), Path.home().name}
    for path in (p for p in folder.rglob("*") if p.is_file()):
        text = path.read_bytes().decode("utf-8", errors="replace").casefold()
        found = [n for n in names if n and n.casefold() in text]
        found += [s for s in re.findall(r"s-1-5-21-[\d-]+", text) if not s.startswith("s-1-5-21-1000-2000-3000-")]
        if found:
            raise SystemExit(f"{path} names this PC: {found}")


def main() -> None:
    if APP_DIR.exists():
        raise SystemExit(f"{APP_DIR} exists - the state is written there first; move it away")
    with tempfile.TemporaryDirectory() as tmp:
        new = Path(tmp) / "new"
        for version in (*TAGS, "current"):
            code_dir, work = ROOT, Path(tmp) / f"work-{version}"
            work.mkdir()
            if version != "current":
                code_dir = Path(tmp) / version
                paths = ["portablefix"] + (["tests/ops_rig.py"] if version != "v1.5.0" else [])
                archive = subprocess.run(["git", "archive", version, *paths], cwd=ROOT, check=True, capture_output=True)
                tarfile.open(fileobj=io.BytesIO(archive.stdout)).extractall(code_dir, filter="data")
            try:
                shutil.copytree(OUT / "Modules", APP_DIR / "Modules")
                subprocess.run([sys.executable, __file__, "--child", version, str(code_dir), str(work)], check=True)
                shutil.copytree(APP_DIR, new / version, ignore=shutil.ignore_patterns("Modules"))
            finally:
                shutil.rmtree(APP_DIR, ignore_errors=True)
        write_settings_variants(new / "settings")
        write_damaged(new / "current", new / "damaged")
        check_private(new)
        for folder in new.iterdir():
            shutil.rmtree(OUT / folder.name, ignore_errors=True)
            shutil.copytree(folder, OUT / folder.name)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:])
    else:
        main()

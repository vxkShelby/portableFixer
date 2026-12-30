"""The current app loads every file of tests/fixtures/state_1x (state folders
of PortableFix 1.x, see generate_state_1x.py). The Rust readers use the same
files, so each one has to be known here: test_every_file_is_covered."""
import json
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from generate_state_1x import HOST, JOB, PICKS, SETTINGS, WAITING

from portablefix import batch_resume, history, intake, ops, report, retention, settings, undo, visits
from portablefix.module_engine import load_all_modules

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "state_1x"
VERSIONS = ("v1.5.0", "v1.23.0", "current")
LOGS = sorted(p for v in VERSIONS for p in (FIXTURES / v / "Logs").glob("*.jsonl"))
REPORTS = sorted(p for v in VERSIONS for p in (FIXTURES / v / "Reports").glob("*.json"))
UNDO_SCRIPTS = sorted(p for v in VERSIONS for p in (FIXTURES / v / "Backups").glob("*/undo.ps1"))
OPS_STATES = sorted(p for v in VERSIONS for p in (FIXTURES / v / "Backups").glob("*/state/*.json"))
DAMAGED = FIXTURES / "damaged"
DEFAULTS = settings.Settings()
FULL = settings.Settings(**SETTINGS)


def _name(path: Path) -> str:
    return path.relative_to(FIXTURES).as_posix()


def _load(name: str, tmp_path: Path) -> settings.Settings:
    (tmp_path / "Data").mkdir()
    shutil.copy(FIXTURES / "settings" / f"{name}.json", tmp_path / "Data" / "settings.json")
    return settings.load_settings(tmp_path)


def _changed(**fields) -> settings.Settings:
    return settings.Settings(**{**SETTINGS, **fields})


SETTINGS_FILES = {
    "valid_defaults": DEFAULTS,
    "valid_full": FULL,
    # A dry_run that is not a bool means DRY-RUN.
    "edited_wrong_types": _changed(
        dry_run=True, quiet_mode=False, redact_for_client=False, winget_updated_unknown={},
        winget_auto_check_minutes=0, custom_presets={"ok": ["a"]}, technician_name="", theme="auto", last_host="",
        branding_company="",
    ),
    "edited_out_of_range": _changed(
        language="sk", winget_auto_check_minutes=0, technician_name="x" * 60, branding_logo="",
        custom_presets={f"p{i}": ["a"] for i in range(20)},
    ),
    "edited_unknown_and_missing_keys": settings.Settings(dry_run=False),
    "edited_float_minutes": _changed(winget_auto_check_minutes=0),
    "edited_big_minutes": _changed(winget_auto_check_minutes=2**70),
    "edited_nan": _changed(winget_auto_check_minutes=0),
    "edited_lone_surrogate": _changed(technician_name="J\ud800n"),
    "edited_duplicate_key": FULL,  # the last one wins
    **{f"damaged_{name}": DEFAULTS for name in (
        "empty", "cut_short", "nul_bytes", "utf16", "cp1250", "trailing_comma", "list", "null")},
    "damaged_utf8_bom": FULL,  # not damage: an editor's byte order mark is skipped
}


@pytest.mark.parametrize("name", SETTINGS_FILES)
def test_settings_variant(name, tmp_path):
    assert _load(name, tmp_path) == SETTINGS_FILES[name]


@pytest.mark.parametrize("version", VERSIONS)
def test_settings_written_by_each_version(version):
    loaded = settings.load_settings(FIXTURES / version)
    written = json.loads((FIXTURES / version / "Data" / "settings.json").read_text(encoding="utf-8"))
    assert written and {key: getattr(loaded, key) for key in written} == written == {k: getattr(FULL, k) for k in written}


@pytest.mark.parametrize("path", LOGS, ids=_name)
def test_audit_log(path):
    entries = report.read_audit_entries(path.parent.parent, path.stem)
    assert len(entries) == len(path.read_bytes().splitlines()) > 0
    assert {(e["hostname"], e["run_id"]) for e in entries} == {(HOST, path.stem)}


@pytest.mark.parametrize("path", REPORTS, ids=_name)
def test_report(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    assert history._summarize(path).html_path == path.with_suffix(".html")
    page = path.with_suffix(".html").read_text(encoding="utf-8")
    assert data["run_id"] in page
    client_copy = path.stem.endswith(history.CLIENT_SUFFIX)
    assert (HOST in page) is not client_copy


@pytest.mark.parametrize("version", VERSIONS)
def test_history_visits_and_previous_report(version):
    reports = FIXTURES / version / "Reports"
    runs = history.recent_runs(reports, HOST)
    assert [r.run_id for r in runs] == [v.run_id for v in visits.collect_visits(reports)]
    assert sorted(r.dry_run for r in runs) == [False, True]
    assert report._find_previous_report(reports, HOST)["run_id"] == runs[0].run_id


def test_job_forms_of_the_current_run():
    path = max((FIXTURES / "current" / "Logs").glob("*.jsonl"))
    entries = report.read_audit_entries(FIXTURES / "current", path.stem)
    assert intake.latest_intake(entries)[0].problem and intake.latest_outtake(entries)[0].handed_to == JOB["client"]
    assert intake.timer_state(entries).stopped_seconds > 0 and intake.batch_seconds(entries)[1] == 1


@pytest.mark.parametrize("path", UNDO_SCRIPTS, ids=_name)
def test_undo_script(path, monkeypatch):
    version, run_id = path.relative_to(FIXTURES).parts[0], path.parent.name
    hashes = FIXTURES / version / "undo_sha256.json"
    recorded = json.loads(hashes.read_text(encoding="utf-8")) if hashes.exists() else {}
    monkeypatch.setattr(undo, "_recorded_sha256", recorded.get)
    monkeypatch.setattr(undo.socket, "gethostname", lambda: HOST)
    script = undo.read_run_script(FIXTURES / version, run_id)
    if undo._NO_STEPS_LINE.encode() in path.read_bytes():
        assert script is None
    else:
        text, verified = script
        assert "fx_ops_user" in text or version == "v1.5.0"
        assert bool(verified) is (version == "current")


def _catalog() -> dict:
    modules, errors = load_all_modules(FIXTURES / "Modules")
    assert not errors
    return {a.id: a for m in modules for a in m.actions}


@pytest.mark.parametrize("path", OPS_STATES, ids=_name)
def test_ops_state(path):
    action = _catalog()[path.stem]
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == (1 if "v1.23.0" in path.parts else 2)
    step = ops.undo_step(action.id, action.ops, path)
    script = (path.parent.parent / "undo.ps1").read_text(encoding="utf-8-sig")
    # The step differs only in the state file's own path (and in the helper
    # text of another version).
    assert step.splitlines()[1:3] == ["& {", "$ErrorActionPreference = 'Stop'"] and f"# {action.id}: restores" in script


@pytest.mark.parametrize("path", sorted(DAMAGED.glob("Backups/*/state/*.json")), ids=_name)
def test_damaged_ops_state_is_refused(path):
    action = _catalog()["fx_ops_user"]
    with pytest.raises(ops.OpsStateError):
        ops.undo_step(action.id, action.ops, path)


@pytest.mark.parametrize("version", ["v1.23.0", "current"])
def test_pending_batch_resumes(version, tmp_path):
    (tmp_path / "Data").mkdir()
    shutil.copy(FIXTURES / version / "Data" / "pending_batch.json", tmp_path / "Data")
    created = batch_resume.datetime.fromisoformat(
        json.loads((tmp_path / "Data" / "pending_batch.json").read_text(encoding="utf-8"))["created"])
    pending = batch_resume.load_pending(tmp_path, now=created + timedelta(hours=1), computer=HOST)
    assert (pending.action_ids, pending.items, pending.job) == (WAITING, {"fx_items_later": PICKS["fx_items_later"]}, JOB)
    assert pending.undo_steps and pending.irreversible
    (hives,) = batch_resume.hive_paths_on_load(FIXTURES / version, pending.hive_backups)
    assert sorted(p.name for p in hives.iterdir()) == ["SOFTWARE.hiv", "SYSTEM.hiv"]


def test_damaged_files_are_skipped(tmp_path):
    (log,) = (DAMAGED / "Logs").glob("*.jsonl")
    assert len(report.read_audit_entries(DAMAGED, log.stem)) == 2
    # Only the one whose actions are a list counts.
    assert len(history.recent_runs(DAMAGED / "Reports", HOST)) == len(visits.collect_visits(DAMAGED / "Reports")) == 1
    (tmp_path / "Data").mkdir()
    shutil.copy(DAMAGED / "Data" / "pending_batch.json", tmp_path / "Data")
    assert batch_resume.load_pending(tmp_path, computer=HOST) is None
    assert not batch_resume.resume_path(tmp_path).exists()


@pytest.mark.parametrize("version", VERSIONS)
def test_retention_finds_every_run(version):
    found = retention.find_artefacts(FIXTURES / version, pc=HOST)
    on_disk = [p for name in retention.STATE_FOLDERS for p in (FIXTURES / version / name).iterdir()]
    assert sorted(a.path for a in found) == sorted(on_disk)


def test_every_file_is_covered():
    covered = {*LOGS, *REPORTS, *UNDO_SCRIPTS, *OPS_STATES, *(p.with_suffix(".html") for p in REPORTS)}
    covered |= {FIXTURES / "settings" / f"{name}.json" for name in SETTINGS_FILES}
    for version in VERSIONS:
        covered |= {FIXTURES / version / "Data" / "settings.json", *(FIXTURES / version).glob("Backups/*/hives-*/*.hiv"),
                    *(FIXTURES / version).glob("Backups/*/items/*.txt")}
    covered |= {FIXTURES / v / "Data" / "pending_batch.json" for v in ("v1.23.0", "current", "damaged")}
    covered |= {FIXTURES / "current" / "undo_sha256.json", *DAMAGED.glob("Logs/*"), *DAMAGED.glob("Reports/*"),
                *DAMAGED.glob("Backups/*/state/*"), *(FIXTURES / "Modules").glob("*/actions.yaml")}
    assert covered == {p for p in FIXTURES.rglob("*") if p.is_file()}

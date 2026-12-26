"""Review S8/P1: client-data retention - listing by age and PC, dry-run, the
CLI, and never deleting through a junction/symlink."""

import json
import os
import subprocess
import sys
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from portablefix import cli, retention

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
OLD = "20260101T100000-aaaaaaaa"  # ~11 months before NOW
NEW = "20261129T100000-bbbbbbbb"  # a day before NOW


def _run(state, run_id, host):
    reports = state / "Reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{host}_{run_id}.json").write_text(
        json.dumps({"run_id": run_id, "hostname": host, "actions": []}), encoding="utf-8")
    (reports / f"{host}_{run_id}.html").write_text("<html>", encoding="utf-8")
    (reports / f"pc_{run_id}_client.html").write_text("<html>", encoding="utf-8")
    (state / "Logs").mkdir(exist_ok=True)
    (state / "Logs" / f"{run_id}.jsonl").write_text("{}\n", encoding="utf-8")
    hives = state / "Backups" / run_id / "hives-x"
    hives.mkdir(parents=True)
    (hives / "SOFTWARE.hiv").write_bytes(b"x" * 1000)


@pytest.fixture
def stick(tmp_path):
    state = tmp_path / "PortableFix"
    _run(state, OLD, "CLIENT-A")
    _run(state, NEW, "CLIENT-B")
    (state / "Reports" / "visits.csv").write_text("x", encoding="utf-8")  # every client: goes with any purge
    (tmp_path / retention.STICK_BACKUPS / "CLIENT-A_20260101_100000" / "Files").mkdir(parents=True)
    prep = tmp_path / retention.STICK_REINSTALL_PREP / "CLIENT-A"
    (prep / "20260101_100000_WiFi").mkdir(parents=True)
    (prep / "20260101_100000_WiFi" / "Wi-Fi-Home.xml").write_text("<keyMaterial>secret", encoding="utf-8")
    (prep / "20260101_100001_OEM-ProductKey.txt").write_text("XXXXX", encoding="utf-8")
    return tmp_path, state


def _names(found):
    return sorted(a.path.name for a in found)


def test_lists_every_artefact_with_host_and_size(stick):
    root, state = stick
    found = retention.find_artefacts(state, root, now=NOW)
    assert len(found) == 14  # 5 per run + stick backup + 2 reinstall-prep entries + visits.csv
    assert "visits.csv" in _names(found)
    hosts = {a.path.name: a.hostname for a in found}
    assert hosts[OLD] == "CLIENT-A" and hosts[f"{NEW}.jsonl"] == "CLIENT-B"
    assert hosts["20260101_100000_WiFi"] == "CLIENT-A"
    assert next(a for a in found if a.path.name == OLD).size == 1000
    assert retention.describe(found[0])


def test_age_and_pc_filters(stick):
    root, state = stick
    old = retention.find_artefacts(state, root, older_than_days=30, now=NOW)
    old = [a for a in old if a.path.name != "visits.csv"]
    assert all(a.hostname == "CLIENT-A" for a in old) and len(old) == 8
    b = [a for a in retention.find_artefacts(state, root, pc="client-b", now=NOW) if a.path.name != "visits.csv"]
    assert len(b) == 5 and all(NEW in a.path.name for a in b)
    assert retention.find_artefacts(state, root, older_than_days=30, pc="CLIENT-B", now=NOW) == []
    assert not any(NEW in a.path.name for a in retention.find_artefacts(state, root, keep_run_id=NEW))


def test_purge_deletes_only_what_was_listed(stick):
    root, state = stick
    deleted, failed = retention.purge(retention.find_artefacts(state, root, pc="CLIENT-A", now=NOW))
    assert failed == [] and len(deleted) == 9
    left = retention.find_artefacts(state, root, now=NOW)
    assert {a.hostname for a in left} == {"CLIENT-B"}
    assert not (state / "Reports" / "visits.csv").exists()  # K6: it names CLIENT-A too
    # The emptied <PC> folder (its name is client data too) goes with it.
    assert not (root / retention.STICK_REINSTALL_PREP / "CLIENT-A").exists()


def _junction(link, target):
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        os.symlink(target, link, target_is_directory=True)


def test_never_deletes_through_a_junction(tmp_path):
    state = tmp_path / "state"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep", encoding="utf-8")
    run_dir = state / "Backups" / OLD
    run_dir.mkdir(parents=True)
    _junction(run_dir / "link", outside)
    # The whole run folder a junction too.
    _junction(state / "Backups" / NEW, outside)
    found = retention.find_artefacts(state, now=NOW)
    assert _names(found) == [OLD, NEW]
    assert all(a.size == 0 for a in found)
    deleted, failed = retention.purge(found)
    assert failed == [] and len(deleted) == 2
    assert not run_dir.exists() and not (state / "Backups" / NEW).exists()
    assert (outside / "precious.txt").read_text(encoding="utf-8") == "keep"


def test_a_data_folder_that_is_a_junction_is_not_scanned(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / OLD).mkdir(parents=True)
    _junction(state / "Backups", elsewhere)
    assert retention.find_artefacts(state, now=NOW) == []


def _outside(tmp_path):
    outside = tmp_path / "outside"
    (outside / OLD).mkdir(parents=True)
    (outside / OLD / "precious.txt").write_text("keep", encoding="utf-8")
    return outside


@pytest.mark.parametrize("swap", ["entry", "root", "ancestor"])
def test_purge_refuses_a_junction_swapped_in_after_the_listing(tmp_path, swap):
    state = tmp_path / "state"
    (state / "Backups" / OLD).mkdir(parents=True)
    outside = _outside(tmp_path)
    found = retention.find_artefacts(state, now=NOW)
    assert len(found) == 1
    if swap == "entry":
        (state / "Backups" / OLD).rmdir()
        _junction(state / "Backups" / OLD, outside / OLD)
    elif swap == "root":
        (state / "Backups" / OLD).rmdir()
        (state / "Backups").rmdir()
        _junction(state / "Backups", outside)
    else:  # a folder above the data root: same names, someone else's files
        (state / "Backups" / OLD).rmdir()
        (state / "Backups").rmdir()
        state.rmdir()
        (outside / "Backups").mkdir()
        (outside / OLD).rename(outside / "Backups" / OLD)
        _junction(state, outside)
    deleted, failed = retention.purge(found)
    assert deleted == [] and len(failed) == 1
    assert list(outside.rglob("precious.txt"))


def test_remove_stops_when_a_folder_is_swapped_between_lstat_and_listing(tmp_path, monkeypatch):
    target = tmp_path / "state" / "Backups" / OLD
    target.mkdir(parents=True)
    outside = _outside(tmp_path)
    real_scandir = os.scandir

    def swapping_scandir(path):
        if Path(path) == target and not os.path.islink(target) and target.is_dir():
            target.rmdir()
            _junction(target, outside / OLD)
        return real_scandir(path)

    monkeypatch.setattr(retention.os, "scandir", swapping_scandir)
    with pytest.raises(OSError):
        retention._remove(target)
    assert (outside / OLD / "precious.txt").exists()


def test_purge_refuses_an_entry_outside_its_data_folder(stick, tmp_path):
    root, state = stick
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    forged = retention.Artefact(victim, state / "Reports", NOW, "", 1)
    deleted, failed = retention.purge([forged])
    assert deleted == [] and failed and victim.exists()


def test_bitlocker_reads_only_the_exit_code(tmp_path):
    calls = []

    def fake(code):
        def run(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, code)
        return run

    if sys.platform != "win32":
        pytest.skip("manage-bde is Windows-only")
    assert retention.bitlocker_unprotected("E:\\x", run=fake(1)) is True
    assert retention.bitlocker_unprotected("E:\\x", run=fake(0)) is False
    assert retention.bitlocker_unprotected("E:\\x", run=fake(3)) is None  # not elevated
    assert calls[0][1:] == ["-status", "E:", "-ProtectionAsErrorLevel"]
    assert retention.bitlocker_unprotected("\\\\server\\share\\x", run=fake(1)) is None


def _args(**kw):
    return Namespace(**{"older_than": None, "pc": None, "yes": False, **kw})


def test_cli_dry_run_lists_and_deletes_nothing(stick, monkeypatch):
    root, state = stick
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: True)
    lines = []
    assert cli.purge_client_data(_args(pc="CLIENT-A"), state, root, lines.append) == cli.EXIT_OK
    assert "not BitLocker-protected" in lines[0]
    assert "DRY-RUN: 9 item(s)" in lines[-1]
    assert (state / "Backups" / OLD).exists()


def test_cli_yes_deletes(stick, monkeypatch):
    root, state = stick
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: None)
    lines = []
    assert cli.purge_client_data(_args(older_than=0, yes=True), state, root, lines.append) == cli.EXIT_OK
    assert lines[-1].startswith("[PortableFix] Deleted 14 of 14")
    assert retention.find_artefacts(state, root) == []


def test_cli_switch_and_bad_days(tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: None)
    assert cli.wants_cli(["x.exe", "--purge-client-data"])
    lines = []
    deps = cli.Deps(unsupported_os=lambda: False, running_from_temp=lambda app_dir: False, out=lines.append)
    argv = ["x.exe", "--purge-client-data", "--out", str(tmp_path / "out")]
    assert cli.run(argv + ["--older-than", "-1"], assets_dir=tmp_path, deps=deps) == cli.EXIT_ERROR
    # Dry-run through the real entry point; a PC name no real stick holds.
    assert cli.run(argv + ["--pc", "NO-SUCH-PC-RETENTION-TEST"], assets_dir=tmp_path, deps=deps) == cli.EXIT_OK
    assert "DRY-RUN: 0 item(s)" in lines[-1]


@pytest.mark.parametrize("pc", ["", "  "])
def test_cli_an_empty_pc_name_is_refused_not_every_pc(stick, monkeypatch, pc):
    root, state = stick
    monkeypatch.setattr(retention, "bitlocker_unprotected", lambda path: None)
    everything = _names(retention.find_artefacts(state, root))
    with pytest.raises(cli.CliError, match="--pc"):
        cli.purge_client_data(_args(pc=pc, yes=True), state, root, lambda line: None)
    assert _names(retention.find_artefacts(state, root)) == everything
    assert not [a for a in retention.find_artefacts(state, root, pc=pc) if a.hostname]


@pytest.mark.skipif(sys.platform != "win32", reason="read-only folder attribute is Windows-only")
def test_purge_removes_read_only_folders(tmp_path):
    # K1: robocopy keeps the read-only attribute of Documents, Desktop, ...
    backup = tmp_path / retention.STICK_BACKUPS / "CLIENT-A_20260101_100000"
    for name in ("Documents", "Pictures"):
        (backup / name).mkdir(parents=True)
        (backup / name / "a.txt").write_text("x", encoding="utf-8")
        os.chmod(backup / name, 0o444)
    deleted, failed = retention.purge(retention.find_artefacts(tmp_path / "state", tmp_path, now=NOW))
    assert failed == [] and deleted == [backup] and not backup.exists()


def test_crash_log_and_report_less_runs_are_listed(tmp_path):
    # K6: crash.log is dated by mtime; a run without a report is matched by
    # the hostname in its audit log.
    state = tmp_path / "state"
    (state / "Logs").mkdir(parents=True)
    (state / "Logs" / "crash.log").write_text("Traceback", encoding="utf-8")
    (state / "Logs" / f"{OLD}.jsonl").write_text(json.dumps({"hostname": "CLIENT-C"}) + "\n", encoding="utf-8")
    (state / "Backups" / OLD).mkdir(parents=True)
    assert _names(retention.find_artefacts(state, now=NOW)) == [OLD, f"{OLD}.jsonl", "crash.log"]
    assert _names(retention.find_artefacts(state, pc="client-c", now=NOW)) == [OLD, f"{OLD}.jsonl"]


def test_this_sessions_open_native_crash_log_is_not_listed(tmp_path, monkeypatch):
    # C2-13: faulthandler holds it open - its purge could only fail.
    from portablefix import diagnostics

    logs = tmp_path / "state" / "Logs"
    logs.mkdir(parents=True)
    native = logs / "native_crash.log"
    native.write_text("Fatal Python error", encoding="utf-8")
    assert _names(retention.find_artefacts(tmp_path / "state", now=NOW)) == ["native_crash.log"]
    with open(native, "a", encoding="utf-8") as held:
        monkeypatch.setattr(diagnostics, "_native_log", held)
        assert _names(retention.find_artefacts(tmp_path / "state", now=NOW)) == []


def test_the_undo_hash_goes_with_the_backups_of_its_run(stick, monkeypatch):
    root, state = stick
    forgotten = []
    monkeypatch.setattr(retention.undo, "forget_sha256", forgotten.append)
    found = retention.find_artefacts(state, root, now=NOW)
    retention.purge([a for a in found if a.root.name != "Backups"])
    assert forgotten == []
    backup = next(a for a in found if a.path.name == OLD)
    monkeypatch.setattr(retention, "_remove", lambda path: (_ for _ in ()).throw(OSError("in use")))
    assert retention.purge([backup])[0] == [] and forgotten == []
    monkeypatch.undo()
    monkeypatch.setattr(retention.undo, "forget_sha256", forgotten.append)
    assert retention.purge([backup])[0] == [backup.path] and forgotten == [OLD]

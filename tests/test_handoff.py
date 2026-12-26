import json
import os
import subprocess
import sys
import zipfile

import pytest

from portablefix import handoff
from portablefix.ops import ps_str
from portablefix.paths import system_tool

HOST = "PC-KLIENT"
RUN = "20260924T100000-abcd1234"
OTHER_RUN = "20260901T080000-ffff0000"


def _write_run(state_dir, run_id=RUN, host=HOST, undo=True):
    reports = state_dir / "Reports"
    reports.mkdir(parents=True, exist_ok=True)
    (reports / f"{host}_{run_id}.html").write_text(f"<html>{run_id}</html>", encoding="utf-8")
    (reports / f"{host}_{run_id}.json").write_text(f'{{"run_id": "{run_id}"}}', encoding="utf-8")
    logs = state_dir / "Logs"
    logs.mkdir(parents=True, exist_ok=True)
    # write_bytes, not write_text: text mode turns \n into \r\n on Windows
    # and the tests compare the zipped bytes exactly.
    (logs / f"{run_id}.jsonl").write_bytes(f'{{"run_id": "{run_id}"}}\n'.encode("utf-8"))
    if undo:
        backups = state_dir / "Backups" / run_id
        backups.mkdir(parents=True, exist_ok=True)
        (backups / "undo.ps1").write_bytes("# undo\n".encode("utf-8-sig"))


def _names(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        return sorted(zf.namelist())


def test_default_package_name_of_a_redacted_package_has_no_computer_name():
    assert handoff.default_package_name(HOST, RUN, redact=True) == f"PortableFix_pc_{RUN}.zip"
    assert handoff.default_package_name(HOST, RUN, redact=False) == f"PortableFix_{HOST}_{RUN}.zip"


def test_redacted_package_readmes_name_no_computer(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state, host="JAN-LAPTOP")
    files = _zip_texts(handoff.build_handoff_zip(
        state, "JAN-LAPTOP", RUN, tmp_path / "out.zip", include_diagnostics=True, redact=True))
    for name in ("README.txt", handoff.ARC_DIAG_README):
        text = files[name].decode("utf-8-sig")
        assert "JAN-LAPTOP" not in text and "<pc>" in text, name
    plain = _zip_texts(handoff.build_handoff_zip(state, "JAN-LAPTOP", RUN, tmp_path / "plain.zip"))
    assert "JAN-LAPTOP" in plain["README.txt"].decode("utf-8-sig")


def test_default_package_name():
    assert handoff.default_package_name(HOST, RUN) == f"PortableFix_{HOST}_{RUN}.zip"


def test_zip_contains_run_files_and_readme(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    dest = state / "Reports" / handoff.default_package_name(HOST, RUN)

    result = handoff.build_handoff_zip(state, HOST, RUN, dest)

    assert result == dest and dest.is_file()
    assert _names(dest) == sorted(
        ["README.txt", "report.html", "report.json", "audit_log.jsonl", "undo.ps1"]
    )
    with zipfile.ZipFile(dest) as zf:
        assert zf.read("report.html").decode("utf-8") == f"<html>{RUN}</html>"
        assert zf.read("audit_log.jsonl").decode("utf-8") == f'{{"run_id": "{RUN}"}}\n'
        readme = zf.read("README.txt").decode("utf-8-sig")
    assert HOST in readme and RUN in readme
    # Bilingual, with proper Slovak diacritics, and the undo safety advice.
    assert "SLOVENSKY" in readme and "ENGLISH" in readme
    assert "Spúšťajte" in readme and "správca" in readme
    assert "Administrator" in readme and "undo.ps1" in readme


def test_missing_optional_files_are_skipped(tmp_path):
    state = tmp_path / "state"
    _write_run(state, undo=False)
    (state / "Reports" / f"{HOST}_{RUN}.json").unlink()

    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip")

    assert _names(dest) == ["README.txt", "audit_log.jsonl", "report.html"]


def test_no_files_for_run_raises_value_error(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    with pytest.raises(ValueError):
        handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip")
    assert not (tmp_path / "out.zip").exists()


def test_never_includes_settings_or_other_runs(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    _write_run(state, run_id=OTHER_RUN)
    (state / "Data").mkdir()
    (state / "Data" / "settings.json").write_text('{"technician_name": "x"}', encoding="utf-8")
    (state / "Logs" / "crash.log").write_text("boom", encoding="utf-8")

    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip")

    with zipfile.ZipFile(dest) as zf:
        payload = b"".join(zf.read(name) for name in zf.namelist())
        names = zf.namelist()
    assert not any("settings" in n for n in names)
    assert OTHER_RUN.encode() not in payload
    assert b"technician_name" not in payload and b"boom" not in payload


@pytest.mark.parametrize(
    "bad_run_id",
    ["../x", "..", "x/../../y", "..\\x", "a/b", "C:evil", "", " padded", "x\x00y"],
)
def test_path_traversal_run_id_rejected(tmp_path, bad_run_id):
    state = tmp_path / "state"
    _write_run(state)
    # A file a traversal would reach if run_id were used unchecked.
    (tmp_path / "x.jsonl").write_text("outside", encoding="utf-8")
    dest = tmp_path / "out.zip"
    with pytest.raises(ValueError):
        handoff.build_handoff_zip(state, HOST, bad_run_id, dest)
    assert not dest.exists()


@pytest.mark.parametrize("bad_host", ["..", "../PC", "a\\b", ""])
def test_path_traversal_hostname_rejected(tmp_path, bad_host):
    state = tmp_path / "state"
    _write_run(state)
    with pytest.raises(ValueError):
        handoff.build_handoff_zip(state, bad_host, RUN, tmp_path / "out.zip")


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_symlink_pointing_outside_state_dir_is_not_followed(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    html = state / "Reports" / f"{HOST}_{RUN}.html"
    html.unlink()
    try:
        html.symlink_to(secret)
    except OSError:
        pytest.skip("symlinks not permitted here")

    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip")

    assert "report.html" not in _names(dest)
    with zipfile.ZipFile(dest) as zf:
        assert all(b"TOP-SECRET" not in zf.read(n) for n in zf.namelist())


def test_package_sources_stay_inside_state_dir(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    root = state.resolve()
    sources = handoff.package_sources(state, HOST, RUN)
    assert [arc for arc, _ in sources] == ["report.html", "report.json", "audit_log.jsonl", "undo.ps1"]
    assert all(path.is_relative_to(root) for _, path in sources)


def test_write_is_atomic_on_failure(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_run(state)
    dest = tmp_path / "out" / "pkg.zip"
    dest.parent.mkdir()
    dest.write_bytes(b"previous package")

    def _boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(handoff.zipfile.ZipFile, "write", _boom)
    with pytest.raises(OSError):
        handoff.build_handoff_zip(state, HOST, RUN, dest)

    # The old file is untouched and no temp file is left behind.
    assert dest.read_bytes() == b"previous package"
    assert sorted(p.name for p in dest.parent.iterdir()) == ["pkg.zip"]


def test_write_goes_through_temp_file_and_os_replace(tmp_path, monkeypatch):
    state = tmp_path / "state"
    _write_run(state)
    dest = tmp_path / "pkg.zip"
    calls = []
    real_replace = os.replace

    def _spy(src, dst):
        calls.append((str(src), str(dst)))
        assert zipfile.is_zipfile(src)
        assert not os.path.exists(dst)
        real_replace(src, dst)

    monkeypatch.setattr(handoff.os, "replace", _spy)
    handoff.build_handoff_zip(state, HOST, RUN, dest)
    assert len(calls) == 1
    src, dst = calls[0]
    assert dst == str(dest) and src != dst
    assert os.path.dirname(src) == str(tmp_path)
    assert not os.path.exists(src)


def test_overwrites_existing_package(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    dest = tmp_path / "pkg.zip"
    dest.write_bytes(b"old")
    handoff.build_handoff_zip(state, HOST, RUN, dest)
    assert zipfile.is_zipfile(dest)


def test_unicode_hostname_is_stored_with_utf8_names(tmp_path):
    host = "PC-Žilina"
    state = tmp_path / "state"
    _write_run(state, host=host)
    dest = tmp_path / handoff.default_package_name(host, RUN)
    handoff.build_handoff_zip(state, host, RUN, dest)
    with zipfile.ZipFile(dest) as zf:
        assert "report.html" in zf.namelist()
        assert host in zf.read("README.txt").decode("utf-8-sig")


# --- Windows diagnostics (G19) ---------------------------------------------

import subprocess  # noqa: E402

REPORT_NAMES = [spec.arcname for spec in handoff.DIAGNOSTIC_REPORTS]


class _FakePopen:
    """Stands in for subprocess.Popen: `behaviour` maps the command name to
    (exit code, bytes written, mode) with mode "ok", "hang" or "oserror"."""

    calls: list = []
    stderrs: list = []
    procs: list = []
    behaviour: dict = {}

    def __init__(self, argv, stdin=None, stdout=None, stderr=None, creationflags=0):
        name = os.path.basename(argv[0]).lower().removesuffix(".exe")
        code, payload, mode = self.behaviour.get(name, (0, b"data-" + name.encode(), "ok"))
        type(self).calls.append(list(argv))
        type(self).stderrs.append(stderr)
        if mode == "oserror":
            raise FileNotFoundError(argv[0])
        type(self).procs.append(self)
        self.killed = False
        self._mode = mode
        self._code = code
        if payload:
            if hasattr(stdout, "write"):
                stdout.write(payload)
            else:
                # A report that writes its own file: the only argument with
                # a directory in it (not a "/t"-style switch, which looks
                # absolute on POSIX).
                out_path = next(a for a in argv[1:] if a.count(os.sep) > 1)
                with open(out_path, "wb") as fh:
                    fh.write(payload)

    def wait(self, timeout=None):
        if self._mode == "hang" and not self.killed:
            raise subprocess.TimeoutExpired("fake", timeout)
        return self._code

    def kill(self):
        self.killed = True


@pytest.fixture
def fake_reports(monkeypatch, patch_popen):
    _FakePopen.calls = []
    _FakePopen.stderrs = []
    _FakePopen.procs = []
    _FakePopen.behaviour = {}
    patch_popen(handoff, _FakePopen)
    # The fake has no real PID for taskkill /T; the real tree kill is covered
    # by the test with real child processes below.
    monkeypatch.setattr(handoff, "kill_process_tree", lambda proc, **kw: proc.kill())
    monkeypatch.setattr(handoff, "_has_battery", lambda: True)
    monkeypatch.setattr(handoff, "_find_winget", lambda: os.path.abspath("WindowsApps/winget.exe"))
    return _FakePopen


def _fast_clock(monkeypatch):
    # Every clock read jumps a minute, so a hung report runs out of its
    # (minutes long) timeout at once.
    clock = iter(range(0, 10**7, 60))
    monkeypatch.setattr(handoff.time, "monotonic", lambda: next(clock))


def _zip_texts(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_diagnostics_off_runs_nothing(tmp_path, monkeypatch, patch_popen):
    state = tmp_path / "state"
    _write_run(state)

    def _forbidden(*args, **kwargs):
        raise AssertionError("no report may run when diagnostics are off")

    patch_popen(handoff, _forbidden)
    monkeypatch.setattr(handoff, "_has_battery", _forbidden)
    monkeypatch.setattr(handoff, "_find_winget", _forbidden)
    monkeypatch.setattr(handoff.tempfile, "mkdtemp", _forbidden)
    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip")
    assert not any(n.startswith("diagnostics/") for n in _names(dest))


def test_diagnostics_all_reports_in_zip(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state)
    progress = []

    dest = handoff.build_handoff_zip(
        state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True,
        progress=lambda i, total, name: progress.append((i, total, name)),
    )

    files = _zip_texts(dest)
    expected = {f"diagnostics/{n}" for n in REPORT_NAMES} | {"diagnostics/README.txt"}
    assert expected <= set(files)
    # The run's own files are still there.
    assert {"README.txt", "report.html", "audit_log.jsonl", "undo.ps1"} <= set(files)
    assert files["diagnostics/systeminfo.csv"] == b"data-systeminfo"
    assert files["diagnostics/msinfo32.nfo"] == b"data-msinfo32"
    assert progress == [(i, len(REPORT_NAMES), n) for i, n in enumerate(REPORT_NAMES, start=1)]
    # msinfo32 last (slowest); powercfg /energy never (too slow).
    assert fake_reports.calls[-1][:2] == [system_tool("msinfo32"), "/nfo"]
    assert not any("/energy" in call for call in fake_reports.calls)


def test_diagnostics_commands_are_locale_free(tmp_path, fake_reports):
    handoff.collect_diagnostics(tmp_path / "work")
    by_name = {os.path.basename(c[0]).lower().removesuffix(".exe"): c for c in fake_reports.calls}
    # System tools by absolute path: a bare name is also looked up in the
    # working directory (the stick's root) - research S1.
    assert by_name["systeminfo"] == [system_tool("systeminfo"), "/fo", "csv"]
    assert by_name["driverquery"] == [system_tool("driverquery"), "/v", "/fo", "csv"]
    assert by_name["ipconfig"] == [system_tool("ipconfig"), "/all"]
    assert by_name["powercfg"][:3] == [system_tool("powercfg"), "/batteryreport", "/output"]
    assert by_name["dxdiag"][:2] == [system_tool("dxdiag"), "/t"]
    assert by_name["winget"][1] == "export"
    # Everything except Loaded Modules - the category that makes msinfo32
    # take minutes.
    assert by_name["msinfo32"][1] == "/nfo"
    assert by_name["msinfo32"][-2:] == ["/categories", "+all-loadedmodules"]
    events = [c for c in fake_reports.calls if c[0] == system_tool("wevtutil")]
    assert [c[2] for c in events] == ["System", "Application"]
    for call in events:
        assert call[1] == "epl"
        query = next(a for a in call if a.startswith("/q:"))
        # Numeric levels and a 7-day timediff, no localized level names.
        assert "Level=1" in query and "Level=2" in query and "604800000" in query
        assert "Error" not in query and "Chyba" not in query


def test_one_failed_and_one_timed_out_report_do_not_fail_handoff(tmp_path, fake_reports, monkeypatch):
    state = tmp_path / "state"
    _write_run(state)
    fake_reports.behaviour = {
        "msinfo32": (0, b"partial", "hang"),
        "dxdiag": (0, b"", "oserror"),
        "driverquery": (1, b"error text", "ok"),
    }
    _fast_clock(monkeypatch)

    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True)

    names = set(_names(dest))
    assert "diagnostics/msinfo32.nfo" not in names  # killed - the partial file is dropped
    assert "diagnostics/dxdiag.txt" not in names
    assert "diagnostics/driverquery.csv" not in names  # non-zero exit
    assert {"diagnostics/systeminfo.csv", "diagnostics/ipconfig.txt", "diagnostics/README.txt"} <= names
    readme = _zip_texts(dest)["diagnostics/README.txt"].decode("utf-8-sig")
    assert "[vypršal čas (300 s)]" in readme and "[timed out (300 s)]" in readme
    assert "[zlyhalo (FileNotFoundError)]" in readme and "[failed (exit 1)]" in readme
    assert "[included]" in readme and "[zahrnuté]" in readme


def test_timeout_kills_the_process(tmp_path, fake_reports, monkeypatch):
    fake_reports.behaviour = {"systeminfo": (0, b"x", "hang")}
    _fast_clock(monkeypatch)
    results = handoff.collect_diagnostics(tmp_path / "work")
    assert results[0].arcname == "systeminfo.csv"
    assert results[0].status == handoff.STATUS_TIMEOUT
    assert fake_reports.procs[0].killed
    assert not (tmp_path / "work" / "systeminfo.csv").exists()
    # The next report still ran.
    assert results[1].status == handoff.STATUS_OK


def test_desktop_without_battery_and_missing_winget_are_skipped(tmp_path, fake_reports, monkeypatch):
    monkeypatch.setattr(handoff, "_has_battery", lambda: False)
    monkeypatch.setattr(handoff, "_find_winget", lambda: None)
    results = {r.arcname: r for r in handoff.collect_diagnostics(tmp_path / "work")}
    assert results["battery-report.html"].status == handoff.STATUS_SKIPPED
    assert results["battery-report.html"].detail == "no battery"
    assert results["winget-export.json"].status == handoff.STATUS_SKIPPED
    assert not any(c[0] == system_tool("powercfg") or "winget" in c[0] for c in fake_reports.calls)


def test_unknown_battery_state_still_tries_the_report(tmp_path, fake_reports, monkeypatch):
    monkeypatch.setattr(handoff, "_has_battery", lambda: None)
    results = {r.arcname: r for r in handoff.collect_diagnostics(tmp_path / "work")}
    assert results["battery-report.html"].status == handoff.STATUS_OK


def test_self_written_report_with_nonzero_exit_is_kept_and_noted(tmp_path, fake_reports):
    # winget export exits non-zero when a package has no source, but the
    # list it wrote is still useful.
    fake_reports.behaviour = {"winget": (-1978335216, b"{}", "ok")}
    results = {r.arcname: r for r in handoff.collect_diagnostics(tmp_path / "work")}
    assert results["winget-export.json"].status == handoff.STATUS_OK
    assert results["winget-export.json"].detail == "exit -1978335216"


def test_empty_output_counts_as_failure(tmp_path, fake_reports):
    fake_reports.behaviour = {"dxdiag": (0, b"", "ok")}
    results = {r.arcname: r for r in handoff.collect_diagnostics(tmp_path / "work")}
    assert results["dxdiag.txt"].status == handoff.STATUS_FAILED


def test_oversized_report_is_left_out(tmp_path, fake_reports, monkeypatch):
    monkeypatch.setattr(handoff, "MAX_DIAG_FILE_BYTES", 3)
    fake_reports.behaviour = {"ipconfig": (0, b"0123456789", "ok")}
    results = {r.arcname: r for r in handoff.collect_diagnostics(tmp_path / "work")}
    assert results["ipconfig.txt"].status == handoff.STATUS_SKIPPED
    assert not (tmp_path / "work" / "ipconfig.txt").exists()


def test_diagnostics_readme_explains_files_and_personal_data(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state)
    dest = handoff.build_handoff_zip(
        state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True, dry_run=True
    )
    raw = _zip_texts(dest)["diagnostics/README.txt"]
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    readme = raw.decode("utf-8-sig")
    assert HOST in readme and RUN in readme
    assert "SLOVENSKY" in readme and "ENGLISH" in readme
    assert "osobné" in readme and "anonymizované" in readme
    assert "personal" in readme and "user names" in readme and "network configuration" in readme
    # Every report is described in both languages.
    for spec in handoff.DIAGNOSTIC_REPORTS:
        assert spec.arcname in readme and spec.sk in readme and spec.en in readme
    # DRY-RUN is said, not hidden.
    assert "DRY-RUN" in readme and "iba čítajú" in readme and "only read" in readme
    # The client-facing README points at the folder.
    assert "diagnostics/" in _zip_texts(dest)["README.txt"].decode("utf-8-sig")


def test_readme_without_dry_run_has_no_dry_run_note():
    text = handoff.diagnostics_readme(
        [handoff.DiagnosticResult("ipconfig.txt", handoff.STATUS_OK)], HOST, RUN, dry_run=False
    )
    assert "DRY-RUN" not in text


def test_temp_folder_is_removed_after_zipping(tmp_path, fake_reports, monkeypatch):
    state = tmp_path / "state"
    _write_run(state)
    made = []
    real_mkdtemp = handoff.tempfile.mkdtemp

    def _spy(*a, **k):
        path = real_mkdtemp(*a, **k)
        made.append(path)
        return path

    monkeypatch.setattr(handoff.tempfile, "mkdtemp", _spy)
    handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True)
    assert len(made) == 1 and not os.path.exists(made[0])


def test_stop_request_cancels_without_writing_zip(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state)

    with pytest.raises(handoff.HandoffCancelled):
        handoff.build_handoff_zip(
            state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True,
            should_stop=lambda: len(fake_reports.calls) >= 2,
        )
    assert len(fake_reports.calls) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state"]


def test_stop_request_kills_running_report(tmp_path, fake_reports):
    fake_reports.behaviour = {"systeminfo": (0, b"x", "hang")}
    answers = iter([False, True])
    with pytest.raises(handoff.HandoffCancelled):
        handoff.collect_diagnostics(tmp_path / "work", should_stop=lambda: next(answers, True))
    assert fake_reports.procs[0].killed


def test_no_run_files_raises_before_any_report_runs(tmp_path, fake_reports):
    state = tmp_path / "state"
    state.mkdir()
    with pytest.raises(ValueError):
        handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True)
    assert fake_reports.calls == []


def test_handoff_runner_reports_result_and_progress(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state)
    dest = tmp_path / "out.zip"
    runner = handoff.HandoffRunner(state, HOST, RUN, dest, dry_run=True)
    results, progress = [], []
    runner.result_ready.connect(lambda *a: results.append(a))
    runner.progress.connect(lambda *a: progress.append(a))
    runner.run()  # synchronously - the thread wrapper itself adds nothing
    assert results == [(dest, "", "")]
    assert len(progress) == len(REPORT_NAMES)
    assert "DRY-RUN" in _zip_texts(dest)["diagnostics/README.txt"].decode("utf-8-sig")


def test_handoff_runner_reports_missing_files_and_write_errors(tmp_path, fake_reports, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    results = []
    runner = handoff.HandoffRunner(empty, HOST, RUN, tmp_path / "a.zip")
    runner.result_ready.connect(lambda *a: results.append(a))
    runner.run()
    assert results[0][0] is None and results[0][1] == "no_files"

    state = tmp_path / "state"
    _write_run(state)

    def _boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(handoff.zipfile.ZipFile, "write", _boom)
    runner = handoff.HandoffRunner(state, HOST, RUN, tmp_path / "b.zip")
    runner.result_ready.connect(lambda *a: results.append(a))
    runner.run()
    assert results[1][:2] == (None, "failed") and str(results[1][2]) == "disk full"
    assert not (tmp_path / "b.zip").exists()


def test_i18n_keys_exist_in_both_languages():
    from portablefix import i18n

    for key in (
        "handoff_include_diagnostics", "handoff_include_diagnostics_tip", "handoff_diag_started",
        "handoff_diag_progress", "handoff_diag_dry_run_note", "handoff_diag_busy",
    ):
        sk, en = i18n.translate(key, "sk"), i18n.translate(key, "en")
        assert sk and en and sk != key and en != key and sk != en
    assert "{index}" in i18n.translate("handoff_diag_progress", "sk")


def test_real_process_output_and_timeout(tmp_path):
    # The wait loop against real child processes, not the fake: output is
    # stored byte for byte, and a hung one is killed at its timeout.
    import sys

    reports = (
        handoff.DiagnosticSpec(
            "out.txt", (sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xe1 ok')"),
            30, True, "sk", "en",
        ),
        handoff.DiagnosticSpec(
            "hang.txt", (sys.executable, "-c", "import time; time.sleep(60)"), 1, True, "sk", "en",
        ),
    )
    results = handoff.collect_diagnostics(tmp_path, reports=reports)
    assert [r.status for r in results] == [handoff.STATUS_OK, handoff.STATUS_TIMEOUT]
    assert (tmp_path / "out.txt").read_bytes() == b"\xe1 ok"
    assert not (tmp_path / "hang.txt").exists()


def test_diagnostics_stderr_never_lands_in_report_files(tmp_path, fake_reports):
    # stderr is warnings in the display language: mixed into systeminfo.csv
    # it would make the CSV unreadable by any tool.
    handoff.collect_diagnostics(tmp_path / "work")
    assert fake_reports.stderrs
    assert all(err == subprocess.DEVNULL for err in fake_reports.stderrs)


# --- Redact for the client (research G20) ----------------------------------

_SECRET_OUTPUT = (
    "SerialNumber : 5CD1234XYZ\n"
    "Cleaned C:\\Users\\jnovak\\AppData\\Local\\Temp\n"
    "IPv4 192.168.1.23 MAC 00-1A-2B-3C-4D-5E\n"
    "SSID : Novakovci"
)
_SECRETS = ("5CD1234XYZ", "jnovak", "192.168.1.23", "00-1A-2B-3C-4D-5E", "Novakovci")


def _write_real_run(state_dir, run_id=RUN):
    """A run with a real audit log and report (generate_report), the way
    main_window leaves it on the stick - not redacted."""
    import socket

    from portablefix.audit_log import append_entry, make_entry
    from portablefix.report import generate_report

    append_entry(state_dir, run_id, make_entry("m02_cleanup", "user_temp", "cmd", 0, _SECRET_OUTPUT, False, run_id))
    # A later entry repeating the network name without the "SSID :" key.
    append_entry(state_dir, run_id, make_entry("m02_cleanup", "user_temp", "cmd", 0, "Joined Novakovci", False, run_id))
    job = {"technician": "Ján", "client": "Klient s.r.o.", "note": ""}
    generate_report(state_dir, run_id, [], "sk", {}, {}, job=job)
    backups = state_dir / "Backups" / run_id
    backups.mkdir(parents=True, exist_ok=True)
    undo = "Copy-Item 'C:\\Users\\jnovak\\x.bak' 'C:\\Users\\jnovak\\x'\n".encode("utf-8-sig")
    (backups / "undo.ps1").write_bytes(undo)
    host = socket.gethostname()
    return host, undo


def test_redacted_package_masks_report_and_audit_log_but_not_the_originals(tmp_path):
    state = tmp_path / "state"
    host, undo = _write_real_run(state)
    originals = {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}

    dest = handoff.build_handoff_zip(state, host, RUN, tmp_path / "out.zip", redact=True)

    files = _zip_texts(dest)
    for arcname in ("report.html", "report.json", "audit_log.jsonl"):
        text = files[arcname].decode("utf-8")
        for secret in _SECRETS:
            assert secret not in text, (arcname, secret)
    report_data = json.loads(files["report.json"])
    assert report_data["redacted"] is True
    assert report_data["hostname"] == "<pc>"
    assert report_data["job"]["client"] == "Klient s.r.o."
    # Re-rendered from the redacted JSON: the page says so, masked values
    # are escaped text.
    html_text = files["report.html"].decode("utf-8")
    assert "Redigované pre klienta" in html_text
    assert "C:\\Users\\&lt;user&gt;\\AppData" in html_text and "Klient s.r.o." in html_text
    # Still one JSON object per line, the SSID masked in the entry that
    # does not name it by key too.
    entries = [json.loads(line) for line in files["audit_log.jsonl"].decode("utf-8").splitlines()]
    assert [e["output"] for e in entries] == [
        "SerialNumber : <serial>\nCleaned C:\\Users\\<user>\\AppData\\Local\\Temp\n"
        "IPv4 <ip> MAC <mac>\nSSID : <ssid>",
        "Joined <ssid>",
    ]
    assert entries[0]["run_id"] == RUN and entries[0]["hostname"] == "<pc>"
    assert "jnovak" not in files["undo.ps1"].decode("utf-8")
    readme = files["README.txt"].decode("utf-8-sig")
    assert "REDIGOVANÉ PRE KLIENTA" in readme and "REDACTED FOR THE CLIENT" in readme
    assert "len na čítanie a nespustí sa" in readme and "for reading only and does not run" in readme
    # The files on the stick are exactly as they were.
    assert {p: p.read_bytes() for p in originals} == originals


@pytest.mark.parametrize("host", ["DIELNA-PC01", "PC"])
@pytest.mark.parametrize("user", ["jnovak", "Jan Novak", "Ján Kováč", "Юрий", "O'Brien", "O\u2019Brien"])
def test_redacted_package_masks_names_and_sids_in_the_undo_copy_only(tmp_path, host, user):
    def script(pc, user, report, account, sid, entra):
        skipped = f"Skipped the HKCU values of {account} (S-1-5-21-{sid}-1001): y. Run undo.ps1 as {account}."
        return (
            f"# PortableFix undo script\r\n# run_id: {RUN}\r\n# computer: {pc}\r\n"
            f"# full report: C:\\Users\\{user}\\PF\\Reports\\{report}.html\r\n\r\n"
            "$__pfUndoFailed = 0\r\n# undo step 1 of 2\r\n& { try {\r\n"
            f"# a: restores the state (C:\\Users\\{user}\\PF\\a.json)\r\n& {{\r\n"
            f"Write-Output {ps_str(skipped)} }}\r\n"
            f"Copy-Item {ps_str(f'C:/Users/{user}/x.bak')} {ps_str(f'C:{chr(92)}Users{chr(92)}{user}')}\r\n"
            f"$p = 'Registry::HKEY_USERS\\S-1-5-21-{sid}-1001_Classes\\CLSID', 'HKU\\S-1-12-1-{entra}_Classes', 'S-1-5-32-544'\r\n"
            "$v = 'C:\\Users\\Public\\x', 'C:\\Users\\Default\\y'; Get-Item 'C:\\Users\\Public' 'a\\b'\r\n"
        )

    state = tmp_path / "state"
    _write_run(state, host=host)
    path = state / "Backups" / RUN / "undo.ps1"
    original = ("\ufeff" + script(host, user, f"{host}_{RUN}", f"{host}\\{user}", "11-22-33", "11-22-33-44")).encode()
    path.write_bytes(original)

    redacted = _zip_texts(handoff.build_handoff_zip(state, host, RUN, tmp_path / "r.zip", redact=True))
    full = _zip_texts(handoff.build_handoff_zip(state, host, RUN, tmp_path / "f.zip"))

    assert redacted["undo.ps1"].decode() == (
        f"\ufeff{handoff.UNDO_COPY_STOP}\r\n" + script("<pc>", "<user>", "<pc>", "<user>", "<sid>", "<sid>"))
    assert full["undo.ps1"] == path.read_bytes() == original


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")
def test_the_masked_undo_copy_stops_before_its_first_step(tmp_path):
    copy = tmp_path / "undo.ps1"
    copy.write_bytes(handoff._redacted_undo_script("# x\r\nWrite-Output 'ran'\r\n", [], [], []).encode())
    done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(copy)],
                          capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    assert done.returncode != 0 and b"ran" not in done.stdout


def test_redacted_package_leaves_out_an_undo_script_that_is_not_utf8(tmp_path):
    state = tmp_path / "state"
    _write_run(state)
    (state / "Backups" / RUN / "undo.ps1").write_bytes("# computer: X".encode("utf-16"))
    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))
    assert "undo.ps1" not in files
    assert "\r\n  undo.ps1\r\nTieto" in files["README.txt"].decode("utf-8-sig")


def test_redacted_package_masks_this_pcs_profile_names_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff.redaction, "local_profile_names", lambda users_dir=None: ["Jan Novak"])
    state = tmp_path / "state"
    _write_run(state)
    reports = state / "Reports"
    (reports / f"{HOST}_{RUN}.json").unlink()
    (reports / f"{HOST}_{RUN}.html").write_text("<pre>PC\\Jan Novak</pre>", encoding="utf-8")
    (state / "Logs" / f"{RUN}.jsonl").write_bytes((
        json.dumps({"run_id": "r", "output": "User : DESKTOP-X\\Jan Novak\nLocalPath : C:\\Users\\Jan Novak"}) + "\n"
        + "torn Jan Novak\n").encode("utf-8"))

    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))

    assert files["report.html"].decode("utf-8") == "<pre>PC\\&lt;user&gt;</pre>"
    lines = files["audit_log.jsonl"].decode("utf-8").splitlines()
    assert json.loads(lines[0])["output"] == "User : DESKTOP-X\\<user>\nLocalPath : C:\\Users\\<user>"
    assert lines[1] == "torn <user>"


def test_redacted_package_masks_the_target_user_that_has_no_matching_profile_folder(tmp_path, monkeypatch):
    # G25: "AzureAD\\JanNovak" has the profile folder jan.novak - the name
    # recorded as the target user is masked in the audit log and report too.
    monkeypatch.setattr(handoff.redaction, "local_profile_names", lambda users_dir=None: ["jan.novak"])
    state = tmp_path / "state"
    _write_run(state)
    reports = state / "Reports"
    (reports / f"{HOST}_{RUN}.json").unlink()
    (reports / f"{HOST}_{RUN}.html").write_text("<p>AzureAD\\JanNovak</p>", encoding="utf-8")
    (state / "Logs" / f"{RUN}.jsonl").write_bytes((
        json.dumps({"run_id": "r", "output": "ok", "target_user": "AzureAD\\JanNovak",
                    "target_user_status": "different"}) + "\n").encode("utf-8"))

    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))

    assert files["report.html"].decode("utf-8") == "<p>AzureAD\\&lt;user&gt;</p>"
    [line] = files["audit_log.jsonl"].decode("utf-8").splitlines()
    assert json.loads(line)["target_user"] == "AzureAD\\<user>"


def test_package_without_redaction_is_byte_for_byte_the_run(tmp_path):
    state = tmp_path / "state"
    host, _ = _write_real_run(state)
    dest = handoff.build_handoff_zip(state, host, RUN, tmp_path / "out.zip")
    files = _zip_texts(dest)
    html_path, json_path = handoff.history.run_report_paths(state / "Reports", host, RUN)
    assert files["report.html"] == html_path.read_bytes()
    assert files["report.json"] == json_path.read_bytes()
    assert files["audit_log.jsonl"] == handoff.audit_log_path(state, RUN).read_bytes()
    assert b"5CD1234XYZ" in files["audit_log.jsonl"]
    assert "REDACTED" not in files["README.txt"].decode("utf-8-sig")


def test_redacted_package_falls_back_to_text_for_foreign_report_files(tmp_path):
    # A report JSON that is not what generate_report writes (older, hand
    # edited, broken) and a torn audit line are still redacted as text.
    state = tmp_path / "state"
    _write_run(state)
    reports = state / "Reports"
    (reports / f"{HOST}_{RUN}.html").write_text(
        "<html><pre>Path C:\\Users\\jnovak\\Desktop &amp; 192.168.1.23</pre></html>", encoding="utf-8")
    (reports / f"{HOST}_{RUN}.json").write_text("not json 192.168.1.23", encoding="utf-8")
    log = state / "Logs" / f"{RUN}.jsonl"
    log.write_bytes(b'{"run_id": "r", "output": "at 192.168.1.23"}\n{"torn": "C:\\\\Users\\\\jnovak\\\\x\n\xff\n')

    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))

    html_text = files["report.html"].decode("utf-8")
    assert html_text == "<html><pre>Path C:\\Users\\&lt;user&gt;\\Desktop &amp; &lt;ip&gt;</pre></html>"
    assert files["report.json"].decode("utf-8") == "not json <ip>"
    lines = files["audit_log.jsonl"].decode("utf-8").splitlines()
    assert lines[0] == '{"run_id": "r", "output": "at <ip>"}'
    assert lines[1] == '{"torn": "C:\\\\Users\\\\<user>\\\\x'
    assert len(lines) == 3


def test_hostname_that_looks_like_a_key_is_masked_as_the_computer_not_a_key(tmp_path):
    state = tmp_path / "state"
    host = "ABCD1-EFGH2"
    _write_run(state, host=host)
    (state / "Logs" / f"{RUN}.jsonl").write_bytes(
        b'{"run_id": "r", "hostname": "ABCD1-EFGH2", "output": "on ABCD1-EFGH2, key VK7JG-NPHTM-C97JM"}\n')
    files = _zip_texts(handoff.build_handoff_zip(state, host, RUN, tmp_path / "out.zip", redact=True))
    assert b'"hostname": "<pc>", "output": "on <pc>, key <key>"' in files["audit_log.jsonl"]
    assert host not in files["README.txt"].decode("utf-8-sig")
    assert "<pc>" in files["README.txt"].decode("utf-8-sig")


def test_diagnostics_readme_says_windows_reports_are_not_redacted(tmp_path, fake_reports):
    state = tmp_path / "state"
    _write_run(state)
    dest = handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", include_diagnostics=True, redact=True)
    files = _zip_texts(dest)
    readme = files["diagnostics/README.txt"].decode("utf-8-sig")
    assert "Redigovať pre klienta" in readme and "NEMENÍ" in readme
    assert "Redact for the client" in readme and "does NOT change" in readme
    # The Windows reports themselves go in untouched.
    assert files["diagnostics/systeminfo.csv"] == b"data-systeminfo"
    assert "Redact for the client" not in handoff.diagnostics_readme([], HOST, RUN)


def test_handoff_runner_passes_redact_through(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(handoff, "build_handoff_zip", lambda *a, **kw: captured.update(kw) or tmp_path / "x.zip")
    handoff.HandoffRunner(tmp_path, HOST, RUN, tmp_path / "x.zip", redact=True).run()
    assert captured["redact"] is True and captured["include_diagnostics"] is True


def test_scanner_logs_go_into_the_zip_but_not_the_tools_data(tmp_path):
    # Research G28: the raw log of an m24 scanner travels with the findings
    # parsed from it; KVRT's data folder (databases, quarantine) never does.
    state = tmp_path / "state"
    _write_run(state)
    job = state / "Backups" / RUN / "scanners" / "msert_scan"
    (job / "logs").mkdir(parents=True)
    (job / "logs" / "msert.log").write_text("Threat Detected: X in C:\\Users\\jan\\a.exe\n", encoding="utf-8")
    (job / "kvrt_data").mkdir()
    (job / "kvrt_data" / "base.dat").write_bytes(b"x")
    (job / "logs" / "huge.log").write_bytes(b"x" * (handoff.MAX_SCANNER_LOG_BYTES + 1))
    dest = tmp_path / "out.zip"

    handoff.build_handoff_zip(state, HOST, RUN, dest)
    assert "scanners/msert_scan/msert.log" in _names(dest)
    assert not [n for n in _names(dest) if "kvrt_data" in n or "huge" in n]

    handoff.build_handoff_zip(state, HOST, RUN, dest, redact=True)
    with zipfile.ZipFile(dest) as zf:
        redacted = zf.read("scanners/msert_scan/msert.log").decode("utf-8")
    assert "jan" not in redacted and "Threat Detected: X" in redacted

def test_scanner_logs_of_the_engines_runs_are_found_by_the_audit_log(tmp_path):
    from portablefix.audit_log import append_entry, make_entry

    state = tmp_path / "state"
    _write_run(state)
    for run in (RUN, "engine-1", "other"):
        logs = state / "Backups" / run / "scanners" / "kvrt_scan" / "logs"
        logs.mkdir(parents=True)
        (logs / "scan.log").write_text(run, encoding="utf-8")
    # The log lies on the stick: a name that leaves Backups\\<run> is ignored.
    for run in ("engine-1", "", "../Backups/other", "engine-1", RUN):
        entry = make_entry("m24", "kvrt_scan", "", 0, "", False, RUN)
        entry.engine_run = run
        append_entry(state, RUN, entry)

    names = [name for name, _ in handoff.package_sources(state, HOST, RUN) if name.startswith("scanners/")]
    assert names == ["scanners/kvrt_scan/scan.log", "scanners/engine-1/kvrt_scan/scan.log"]
    lines = (state / "Logs" / f"{RUN}.jsonl").read_text(encoding="utf-8").splitlines()
    assert ['"engine_run"' in line for line in lines] == [False, True, False, True, True, True]


def test_json_escaped_names_in_the_text_fallbacks_are_masked_whole(tmp_path):
    # A torn audit line / unparsable report.json is redacted as text: the
    # \uXXXX tail of "Jiří" stayed readable after <user>.
    from portablefix import handoff
    from portablefix.redaction import USER

    log = tmp_path / "run.jsonl"
    log.write_bytes(b'{"output": "C:\\\\Users\\\\Ji\\u0159\\u00ed\\\\x"' + b"\n")
    out = handoff._redacted_audit_log(log, [], []).decode("utf-8")
    assert "0159" not in out and f"{USER}" in out


def test_redacted_audit_log_re_hashes_the_metric_device_ids(tmp_path):
    # C2-7: the ids are sha256('PortableFix:' + serial) - the same disk had
    # the same id in every shop's bundle.
    import json

    from portablefix import handoff, report

    log = tmp_path / "run.jsonl"
    entry = {"run_id": "R1", "metrics": [{"name": "disk_wear", "device": "0123456789abcdef", "value": 3}]}
    log.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    out = json.loads(handoff._redacted_audit_log(log, [], []).decode("utf-8"))
    device = out["metrics"][0]["device"]
    assert device != "0123456789abcdef" and len(device) == 16
    # The same id as the client report of that run gets.
    metrics = [{"device": "0123456789abcdef"}]
    report.rehash_device_ids(metrics, "R1")
    assert metrics[0]["device"] == device


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"])
def test_scanner_logs_are_masked_in_every_encoding(tmp_path, encoding):
    # UTF-16 read as UTF-8 has a NUL between any two letters: no name matched.
    state = tmp_path / "state"
    _write_run(state)
    logs = state / "Backups" / RUN / "scanners" / "kvrt_scan" / "logs"
    logs.mkdir(parents=True)
    (logs / "scan.log").write_bytes("Threat in C:\\Users\\jnovak\\a.exe\r\n".encode(encoding))
    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))
    assert files["scanners/kvrt_scan/scan.log"] == b"Threat in C:\\Users\\<user>\\a.exe\n"


@pytest.mark.parametrize("encoding, mark", [("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"), ("utf-16-le", b"")])
def test_utf16_scanner_log_with_typographic_characters_is_kept_and_masked(encoding, mark):
    # Both bytes of these are printable ASCII (U+2026), or the low one is NUL (U+2500).
    text = "Scanning\u2026 \u2022 Tool\u2122 \u2500\u2500 C:\\Users\\jnovak\\a.exe"
    assert handoff._decode_scanner_log(mark + text.encode(encoding)) == text
    # A name in 8-bit text in between is still never let through, at either alignment.
    for foreign in (b" & jnovak ", b" & Jo ", b" &  Jo  ", b"& 10 "):
        foreign += b" " * (len(foreign) % 2)
        assert handoff._decode_scanner_log(mark + text.encode(encoding) + foreign) is None


def test_torn_audit_line_with_an_emoji_does_not_fail_the_redacted_package(tmp_path):
    # Half of an escaped surrogate pair cannot be encoded as UTF-8.
    state = tmp_path / "state"
    _write_run(state)
    (state / "Logs" / f"{RUN}.jsonl").write_bytes(b'{"output": "\\ud83d\\ude00 ok \\ud83d')
    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))
    assert files["audit_log.jsonl"].decode("utf-8") == '{"output": "\U0001f600 ok \ufffd\n'


_LE = "C:\\Users\\jnovak\\a.exe".encode("utf-16-le")
_BE = "C:\\Users\\jnovak\\a.exe".encode("utf-16-be")


@pytest.mark.parametrize("data", [
    _LE + b"\0\0", b"C:\\Users\\jnovak\0",
    # 8-bit text in between, also after a byte order mark.
    _LE + b"jnovak", b"\xff\xfe" + _LE + b"jnovak", b"\xfe\xff" + _BE + b"jnovak",
    # Shifted by an odd byte in the middle; the length stays even in the second of each.
    _LE[:8] + b"x" + _LE[8:], _LE[:8] + b"x" + _LE[8:] + b"\n",
    b"\xff\xfe" + _LE[:8] + b"x" + _LE[8:] + b"\n", b"\xfe\xff" + _BE[:8] + b"\0" + _BE[8:] + b"\n",
    # The wrong mark, half a surrogate pair, a legacy code page.
    b"\xff\xfe" + _BE, b"\xff\xfe" + _LE + b"\x01\xd8", "C:\\Users\\Ji\u0159\u00ed".encode("cp1250"),
])
def test_scanner_log_that_is_not_readable_text_is_left_out_of_a_redacted_package(tmp_path, data):
    state = tmp_path / "state"
    _write_run(state)
    logs = state / "Backups" / RUN / "scanners" / "kvrt_scan" / "logs"
    logs.mkdir(parents=True)
    (logs / "scan.log").write_bytes(data)
    arcname = "scanners/kvrt_scan/scan.log"
    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "out.zip", redact=True))
    assert arcname not in files
    readme = files["README.txt"].decode("utf-8-sig")
    assert "Files left out" in readme and arcname in readme
    # The technician's own package has it, and says nothing about it.
    files = _zip_texts(handoff.build_handoff_zip(state, HOST, RUN, tmp_path / "plain.zip"))
    assert arcname in files and "Files left out" not in files["README.txt"].decode("utf-8-sig")

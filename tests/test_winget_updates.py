import io
import os
import subprocess
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest

from portablefix import executor, winget_updates
from portablefix.executor import ProcessCanceller
from portablefix.paths import system_tool
from portablefix.winget_updates import (
    OutdatedPackage,
    WingetScanError,
    WingetScanRunner,
    UpdateCancelled,
    WingetUpdateRunner,
    export_package_list,
    import_package_ids,
    list_outdated_packages,
    parse_winget_upgrade_table,
    update_package,
)


@pytest.fixture(autouse=True)
def _winget_is_installed(request, monkeypatch):
    # The update path no longer falls back to a bare "winget" (research S1),
    # so the mocked-Popen tests must not depend on the runner having one.
    # Not elevated unless a test says so (CI runners are administrators).
    monkeypatch.setattr(winget_updates.elevation, "is_admin", lambda: False)
    if not request.node.name.startswith("test_find_winget_executable"):
        monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: r"C:\winget.exe")


_SAMPLE_TABLE = (
    "Name                    Id                                Version      Available    Source\n"
    "------------------------------------------------------------------------------------------\n"
    "AnyDesk                 AnyDeskSoftwareGmbH.AnyDesk       9.6.11       9.7.15       winget\n"
    "CPUID CPU-Z             CPUID.CPU-Z                       2.20         3.01         winget\n"
    "Docker Desktop          Docker.DockerDesktop              4.88.1       4.90.0       winget\n"
    "4 upgrades available.\n"
)


def test_parse_winget_upgrade_table_extracts_rows():
    packages = parse_winget_upgrade_table(_SAMPLE_TABLE)
    assert len(packages) == 3
    first = packages[0]
    assert first.name == "AnyDesk"
    assert first.id == "AnyDeskSoftwareGmbH.AnyDesk"
    assert first.installed_version == "9.6.11"
    assert first.available_version == "9.7.15"
    assert first.source == "winget"


def test_parse_winget_upgrade_table_stops_at_summary_line():
    packages = parse_winget_upgrade_table(_SAMPLE_TABLE)
    assert all("upgrades available" not in p.name for p in packages)


def test_parse_winget_upgrade_table_handles_names_with_spaces():
    packages = parse_winget_upgrade_table(_SAMPLE_TABLE)
    names = {p.name for p in packages}
    assert "CPUID CPU-Z" in names
    assert "Docker Desktop" in names


def test_parse_winget_upgrade_table_empty_when_no_updates():
    text = "No installed package found matching input criteria.\n"
    assert parse_winget_upgrade_table(text) == []


def test_parse_winget_upgrade_table_empty_when_no_header_found():
    assert parse_winget_upgrade_table("some unrelated error text\n") == []


def test_update_package_includes_unknown_version_packages():
    # winget refuses to upgrade a package whose currently-installed version
    # it can't determine unless --include-unknown is passed - the scan
    # command already used it, the actual upgrade call must too, or every
    # such package fails with "This package's version number cannot be
    # determined" even though the scan found a real update for it.
    package = OutdatedPackage(name="Some App", id="Some.Package", installed_version="1", available_version="2", source="winget")
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=_fake_process(0, "")) as mock_popen:
        update_package(package)
    args = mock_popen.call_args[0][0]
    assert "--include-unknown" in args


def _fake_process(returncode: int, output: str) -> MagicMock:
    # What run_bounded reads: a text stdout, stderr merged into it, wait().
    process = MagicMock()
    process.stdout, process.stderr = io.StringIO(output), None
    process.wait.return_value = process.returncode = returncode
    return process


def test_update_package_retries_with_location_when_required():
    package = OutdatedPackage(name="Battle.net", id="Blizzard.BattleNet", installed_version="1", available_version="2", source="winget")
    # Matched by winget's exit code, not its (localized) message.
    fail_process = _fake_process(0x8A15005F, "Je potrebné zadať umiestnenie inštalácie.")
    ok_process = _fake_process(0, "Successfully installed")
    fake_program = type("P", (), {"name": "Battle.net", "install_location": r"C:\Games\Battle.net"})()
    with patch("portablefix.winget_updates.subprocess.Popen", side_effect=[fail_process, ok_process]) as mock_popen, \
         patch("portablefix.uninstaller.list_installed_programs", return_value=[fake_program]):
        ok, output, _ = update_package(package)
    assert ok is True
    assert output == "Successfully installed"
    second_call_args = mock_popen.call_args_list[1][0][0]
    assert "--location" in second_call_args
    assert r"C:\Games\Battle.net" in second_call_args


def test_update_package_does_not_retry_when_no_install_location_found():
    package = OutdatedPackage(name="Mystery App", id="Mystery.App", installed_version="1", available_version="2", source="winget")
    fail_process = _fake_process(0x8A15005F, "Install location is required by the package but it was not provided")
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=fail_process) as mock_popen, \
         patch("portablefix.uninstaller.list_installed_programs", return_value=[]):
        ok, _, _ = update_package(package)
    assert ok is False
    assert mock_popen.call_count == 1


def test_update_package_does_not_retry_on_a_message_match_alone():
    package = OutdatedPackage(name="Mystery App", id="Mystery.App", installed_version="1", available_version="2", source="winget")
    fail_process = _fake_process(1, "Install location is required by the package but it was not provided")
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=fail_process) as mock_popen:
        ok, _, _ = update_package(package)
    assert ok is False and mock_popen.call_count == 1


def test_update_output_is_decoded_as_utf8():
    # The progress bar (U+2588) is undefined in cp1250: decoded strictly in
    # the reader thread it came back as None, an empty failure reason.
    package = OutdatedPackage(name="App", id="App.App", installed_version="1", available_version="2", source="winget")
    captured = {}

    def fake_popen(args, **kwargs):
        captured.update(kwargs)
        raw = "█ done".encode("utf-8")
        text = raw.decode(kwargs.get("encoding") or "cp1250", errors=kwargs.get("errors", "strict"))
        return _fake_process(0, text)

    with patch("portablefix.winget_updates.subprocess.Popen", side_effect=fake_popen):
        ok, output, _ = update_package(package)
    assert ok is True and output == "█ done"
    assert "â" not in output and captured["encoding"] == "utf-8"


def test_run_winget_upgrade_kills_process_tree_on_timeout():
    # winget can spawn a child installer/MSI that outlives winget.exe -
    # killing just the immediate process on timeout leaves that child
    # running and possibly holding a file lock. taskkill /T must be used
    # to reap the whole tree instead of relying on subprocess's own
    # single-process kill.
    package = OutdatedPackage(name="Slow App", id="Slow.App", installed_version="1", available_version="2", source="winget")
    process = _fake_process(None, "")
    process.pid = 4242
    process.wait.side_effect = subprocess.TimeoutExpired(cmd="winget", timeout=1)
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=process), \
         patch("portablefix.winget_updates.subprocess.run") as mock_taskkill:
        ok, output, _ = update_package(package, timeout_sec=1)
    assert ok is False
    assert output == "Update timed out."
    taskkill_args = mock_taskkill.call_args[0][0]
    assert taskkill_args == [system_tool("taskkill"), "/F", "/T", "/PID", "4242"]


def test_winget_update_runner_request_stop_skips_remaining_packages():
    # A scan/update runner that main_window.py can't tell closeEvent about
    # (they used to live on the panel QWidget, not self) left the app
    # process alive indefinitely on quit, which silently broke the in-app
    # "restart to install update" flow (the swap script gives up waiting
    # for this process to exit and just relaunches the old version).
    # request_stop() lets closeEvent bound the wait to at most one more
    # package's worst case instead of the whole remaining batch.
    packages = [
        OutdatedPackage(name="A", id="A.A", installed_version="1", available_version="2", source="winget"),
        OutdatedPackage(name="B", id="B.B", installed_version="1", available_version="2", source="winget"),
    ]
    runner = WingetUpdateRunner(packages)
    runner.request_stop()
    with patch("portablefix.winget_updates.update_package") as mock_update:
        runner.run()
    mock_update.assert_not_called()


def test_update_package_returns_wingets_exit_code_and_its_reason():
    from portablefix.winget_updates import update_failure_reason

    package = OutdatedPackage(name="Docker Desktop", id="Docker.DockerDesktop", installed_version="4.96.0", available_version="4.99.0", source="winget")
    process = _fake_process(0x8A15002B, "No applicable upgrade found.")
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=process):
        ok, _, code = update_package(package)
    assert ok is False and code == 0x8A15002B
    assert update_failure_reason(code) == "not_applicable"
    # The signed form of the same HRESULT, an installer failure, an unnamed code, a timeout.
    assert update_failure_reason(-1978335189) == "not_applicable"
    assert update_failure_reason(0x8A150006) == "installer_failed"
    assert update_failure_reason(0x8A150011) == "hash_mismatch"
    assert update_failure_reason(1) == "" and update_failure_reason(None) == ""


def test_winget_update_runner_continues_after_a_failed_package():
    packages = [
        OutdatedPackage(name=n, id=f"{n}.{n}", installed_version="1", available_version="2", source="winget")
        for n in ("A", "B", "C")
    ]
    results = {"A.A": (False, "Installer failed with exit code: 1", 0x8A150006), "B.B": (False, "Update timed out.", None),
               "C.C": (True, "Successfully installed", 0)}
    runner = WingetUpdateRunner(packages)
    finished, done = [], []
    runner.package_finished.connect(lambda *args: finished.append(args))
    runner.all_finished.connect(lambda: done.append(True))
    with patch("portablefix.winget_updates.update_package", side_effect=lambda p, **k: results[p.id]):
        runner.run()
    assert finished == [(pid, *results[pid]) for pid in ("A.A", "B.B", "C.C")]
    assert done == [True]


def test_parse_winget_upgrade_table_skips_blank_rows_and_dashes():
    text = (
        "Name    Id             Version   Available   Source\n"
        "-----------------------------------------------------\n"
        "\n"
    )
    assert parse_winget_upgrade_table(text) == []


def test_export_then_import_package_list_round_trip(tmp_path):
    packages = [
        OutdatedPackage(name="AnyDesk", id="AnyDeskSoftwareGmbH.AnyDesk", installed_version="1", available_version="2", source="winget"),
        OutdatedPackage(name="CPUID CPU-Z", id="CPUID.CPU-Z", installed_version="1", available_version="2", source="winget"),
    ]
    path = tmp_path / "packages.json"
    export_package_list(packages, path)
    imported_ids = import_package_ids(path)
    assert imported_ids == {"AnyDeskSoftwareGmbH.AnyDesk", "CPUID.CPU-Z"}


def test_import_package_ids_rejects_a_non_list_root(tmp_path):
    path = tmp_path / "packages.json"
    path.write_text("42", encoding="utf-8")
    with pytest.raises(ValueError):
        import_package_ids(path)


def test_import_package_ids_ignores_malformed_entries(tmp_path):
    path = tmp_path / "packages.json"
    path.write_text('[{"id": "Good.Id"}, "not a dict", {"name": "no id"}]', encoding="utf-8")
    assert import_package_ids(path) == {"Good.Id"}


# --- G16: language-independent parsing ------------------------------------
# The same seven packages as winget prints them on English, German and
# Slovak Windows. Only the labels change - and with them every column
# width. The Slovak "K dispozícii" label has a space in it and is followed
# by a single padding space, the hardest case for a header-driven split.
# Each fixture starts with the "\r"-separated spinner frames winget draws
# while it searches and ends with its localized summary line.
_SPINNER = "   - \r   \\ \r   | \r   / \r"

_FIXTURE_EN = _SPINNER + (
    "Name                     Id                          Version    Available  Source\n"
    "----------------------------------------------------------------------------------\n"
    "AnyDesk                  AnyDeskSoftwareGmbH.AnyDesk 9.6.11     9.7.15     winget\n"
    "CPUID CPU-Z              CPUID.CPU-Z                 2.20       3.01       winget\n"
    "Mozilla Firefox (x64 sk) Mozilla.Firefox.sk          128.0.3    131.0      winget\n"
    "Notepad++ (64-bit x64)   Notepad++.Notepad++         < 8.6.9    8.7        winget\n"
    "PDF Čítač Ďalší          Example.PdfReader           1.0        1.2        winget\n"
    "微信                     Tencent.WeChat              3.9.10     3.9.12     winget\n"
    "Microsoft Teams          XP8BT8DW290MPQ              24193.1805 24243.1309 msstore\n"
    "7 upgrades available.\n"
)

_FIXTURE_DE = _SPINNER + (
    "Name                     ID                          Version    Verfügbar  Quelle\n"
    "----------------------------------------------------------------------------------\n"
    "AnyDesk                  AnyDeskSoftwareGmbH.AnyDesk 9.6.11     9.7.15     winget\n"
    "CPUID CPU-Z              CPUID.CPU-Z                 2.20       3.01       winget\n"
    "Mozilla Firefox (x64 sk) Mozilla.Firefox.sk          128.0.3    131.0      winget\n"
    "Notepad++ (64-bit x64)   Notepad++.Notepad++         < 8.6.9    8.7        winget\n"
    "PDF Čítač Ďalší          Example.PdfReader           1.0        1.2        winget\n"
    "微信                     Tencent.WeChat              3.9.10     3.9.12     winget\n"
    "Microsoft Teams          XP8BT8DW290MPQ              24193.1805 24243.1309 msstore\n"
    "7 Aktualisierungen verfügbar.\n"
)

_FIXTURE_SK = _SPINNER + (
    "Názov                    ID                          Verzia     K dispozícii Zdroj\n"
    "------------------------------------------------------------------------------------\n"
    "AnyDesk                  AnyDeskSoftwareGmbH.AnyDesk 9.6.11     9.7.15       winget\n"
    "CPUID CPU-Z              CPUID.CPU-Z                 2.20       3.01         winget\n"
    "Mozilla Firefox (x64 sk) Mozilla.Firefox.sk          128.0.3    131.0        winget\n"
    "Notepad++ (64-bit x64)   Notepad++.Notepad++         < 8.6.9    8.7          winget\n"
    "PDF Čítač Ďalší          Example.PdfReader           1.0        1.2          winget\n"
    "微信                     Tencent.WeChat              3.9.10     3.9.12       winget\n"
    "Microsoft Teams          XP8BT8DW290MPQ              24193.1805 24243.1309   msstore\n"
    "K dispozícii je 7 inovácií.\n"
)

_EXPECTED = [
    OutdatedPackage("AnyDesk", "AnyDeskSoftwareGmbH.AnyDesk", "9.6.11", "9.7.15", "winget"),
    OutdatedPackage("CPUID CPU-Z", "CPUID.CPU-Z", "2.20", "3.01", "winget"),
    OutdatedPackage("Mozilla Firefox (x64 sk)", "Mozilla.Firefox.sk", "128.0.3", "131.0", "winget"),
    OutdatedPackage("Notepad++ (64-bit x64)", "Notepad++.Notepad++", "< 8.6.9", "8.7", "winget"),
    OutdatedPackage("PDF Čítač Ďalší", "Example.PdfReader", "1.0", "1.2", "winget"),
    OutdatedPackage("微信", "Tencent.WeChat", "3.9.10", "3.9.12", "winget"),
    OutdatedPackage("Microsoft Teams", "XP8BT8DW290MPQ", "24193.1805", "24243.1309", "msstore"),
]


@pytest.mark.parametrize("fixture", [_FIXTURE_EN, _FIXTURE_DE, _FIXTURE_SK], ids=["en", "de", "sk"])
def test_parse_gives_identical_results_in_english_german_and_slovak(fixture):
    # The old parser looked for "Name"/"Id"/"Available" and returned [] on
    # German ("ID", "Verfügbar") and Slovak ("Názov") output - which the
    # panel then showed as "no updates", a false all-clear.
    assert parse_winget_upgrade_table(fixture) == _EXPECTED


def test_parse_does_not_split_a_header_label_that_contains_a_space():
    by_id = {p.id: p for p in parse_winget_upgrade_table(_FIXTURE_SK)}
    assert by_id["AnyDeskSoftwareGmbH.AnyDesk"].available_version == "9.7.15"
    assert by_id["AnyDeskSoftwareGmbH.AnyDesk"].source == "winget"


def test_parse_ignores_ansi_escape_sequences():
    text = "\x1b[2K\x1b[0G" + _FIXTURE_DE.replace("AnyDesk   ", "\x1b[0mAnyDesk   ", 1)
    assert parse_winget_upgrade_table(text) == _EXPECTED


def test_parse_handles_a_table_without_a_source_column():
    text = (
        "Nom        ID            Version Disponible\n"
        "-------------------------------------------\n"
        "Some App   Some.App      1.0     2.0\n"
    )
    assert parse_winget_upgrade_table(text) == [OutdatedPackage("Some App", "Some.App", "1.0", "2.0", "")]


def test_parse_stops_before_the_explicit_targeting_table():
    # winget prints a second table (packages that need explicit targeting)
    # after an explanatory line - its header must never become a package.
    text = _FIXTURE_EN.replace("7 upgrades available.\n", (
        "7 upgrades available.\n"
        "Nasledujúce balíky majú k dispozícii inováciu, ale vyžadujú explicitné zacielenie:\n"
        "Name     Id          Version Available Source\n"
        "---------------------------------------------\n"
        "Pinned   Pinned.App  1.0     2.0       winget\n"
    ))
    assert parse_winget_upgrade_table(text) == _EXPECTED


def test_parse_reports_whether_a_table_was_printed():
    assert winget_updates._parse_upgrade_output("Nenašiel sa žiadny nainštalovaný balík.\n") == (False, [])
    assert winget_updates._parse_upgrade_output(_FIXTURE_SK)[0] is True


# --- G16: scan states ------------------------------------------------------


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["winget"], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def cli_only(monkeypatch):
    """winget found, no Microsoft.WinGet.Client module - the CLI path."""
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: r"C:\winget.exe")
    monkeypatch.setattr(winget_updates, "_scan_with_powershell_module", lambda timeout, canceller=None: None)


def _scan_with(monkeypatch, result=None, side_effect=None):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if side_effect is not None:
            raise side_effect
        return result

    monkeypatch.setattr(winget_updates.subprocess, "run", fake_run)
    # The module scan goes through paths.run_powershell -> run_bounded.
    monkeypatch.setattr("portablefix.paths.run_bounded", fake_run)
    return calls


def test_scan_reports_winget_missing_as_unavailable_not_as_no_updates(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: None)
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("unavailable", "not_found")


def test_scan_reports_a_winget_that_cannot_start_as_unavailable(monkeypatch, cli_only):
    # App Installer's alias present but the package not registered for this
    # account: launching it fails with an OSError.
    _scan_with(monkeypatch, side_effect=OSError(1920, "The file cannot be accessed by the system"))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("unavailable", "cannot_start")


def test_scan_reports_missing_app_installer_dependencies_as_unavailable(monkeypatch, cli_only):
    _scan_with(monkeypatch, _completed(0xC0000135))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert info.value.kind == "unavailable"
    assert info.value.exit_code_hex == "0xC0000135"


@pytest.mark.parametrize("code", [0x8A15000F, 0x8A15000F - 2**32], ids=["unsigned", "signed"])
def test_scan_failure_carries_the_exit_code_in_hex(monkeypatch, cli_only, code):
    _scan_with(monkeypatch, _completed(code, "Zlyhanie pri otváraní zdroja.\n"))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("error", "sources")
    assert info.value.exit_code_hex == "0x8A15000F"
    assert "Zlyhanie pri otváraní zdroja." in info.value.detail


def test_scan_failure_with_an_unknown_code_is_a_plain_failure(monkeypatch, cli_only):
    _scan_with(monkeypatch, _completed(0x8A150001))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason, info.value.exit_code_hex) == ("error", "failed", "0x8A150001")


def test_scan_failure_on_an_old_app_installer_says_so(monkeypatch, cli_only):
    _scan_with(monkeypatch, _completed(0x8A150002))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert info.value.reason == "outdated"


def test_scan_failure_keeps_the_rows_winget_still_listed(monkeypatch, cli_only):
    # One source failed (msstore), the other still answered: the rows are
    # real updates and must not disappear behind the error.
    _scan_with(monkeypatch, _completed(0x8A15004B, _FIXTURE_SK))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert info.value.packages == _EXPECTED


def test_scan_timeout_is_a_failure(monkeypatch, cli_only):
    _scan_with(monkeypatch, side_effect=subprocess.TimeoutExpired(cmd="winget", timeout=60))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("error", "timeout")


@pytest.mark.parametrize("code", [0, 0x8A150014, 0x8A15002B])
def test_scan_without_a_table_is_a_real_no_updates(monkeypatch, cli_only, code):
    _scan_with(monkeypatch, _completed(code, "Nenašiel sa žiadny nainštalovaný balík zodpovedajúci kritériám.\n"))
    assert list_outdated_packages() == []


def test_scan_with_a_table_it_cannot_read_is_a_failure_not_no_updates(monkeypatch, cli_only):
    unreadable = (
        "Name Id Version Available Source\n"
        "--------------------------------\n"
        "garbled row without any columns\n"
    )
    _scan_with(monkeypatch, _completed(0, unreadable))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("error", "unparsed")


def test_scan_decodes_winget_output_as_utf8(monkeypatch, cli_only):
    # Decoding as the ANSI code page turned "Názov"/"Čítač" into mojibake
    # of a different length, shifting every column after it.
    calls = _scan_with(monkeypatch, _completed(0, _FIXTURE_SK))
    assert list_outdated_packages() == _EXPECTED
    args, kwargs = calls[0]
    assert args[0] == r"C:\winget.exe"
    assert kwargs["encoding"] == "utf-8"
    assert "--include-unknown" in args and "--accept-source-agreements" in args


def test_scan_prefers_the_winget_client_module_when_it_answers(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: r"C:\winget.exe")
    monkeypatch.setattr(winget_updates, "_scan_with_powershell_module", lambda timeout, canceller=None: _EXPECTED[:1])
    calls = _scan_with(monkeypatch, _completed(0, _FIXTURE_EN))
    assert list_outdated_packages() == _EXPECTED[:1]
    assert calls == []


def test_scan_budget_stays_inside_the_close_wait(monkeypatch):
    # closeEvent waits 65 s for the scan runner; module + CLI must fit.
    assert winget_updates._MODULE_SCAN_TIMEOUT_SEC < winget_updates._SCAN_TIMEOUT_SEC <= 60
    seen = {}
    clock = {"now": 1000.0}

    def module(timeout, canceller=None):
        # A module that hangs until its own timeout kills it.
        seen["module"] = timeout
        clock["now"] += timeout
        return None

    def cli(exe, timeout, canceller=None):
        seen["cli"] = timeout
        return []

    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: "winget")
    monkeypatch.setattr(winget_updates, "_scan_with_powershell_module", module)
    monkeypatch.setattr(winget_updates, "_scan_with_cli", cli)
    monkeypatch.setattr(winget_updates.time, "monotonic", lambda: clock["now"])
    list_outdated_packages()
    assert seen["module"] + seen["cli"] <= winget_updates._SCAN_TIMEOUT_SEC


@pytest.mark.parametrize("stdout, expected", [
    ('[{"Name":"Čítač","Id":"Example.PdfReader","InstalledVersion":"1.0","Available":"1.2","Source":"winget"}]',
     [OutdatedPackage("Čítač", "Example.PdfReader", "1.0", "1.2", "winget")]),
    ('{"Name":"A","Id":"A.A","InstalledVersion":"1","Available":"2","Source":"winget"}',
     [OutdatedPackage("A", "A.A", "1", "2", "winget")]),
    ("[]", []),
    ("", []),
])
def test_module_scan_reads_the_json(monkeypatch, stdout, expected):
    _scan_with(monkeypatch, _completed(0, stdout))
    assert winget_updates._scan_with_powershell_module(5) == expected


@pytest.mark.parametrize("result", [_completed(3), _completed(4), _completed(0, "not json")])
def test_module_scan_falls_back_when_the_module_is_missing_or_fails(monkeypatch, result):
    _scan_with(monkeypatch, result)
    assert winget_updates._scan_with_powershell_module(5) is None


def test_find_winget_executable_uses_path_first(monkeypatch):
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: r"C:\Tools\winget.exe")
    assert winget_updates.find_winget_executable() == r"C:\Tools\winget.exe"


def test_find_winget_executable_finds_the_alias_outside_path(monkeypatch, tmp_path):
    # Elevated sessions often lack WindowsApps on PATH although App
    # Installer is installed - that must not read as "winget missing".
    alias = tmp_path / "Microsoft" / "WindowsApps" / "winget.exe"
    alias.parent.mkdir(parents=True)
    alias.write_bytes(b"")
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ProgramFiles", raising=False)
    assert winget_updates.find_winget_executable() == str(alias)


def test_find_winget_executable_picks_the_newest_app_installer_package(monkeypatch, tmp_path):
    for version in ("1.9.25200.0", "1.25.340.0", "1.21.3482.0"):
        folder = tmp_path / "WindowsApps" / f"Microsoft.DesktopAppInstaller_{version}_x64__8wekyb3d8bbwe"
        folder.mkdir(parents=True)
        (folder / "winget.exe").write_bytes(b"")
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: None)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert "1.25.340.0" in winget_updates.find_winget_executable()


def test_find_winget_executable_none_when_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert winget_updates.find_winget_executable() is None


def test_find_winget_executable_ignores_a_winget_in_the_working_directory(monkeypatch, tmp_path):
    # Research S1: which() tries the working directory (the stick's root)
    # first and answers ".\\winget.exe" - that one must never run elevated.
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: r".\winget.exe")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert winget_updates.find_winget_executable() is None


def _elevated_layout(monkeypatch, tmp_path):
    monkeypatch.setattr(winget_updates.sys, "platform", "win32")
    monkeypatch.setattr(winget_updates.elevation, "is_admin", lambda: True)
    # Both user-writable: a PATH entry (even one named like Program Files)
    # and the per-user alias.
    monkeypatch.setattr(winget_updates.shutil, "which", lambda name: str(tmp_path / "PF" / "Tools" / "winget.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user"))
    alias = tmp_path / "user" / "Microsoft" / "WindowsApps" / "winget.exe"
    alias.parent.mkdir(parents=True)
    alias.write_bytes(b"")
    # The real ACL check is tested in test_paths.py.
    monkeypatch.setattr(winget_updates.paths, "admin_only", lambda path: True)
    # Program Files comes from HKLM; %ProgramFiles% is inherited from the
    # user's environment and points at a planted "package".
    monkeypatch.setattr(winget_updates, "_registry_program_files", lambda: str(tmp_path / "PF"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "planted"))
    decoy = tmp_path / "planted" / "WindowsApps" / "Microsoft.DesktopAppInstaller_9.9.9.9_x64__8wekyb3d8bbwe"
    decoy.mkdir(parents=True)
    (decoy / "winget.exe").write_bytes(b"")


def test_find_winget_executable_elevated_uses_only_the_newest_app_installer_package(monkeypatch, tmp_path):
    _elevated_layout(monkeypatch, tmp_path)
    for version in ("1.9.25200.0", "1.25.340.0"):
        folder = tmp_path / "PF" / "WindowsApps" / f"Microsoft.DesktopAppInstaller_{version}_x64__8wekyb3d8bbwe"
        folder.mkdir(parents=True)
        (folder / "winget.exe").write_bytes(b"")
    assert "1.25.340.0" in winget_updates.find_winget_executable()


@pytest.mark.parametrize("writable", ["WindowsApps", "Microsoft.DesktopAppInstaller_1.25.340.0_x64__8wekyb3d8bbwe", "winget.exe"])
def test_find_winget_executable_elevated_refuses_a_package_others_can_change(monkeypatch, tmp_path, writable):
    _elevated_layout(monkeypatch, tmp_path)
    folder = tmp_path / "PF" / "WindowsApps" / "Microsoft.DesktopAppInstaller_1.25.340.0_x64__8wekyb3d8bbwe"
    folder.mkdir(parents=True)
    (folder / "winget.exe").write_bytes(b"")
    monkeypatch.setattr(winget_updates.paths, "admin_only", lambda path: os.path.basename(path) != writable)
    with pytest.raises(winget_updates.WingetScanError) as error:
        winget_updates.find_winget_executable()
    assert (error.value.kind, error.value.reason) == ("unavailable", "unsafe")
    assert error.value.detail.endswith(writable)
    # An update or install run reports it as a failed package, not a crash.
    ok, output, code = winget_updates.update_package(OutdatedPackage("App", "Vendor.App", "1.0", "2.0", "winget"))
    assert not ok and code is None and "without administrator rights" in output


def test_find_winget_executable_elevated_never_trusts_path_or_the_user_alias(monkeypatch, tmp_path):
    # Research S1: both are writable by the user's non-elevated processes.
    _elevated_layout(monkeypatch, tmp_path)
    assert winget_updates.find_winget_executable() is None


def test_find_winget_executable_elevated_without_the_registry_value_is_none(monkeypatch, tmp_path):
    # No falling back to %ProgramFiles% from the environment.
    _elevated_layout(monkeypatch, tmp_path)
    monkeypatch.setattr(winget_updates, "_registry_program_files", lambda: None)
    assert winget_updates.find_winget_executable() is None


def test_registry_program_files_is_the_real_program_files(monkeypatch):
    if winget_updates.sys.platform != "win32":
        pytest.skip("Windows registry")
    monkeypatch.setenv("ProgramFiles", r"C:\planted")
    value = winget_updates._registry_program_files()
    assert value and os.path.isdir(value) and value != r"C:\planted"


def test_update_without_winget_never_starts_a_bare_winget(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: None)
    package = OutdatedPackage(name="App", id="Some.App", installed_version="1", available_version="2", source="winget")
    with patch("portablefix.winget_updates.subprocess.Popen") as popen:
        ok, _, code = update_package(package)
    assert not ok and code is None
    popen.assert_not_called()


def test_update_uses_the_winget_the_scan_found(monkeypatch):
    package = OutdatedPackage(name="A", id="A.A", installed_version="1", available_version="2", source="winget")
    exe = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\winget.exe"
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: exe)
    # Linux has no CREATE_NEW_PROCESS_GROUP; the flag value is irrelevant here.
    monkeypatch.setattr(winget_updates.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=_fake_process(0, "")) as mock_popen:
        update_package(package)
    assert mock_popen.call_args[0][0][0] == exe


def _collect_runner_signals(runner):
    got = {"finished": [], "failed": []}
    runner.scan_finished.connect(lambda packages: got["finished"].append(packages))
    runner.scan_failed.connect(lambda error: got["failed"].append(error))
    return got


def test_scan_runner_emits_scan_failed_for_an_unavailable_winget(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: None)
    runner = WingetScanRunner()
    got = _collect_runner_signals(runner)
    runner.run()
    assert got["finished"] == []
    assert [(e.kind, e.reason) for e in got["failed"]] == [("unavailable", "not_found")]


def test_scan_runner_turns_an_unexpected_crash_into_a_failed_scan(monkeypatch):
    def boom(**_):
        raise ValueError("bad")

    monkeypatch.setattr(winget_updates, "list_outdated_packages", boom)
    runner = WingetScanRunner()
    got = _collect_runner_signals(runner)
    runner.run()
    assert [(e.kind, e.reason) for e in got["failed"]] == [("error", "failed")]
    assert "ValueError" in got["failed"][0].detail


def test_scan_runner_emits_the_packages_on_success(monkeypatch):
    monkeypatch.setattr(winget_updates, "list_outdated_packages", lambda **_: _EXPECTED)
    runner = WingetScanRunner()
    got = _collect_runner_signals(runner)
    runner.run()
    assert got == {"finished": [_EXPECTED], "failed": []}


# --- G16: the Microsoft.WinGet.Client script, run in real PowerShell ------


def _powershell_or_skip() -> str:
    import shutil

    exe = os.environ.get("PORTABLEFIX_TEST_PWSH") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("no PowerShell available")
    return exe


def test_module_scan_script_parses_without_errors():
    exe = _powershell_or_skip()
    check = (
        "$e = $null; [System.Management.Automation.Language.Parser]::ParseInput($env:PF_SCRIPT, [ref]$null, [ref]$e) | Out-Null; "
        "if ($e.Count) { $e | ForEach-Object { $_.Message }; exit 1 }"
    )
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", check],
        capture_output=True, text=True, timeout=60, env={**os.environ, "PF_SCRIPT": winget_updates._MODULE_SCAN_SCRIPT},
    )
    assert result.returncode == 0, result.stdout + result.stderr


# Functions win over cmdlets in command lookup; the guard refuses to run
# the script (exit 97) unless each name really resolves to the stub.
_MODULE_STUBS = (
    "function Get-Module { param([switch] $ListAvailable, [string] $Name) [pscustomobject]@{ Name = $Name } }; "
    "function Import-Module { param([string] $Name) }; "
    "function Get-WinGetPackage { "
    "[pscustomobject]@{ Name = 'PDF Čítač'; Id = 'Example.PdfReader'; InstalledVersion = '1.0'; "
    "AvailableVersions = @('1.2', '1.1'); IsUpdateAvailable = $true; Source = 'winget' }; "
    "[pscustomobject]@{ Name = 'Current'; Id = 'Current.App'; InstalledVersion = '5.0'; "
    "AvailableVersions = @(); IsUpdateAvailable = $false; Source = 'winget' } }; "
    "foreach ($n in 'Get-Module', 'Import-Module', 'Get-WinGetPackage') { "
    "if ((Get-Command $n).CommandType -ne 'Function') { exit 97 } }; "
)


def test_module_scan_script_lists_only_packages_with_an_update(monkeypatch):
    exe = _powershell_or_skip()
    monkeypatch.setattr("portablefix.paths.powershell_executable", lambda: exe)
    monkeypatch.setattr(winget_updates, "_MODULE_SCAN_SCRIPT", _MODULE_STUBS + winget_updates._MODULE_SCAN_SCRIPT)
    assert winget_updates._scan_with_powershell_module(60) == [
        OutdatedPackage("PDF Čítač", "Example.PdfReader", "1.0", "1.2", "winget"),
    ]


def test_module_scan_script_exits_3_without_the_module():
    exe = _powershell_or_skip()
    stub = "function Get-Module { param([switch] $ListAvailable, [string] $Name) }; "
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", stub + winget_updates._MODULE_SCAN_SCRIPT],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 3, result.stdout + result.stderr


def test_parse_treats_prose_above_a_dashed_line_as_an_unreadable_table():
    # Any text with a dashed line under it is "a table" - one whose header
    # is a sentence must end as unreadable (a failed scan), not as "no
    # updates", and without trying every split of a long sentence.
    prose = " ".join(f"slovo{i}" for i in range(40))
    text = prose + "\n" + "-" * 40 + "\nAnyDesk  AnyDesk.AnyDesk  1.0  2.0  winget\n"
    assert winget_updates._parse_upgrade_output(text) == (True, [])


def _winget_table(header: list[str], rows: list[list[str]], summary: str) -> str:
    # The way winget lays a table out: each column padded to its widest
    # value, one space between columns, a dashed line as wide as the table.
    widths = [max(len(r[i]) for r in [header] + rows) for i in range(len(header))]

    def line(cells):
        return " ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    lines = [line(header), "-" * len(line(header))] + [line(r) for r in rows] + [summary]
    return "\n".join(lines) + "\n"


_HEADERS = {
    "en": ["Name", "Id", "Version", "Available", "Source"],
    "de": ["Name", "ID", "Version", "Verfügbar", "Quelle"],
    "sk": ["Názov", "ID", "Verzia", "K dispozícii", "Zdroj"],
}
_UNKNOWN_ROWS = [
    ["Zoom", "Zoom.Zoom", "Unknown", "6.0.2", "winget"],
    ["Opera", "Opera.Opera", "Unknown", "113.0", "winget"],
]


@pytest.mark.parametrize("language", ["en", "de", "sk"])
@pytest.mark.parametrize("row_count", [1, 2])
def test_parse_reads_a_table_where_every_installed_version_is_unknown(language, row_count):
    # With --include-unknown the installed version is often "Unknown"; when
    # no row had a numeric one, the split one column to the right won and
    # the update would have run `winget upgrade --id Unknown`.
    rows = _UNKNOWN_ROWS[:row_count]
    text = _winget_table(_HEADERS[language], rows, "2 upgrades available.")
    assert parse_winget_upgrade_table(text) == [OutdatedPackage(*row) for row in rows]


def test_parse_counts_a_package_row_it_could_not_read():
    text = _winget_table(
        _HEADERS["en"],
        [["Foo", "Foo.Foo", "1.0 beta", "2.0", "winget"], ["Bar", "Bar.Bar", "1.0", "2.0", "winget"]],
        "2 upgrades available.",
    )
    table_found, packages, unreadable = winget_updates._parse_upgrade_table(text)
    assert (table_found, unreadable) == (True, 1)
    assert [p.id for p in packages] == ["Bar.Bar"]


@pytest.mark.parametrize("fixture", [_FIXTURE_EN, _FIXTURE_DE, _FIXTURE_SK], ids=["en", "de", "sk"])
def test_parse_does_not_count_the_summary_line_as_an_unreadable_row(fixture):
    assert winget_updates._parse_upgrade_table(fixture)[2] == 0


def test_scan_with_an_unreadable_row_keeps_the_rest_and_says_the_list_is_incomplete(monkeypatch, cli_only):
    # A package whose version has a space in it used to vanish silently -
    # for that package a false "up to date".
    text = _winget_table(
        _HEADERS["sk"],
        [["Foo", "Foo.Foo", "1.0 beta", "2.0", "winget"], ["Bar", "Bar.Bar", "1.0", "2.0", "winget"]],
        "K dispozícii sú 2 inovácie.",
    )
    _scan_with(monkeypatch, _completed(0, text))
    with pytest.raises(WingetScanError) as info:
        list_outdated_packages()
    assert (info.value.kind, info.value.reason) == ("error", "unparsed")
    assert [p.id for p in info.value.packages] == ["Bar.Bar"]


def test_module_scan_accepts_json_with_a_utf8_bom(monkeypatch):
    # Windows PowerShell 5.1 may write the UTF-8 preamble to redirected
    # stdout; json.loads rejects it, which silently disabled the module path.
    _scan_with(monkeypatch, _completed(0, '﻿[{"Name":"A","Id":"A.A","InstalledVersion":"1","Available":"2","Source":"winget"}]'))
    assert winget_updates._scan_with_powershell_module(5) == [OutdatedPackage("A", "A.A", "1", "2", "winget")]


def _pkg(pkg_id, installed, available):
    return winget_updates.OutdatedPackage(name=pkg_id, id=pkg_id, installed_version=installed, available_version=available, source="winget")


def test_has_unknown_installed_version():
    assert winget_updates.has_unknown_installed_version(_pkg("A.B", "Unknown", "1.0"))
    assert winget_updates.has_unknown_installed_version(_pkg("A.B", "", "1.0"))
    assert winget_updates.has_unknown_installed_version(_pkg("A.B", "Neznáma", "1.0"))
    assert not winget_updates.has_unknown_installed_version(_pkg("A.B", "1.0", "2.0"))


def test_visible_packages_hides_updated_unknown_only_while_the_version_matches():
    same = _pkg("A.B", "Unknown", "2.0")
    newer = _pkg("A.B", "Unknown", "3.0")
    other = _pkg("C.D", "1.0", "2.0")
    ignored = _pkg("E.F", "1.0", "2.0")
    remembered = {"A.B": "2.0", "C.D": "9.9"}
    assert winget_updates.visible_packages([same, other, ignored], {"E.F"}, remembered) == [other]
    assert winget_updates.visible_packages([newer, other], set(), remembered) == [newer, other]


# --- Cancel (stops the running package, skips the queue) ---


def _packages(*names):
    return [
        OutdatedPackage(name=n, id=f"{n}.{n}", installed_version="1", available_version="2", source="winget")
        for n in names
    ]


class _BlockedWinget:
    """A winget process that sits in wait() until its tree is killed."""

    pid = 777
    stderr = None

    def __init__(self, output="half-way output", exit_code=1):
        self.killed = threading.Event()
        self.started = threading.Event()
        self.returncode = None
        self.stdout = io.StringIO(output)
        self._exit_code = exit_code

    def wait(self, timeout=None):
        self.started.set()
        assert self.killed.wait(10), "winget was never killed"
        self.returncode = self._exit_code
        return self.returncode


def test_cancel_ends_the_running_winget_tree_and_raises_cancelled():
    process = _BlockedWinget()
    kills = []
    canceller = ProcessCanceller()
    outcome = []

    def worker():
        try:
            outcome.append(update_package(_packages("A")[0], canceller=canceller))
        except UpdateCancelled as exc:
            outcome.append(exc)

    with patch("portablefix.winget_updates.subprocess.Popen", return_value=process), \
         patch.object(executor, "kill_process_tree", side_effect=lambda proc: (kills.append(proc), process.killed.set())):
        thread = threading.Thread(target=worker)
        thread.start()
        assert process.started.wait(10)
        canceller.cancel()
        thread.join(10)

    [exc] = outcome
    assert isinstance(exc, UpdateCancelled) and exc.output == "half-way output"
    assert kills == [process]


def test_cancel_does_not_retry_with_install_location():
    # exit code is the "needs --location" one: a cancelled run must not start winget again.
    process = _BlockedWinget(exit_code=winget_updates._INSTALL_LOCATION_REQUIRED)
    canceller = ProcessCanceller()
    canceller.cancel()  # before winget even started
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=process) as popen, \
         patch.object(executor, "kill_process_tree", side_effect=lambda proc: process.killed.set()), \
         patch("portablefix.winget_updates._find_install_location", return_value="C:/Apps/A") as find_location:
        with pytest.raises(UpdateCancelled):
            update_package(_packages("A")[0], canceller=canceller)
    assert popen.call_count == 1
    find_location.assert_not_called()


def test_cancel_landing_after_winget_exited_zero_still_reports_success():
    process = _fake_process(0, "Successfully installed")
    canceller = ProcessCanceller()
    canceller.cancelled = True
    with patch("portablefix.winget_updates.subprocess.Popen", return_value=process), \
         patch.object(executor, "kill_process_tree"):
        ok, output, code = update_package(_packages("A")[0], canceller=canceller)
    assert (ok, output, code) == (True, "Successfully installed", 0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pipe inheritance")
def test_winget_that_exits_while_its_child_holds_the_pipe_returns_its_output(monkeypatch, tmp_path):
    # C2-1: an updater the installer started inherits stdout and outlives
    # winget; communicate() waited for it up to the whole hour.
    import time

    pid_file = tmp_path / "child.pid"
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: sys.executable)
    code = (
        "import subprocess, sys; print('Successfully installed', flush=True); "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], stdout=sys.stdout); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid))"
    )
    started = time.monotonic()
    try:
        ok, output, exit_code = winget_updates._run_winget(["-c", code], 600)
    finally:
        if pid_file.exists():
            subprocess.run([system_tool("taskkill"), "/F", "/PID", pid_file.read_text()], capture_output=True)
    assert time.monotonic() - started < 60
    assert (ok, output, exit_code) == (True, "Successfully installed", 0)


def test_scan_whose_pipe_stayed_held_is_not_an_all_clear(monkeypatch):
    # C2-2: winget exited 0 but its output may be cut short - not "no updates".
    def fake_run(args, **_):
        result = subprocess.CompletedProcess(args, 0, "", "")
        result.pipe_held = True
        return result

    monkeypatch.setattr("portablefix.paths.run_bounded", fake_run)
    with pytest.raises(WingetScanError) as info:
        winget_updates._scan_with_cli(r"C:\winget.exe", 10)
    assert info.value.reason == "failed"


def _run_collecting(runner):
    seen = {"started": [], "finished": [], "cancelled": [], "done": []}
    runner.package_started.connect(seen["started"].append)
    runner.package_finished.connect(lambda *args: seen["finished"].append(args))
    runner.package_cancelled.connect(lambda *args: seen["cancelled"].append(args))
    runner.all_finished.connect(lambda: seen["done"].append(True))
    runner.run()
    return seen


def test_runner_cancel_marks_running_package_cancelled_and_skips_the_queue():
    runner = WingetUpdateRunner(_packages("A", "B", "C"))
    calls = []

    def fake_update(package, canceller=None, **_):
        calls.append(package.id)
        if package.id == "B.B":
            runner.request_cancel()  # the click lands while B's winget is running
            if canceller.cancelled:
                raise UpdateCancelled("partial")
        return True, "ok", 0

    with patch("portablefix.winget_updates.update_package", side_effect=fake_update):
        seen = _run_collecting(runner)

    assert calls == ["A.A", "B.B"]  # C never starts
    assert seen["started"] == ["A.A", "B.B"]
    assert seen["finished"] == [("A.A", True, "ok", 0)]  # B is cancelled, not failed
    assert seen["cancelled"] == [("B.B", "partial", True), ("C.C", "", False)]
    assert seen["done"] == [True]


def test_runner_cancel_before_start_cancels_every_package_without_running_winget():
    runner = WingetUpdateRunner(_packages("A", "B"))
    runner.request_cancel()
    with patch("portablefix.winget_updates.update_package") as mock_update:
        seen = _run_collecting(runner)
    mock_update.assert_not_called()
    assert seen["cancelled"] == [("A.A", "", False), ("B.B", "", False)]
    assert seen["done"] == [True]


def test_runner_plain_stop_does_not_report_cancelled():
    # request_stop is the app closing, not the technician's Cancel.
    runner = WingetUpdateRunner(_packages("A", "B"))
    runner.request_stop()
    with patch("portablefix.winget_updates.update_package") as mock_update:
        seen = _run_collecting(runner)
    mock_update.assert_not_called()
    assert seen["cancelled"] == [] and seen["done"] == [True]


# --- P-11: standard app set -------------------------------------------------

from portablefix.winget_updates import StandardApp  # noqa: E402

_EXPORT_TEXT = """\ufeff{
  "$schema": "https://aka.ms/winget-packages.schema.2.0.json",
  "Sources": [
    {"Packages": [{"PackageIdentifier": "Mozilla.Firefox"}, {"PackageIdentifier": "7zip.7zip"},
                  {"PackageIdentifier": "mozilla.firefox"}, {"PackageIdentifier": "--source"},
                  {"PackageIdentifier": "Bad Id"}, {"Version": "1.0"}, "junk"],
     "SourceDetails": {"Name": "winget", "Type": "Microsoft.PreIndexed.Package"}},
    {"Packages": [{"PackageIdentifier": "9NBLGGH4NNS1"}], "SourceDetails": {"Name": "msstore"}},
    {"Packages": [{"PackageIdentifier": "Corp.Tool"}], "SourceDetails": {"Name": "corp-repo"}},
    {"Packages": [{"PackageIdentifier": "No.Source"}]}
  ]
}"""


def test_parse_winget_export_keeps_order_drops_duplicates_and_unsafe_ids():
    assert winget_updates.parse_winget_export(_EXPORT_TEXT) == [
        StandardApp("Mozilla.Firefox", "winget"), StandardApp("7zip.7zip", "winget"),
        StandardApp("9NBLGGH4NNS1", "msstore"), StandardApp("Corp.Tool", "corp-repo"),
        # No source named: winget, explicitly - never "search all sources".
        StandardApp("No.Source", "winget"),
    ]


@pytest.mark.parametrize("text", ["[]", '{"Sources": {}}', "not json"])
def test_parse_winget_export_rejects_other_files(text):
    with pytest.raises(ValueError):
        winget_updates.parse_winget_export(text)


def test_standard_apps_live_in_the_data_folder(tmp_path):
    assert winget_updates.standard_apps_path(tmp_path) == tmp_path / "Data" / "standard_apps.json"


def test_apps_to_install_skips_installed_ids_case_insensitively():
    apps = [StandardApp("Mozilla.Firefox", "winget"), StandardApp("7zip.7zip", "winget")]
    assert winget_updates.apps_to_install(apps, {"mozilla.firefox"}) == [apps[1]]
    assert winget_updates.apps_to_install(apps, set()) == apps


@pytest.mark.parametrize("app, machine, expected", [
    (StandardApp("7zip.7zip", "winget"), True,
     ["install", "--id", "7zip.7zip", "--exact", "--source", "winget", "--scope", "machine"]),
    (StandardApp("7zip.7zip", "winget"), False, ["install", "--id", "7zip.7zip", "--exact", "--source", "winget"]),
    # The Store has no machine scope.
    (StandardApp("9NBLGGH4NNS1", "msstore"), True, ["install", "--id", "9NBLGGH4NNS1", "--exact", "--source", "msstore"]),
])
def test_install_argv_per_package(app, machine, expected):
    tail = ["--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]
    assert winget_updates.install_argv(app, machine_scope=machine) == expected + tail


def test_an_unknown_source_is_never_installed(monkeypatch):
    # Without --source winget searches every configured source, so a
    # look-alike package on another one could be installed instead.
    app = StandardApp("Corp.Tool", "corp-repo")
    assert not app.supported
    with pytest.raises(ValueError):
        winget_updates.install_argv(app)
    monkeypatch.setattr(winget_updates, "_run_winget", lambda *a, **k: pytest.fail("winget started"))
    ok, output, code = winget_updates.install_package(app)
    assert ok is False and code is None and "corp-repo" in output


def test_install_package_retries_per_user_when_there_is_no_machine_installer(monkeypatch):
    calls = []

    def fake_run(argv, timeout, canceller=None):
        calls.append(argv)
        return (False, "no applicable installer", 0x8A150010) if len(calls) == 1 else (True, "ok", 0)

    monkeypatch.setattr(winget_updates, "_run_winget", fake_run)
    assert winget_updates.install_package(StandardApp("Fake.App", "winget")) == (True, "ok", 0)
    assert "--scope" in calls[0] and "--scope" not in calls[1]


def test_install_package_counts_already_installed_as_done(monkeypatch):
    monkeypatch.setattr(winget_updates, "_run_winget", lambda argv, timeout, canceller=None: (False, "", 0x8A150061))
    assert winget_updates.install_package(StandardApp("Fake.App", "winget"))[0] is True


def test_install_package_reports_a_timeout(monkeypatch):
    def fake_run(argv, timeout, canceller=None):
        raise subprocess.TimeoutExpired("winget", timeout)

    monkeypatch.setattr(winget_updates, "_run_winget", fake_run)
    assert winget_updates.install_package(StandardApp("Fake.App", "winget")) == (False, "Install timed out.", None)


def test_list_installed_ids_reads_the_export_file_even_on_a_nonzero_exit(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: r"C:\winget.exe")
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        with open(args[3], "w", encoding="utf-8") as handle:
            handle.write(_EXPORT_TEXT)
        return subprocess.CompletedProcess(args, 0x8A150015, "", "")

    monkeypatch.setattr("portablefix.paths.run_bounded", fake_run)
    ids = winget_updates.list_installed_ids()
    assert ids == {"mozilla.firefox", "7zip.7zip", "9nblggh4nns1", "corp.tool", "no.source"}
    assert seen["args"][1:3] == ["export", "-o"] and seen["kwargs"]["stdin"] == subprocess.DEVNULL


def test_list_installed_ids_without_a_file_is_a_failed_scan(monkeypatch):
    monkeypatch.setattr(winget_updates, "find_winget_executable", lambda: r"C:\winget.exe")
    monkeypatch.setattr("portablefix.paths.run_bounded", lambda args, **_: subprocess.CompletedProcess(args, 1, "boom", ""))
    with pytest.raises(WingetScanError) as info:
        winget_updates.list_installed_ids()
    assert info.value.reason == "failed" and "boom" in info.value.detail


def test_scan_runner_runs_the_given_scan_and_a_cancelled_one_emits_nothing():
    runner = WingetScanRunner(scan=lambda canceller: {"a.b"})
    got = _collect_runner_signals(runner)
    runner.run()
    assert got == {"finished": [["a.b"]], "failed": []}

    def cancelled_scan(canceller):
        canceller.cancel()
        raise WingetScanError("error", "failed")

    runner = WingetScanRunner(scan=cancelled_scan)
    got = _collect_runner_signals(runner)
    runner.run()
    assert got == {"finished": [], "failed": []}


def test_update_runner_in_install_mode_installs(monkeypatch):
    done = []
    monkeypatch.setattr(winget_updates, "install_package", lambda app, canceller=None: done.append(app.id) or (True, "", 0))
    monkeypatch.setattr(winget_updates, "update_package", lambda *a, **k: pytest.fail("update_package called"))
    runner = WingetUpdateRunner([StandardApp("A.A"), StandardApp("B.B")], install=True)
    runner.run()
    assert done == ["A.A", "B.B"]


def test_update_timeout_allows_long_installers():
    # K4: Office or Visual Studio need far more than 5 minutes.
    assert winget_updates._UPDATE_TIMEOUT_SEC >= 30 * 60


# --- per-user packages (0x8A15007D): one retry with the user's rights ---------


class _UserProcess:
    pid = 888

    def __init__(self, code=0):
        self.code, self.returncode = code, None

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("winget", timeout)
        self.returncode = self.code
        return self.code


def _update_prohibited_as_admin(process, **kwargs):
    with patch("portablefix.winget_updates.subprocess.Popen",
               return_value=_fake_process(0x8A15007D, "refused")) as popen, \
         patch("portablefix.user_process.start", return_value=process) as start:
        result = update_package(_packages("A")[0], user_note="as the user", **kwargs)
    assert popen.call_count == 1 and start.call_count == 1
    return result, popen, start


def test_per_user_package_is_retried_once_with_the_users_rights():
    result, popen, start = _update_prohibited_as_admin(_UserProcess(0))
    assert result == (True, "refused\nas the user", 0)
    [argv] = start.call_args[0]
    assert argv == [winget_updates._USER_WINGET, *popen.call_args[0][0][1:]]


@pytest.mark.parametrize("code", [0x8A15002B, 0x8A15007D])
def test_failed_retry_reports_its_own_exit_code(code):
    result, _, _ = _update_prohibited_as_admin(_UserProcess(code))
    assert result == (False, "refused\nas the user", code)


def test_without_an_unelevated_start_the_first_failure_stands():
    result, _, _ = _update_prohibited_as_admin(None)
    assert result == (False, "refused", 0x8A15007D)


def test_as_user_retry_keeps_the_install_location():
    with patch("portablefix.winget_updates.find_winget_executable", return_value="winget.exe"), \
         patch("portablefix.winget_updates._find_install_location", return_value="D:\\Game"), \
         patch("subprocess.Popen", side_effect=[_fake_process(0x8A15005F, "need location"),
                                                _fake_process(0x8A15007D, "refused")]), \
         patch("portablefix.user_process.start", return_value=_UserProcess(0)) as start:
        ok, _, _ = update_package(_packages("A")[0])
    assert ok and start.call_args.args[0][-2:] == ["--location", "D:\\Game"]


def test_retry_timeout_ends_its_process_tree():
    process = _UserProcess(None)
    with patch("portablefix.paths.kill_process_tree") as kill:
        result, _, _ = _update_prohibited_as_admin(process)
    assert result == (False, "Update timed out.", None)
    kill.assert_called_once_with(process)


def test_cancel_during_the_retry_ends_it_and_raises_cancelled():
    canceller = ProcessCanceller()

    class _Cancelled(_UserProcess):
        def wait(self, timeout=None):
            canceller.cancel()  # the click lands while the user's winget runs
            return super().wait(timeout)

    process = _Cancelled(1)
    with patch.object(executor, "kill_process_tree") as kill, pytest.raises(UpdateCancelled):
        _update_prohibited_as_admin(process, canceller=canceller)
    kill.assert_called_once_with(process)


def test_runner_hands_the_note_to_the_update():
    runner = WingetUpdateRunner(_packages("A"), user_note="note")
    with patch("portablefix.winget_updates.update_package", return_value=(True, "", 0)) as mock_update:
        runner.run()
    assert mock_update.call_args.kwargs["user_note"] == "note"

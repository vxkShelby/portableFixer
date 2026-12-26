"""Client handoff package: one ZIP with everything about a single run.

The technician emails or archives it after a visit - the run's HTML/JSON
report, its audit log, its undo script (when one was written) and a short
bilingual README explaining the files. Only files of that one run are ever
included: never Data/settings.json, never another run's logs, and never
anything that resolves outside the state directory (symlinks/junctions).

Optionally (research G19, off by default) the technician adds an evidence
bundle under diagnostics/: Windows' own built-in reports (msinfo32,
systeminfo, battery report, dxdiag, winget export, the last 7 days of
System/Application errors, driverquery, ipconfig) generated at handoff
time, so proof of the PC's state stays with the technician instead of on
the client's machine. Every report has its own timeout and a failed or
hung one is only noted in diagnostics/README.txt - it never fails the
handoff. Nothing is redacted: the README says plainly what each file holds
and that it contains personal data, which is why it is opt-in.

With "Redact for the client" on (research G20), the files PortableFix
itself wrote - the report and the audit log copy - go into the zip with
personal data masked (see redaction.py) and the README says so. The
originals on the stick are never touched. The copy of undo.ps1 is masked in
its commands too, so it is for reading only and refuses to run. The Windows
reports under diagnostics/ are not PortableFix's text to rewrite (binary
.nfo/.evtx, raw console code page), so the README says both plainly.
"""

import base64
import codecs
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QThread, Signal

from . import history, redaction, report
from .audit_log import audit_log_path
from .paths import kill_process_tree, system_tool

# Fixed arc names, independent of hostname/run_id, so the README can refer
# to them literally and the archive layout is the same for every client.
ARC_REPORT_HTML = "report.html"
ARC_REPORT_JSON = "report.json"
ARC_AUDIT_LOG = "audit_log.jsonl"
ARC_UNDO = "undo.ps1"
ARC_README = "README.txt"
ARC_SCANNERS_DIR = "scanners"
MAX_SCANNER_LOG_BYTES = 10 * 1024 * 1024

# A hostname or run_id ends up in a file name inside state_dir - reject
# anything that could name a different directory (separators, drive colons,
# "..", control characters) before a path is ever built from it.
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

README_TEXT = """\
PortableFix - balík pre klienta / client package
=================================================

Počítač / Computer: {hostname}
Beh / Run ID:       {run_id}

SLOVENSKY
---------
Tento balík obsahuje záznam o servisnom zásahu nástrojom PortableFix na
vyššie uvedenom počítači.

  report.html      Prehľadný report - otvorte v prehliadači. Obsahuje
                   zoznam vykonaných akcií, ich výsledok a stav systému
                   pred a po zásahu.
  report.json      Ten istý report v strojovo čitateľnej podobe (pre
                   archiváciu alebo ďalšie spracovanie).
  audit_log.jsonl  Podrobný auditný záznam - každý príkaz, jeho výstup,
                   návratový kód a potvrdenia technika, v poradí vykonania.
  undo.ps1         (len ak bol vytvorený) Skript, ktorý vráti vratné
                   zmeny z tohto behu.
  diagnostics/     (len ak ho technik pribalil) Vstavané reporty Windows
                   o stave počítača - obsahujú osobné údaje, pozri
                   diagnostics/README.txt.
  scanners/        (len ak bežal skener z M24) Pôvodné logy skenerov
                   (AdwCleaner, Microsoft Safety Scanner, KVRT).

Ako bezpečne použiť undo.ps1:
  1. Spúšťajte ho IBA na tom istom počítači ({hostname}) - na inom PC
     môže napáchať škodu.
  2. Najprv si ho otvorte v Poznámkovom bloku a skontrolujte obsah.
     Časť "NOT reversible" vypisuje zmeny, ktoré vrátiť nejde.
  3. Spustite ho v PowerShelli ako správca:
       powershell -ExecutionPolicy Bypass -File .\\undo.ps1
  4. Vracia len zmeny z tohto jedného behu. Ak sa odvtedy robili ďalšie
     zásahy, poraďte sa najskôr s technikom.
  5. Ak si nie ste istí, nespúšťajte ho - kontaktujte technika.

ENGLISH
-------
This package records a service visit made with PortableFix on the
computer named above.

  report.html      Human-readable report - open it in a web browser. Lists
                   the actions that ran, their results and the system state
                   before and after.
  report.json      The same report in machine-readable form (for archiving
                   or further processing).
  audit_log.jsonl  Detailed audit trail - every command, its output, exit
                   code and the technician's confirmations, in order.
  undo.ps1         (only if one was created) Script that reverts the
                   reversible changes made in this run.
  diagnostics/     (only if the technician included it) Windows' built-in
                   reports on the state of the PC - they contain personal
                   data, see diagnostics/README.txt.
  scanners/        (only if an M24 scanner ran) The scanners' raw logs
                   (AdwCleaner, Microsoft Safety Scanner, KVRT).

How to use undo.ps1 safely:
  1. Run it ONLY on the same computer ({hostname}) - on another PC it
     can do damage.
  2. Open it in Notepad first and review it. The "NOT reversible"
     section lists changes that cannot be rolled back.
  3. Run it from PowerShell as Administrator:
       powershell -ExecutionPolicy Bypass -File .\\undo.ps1
  4. It only reverts changes from this one run. If more work was done on
     the PC since, ask the technician first.
  5. If in doubt, do not run it - contact the technician.
"""

REDACTED_README_NOTE = """\

REDIGOVANÉ PRE KLIENTA / REDACTED FOR THE CLIENT
------------------------------------------------
V súboroch report.html, report.json, audit_log.jsonl a v logoch skenerov sú mená používateľov
v cestách, IP a MAC adresy, sériové čísla, časti licenčných kľúčov a názvy
Wi-Fi sietí nahradené značkami ako <user>, <ip> alebo <serial>, názov
počítača značkou <pc>. Údaje, ktoré technik zadal (technik, klient,
poznámka), zostali. V undo.ps1 sú rovnaké údaje a SID účtov skryté aj
v príkazoch, preto je táto kópia len na čítanie a nespustí sa. Postup
vyššie platí pre pôvodný undo.ps1, ktorý má technik.
Vstavané reporty Windows v priečinku diagnostics/ (ak je pribalený)
redigované nie sú.

In report.html, report.json, audit_log.jsonl and the scanner logs, user names in paths, IP
and MAC addresses, serial numbers, product-key fragments and Wi-Fi network
names are replaced by markers such as <user>, <ip> or <serial>, and the
computer name by <pc>. What the technician entered (technician, client,
note) stays. In undo.ps1 the same data and account SIDs are masked in the
commands too, so this copy is for reading only and does not run. The steps
above are for the original undo.ps1, which the technician has.
Windows' built-in reports in the diagnostics/ folder (if included) are not
redacted.
"""

# The first line of a masked undo.ps1.
UNDO_COPY_STOP = (
    "throw 'This copy is for reading only: names and account SIDs in it are masked. "
    "The technician has the original undo.ps1.'"
)
# How ops.ps_str writes a text with a typographic quote (O’Brien).
_PS_BASE64 = re.compile(
    r"\(\[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([A-Za-z0-9+/=]*)'\)\)\)"
)

# Added when a scanner log or undo.ps1 could not be read as text, and so not masked.
LEFT_OUT_README_NOTE = """\

Vynechané súbory / Files left out:
{files}
Tieto súbory nie sú čitateľný text, preto v nich nebolo možné skryť
mená. Pôvodné súbory má technik.
These files are not readable text, so names in them could not be
masked. The technician has the originals.
"""


DIAG_DIR = "diagnostics"
ARC_DIAG_README = f"{DIAG_DIR}/README.txt"

# Placeholder in a report's argv for the path of the file it writes itself.
_OUT = "{out}"
# Critical (1) and Error (2) events of the last 7 days (604800000 ms). An
# XPath filter on numeric levels and a timediff - never the localized level
# names - so it works the same on every Windows display language.
_EVENT_QUERY = "/q:*[System[(Level=1 or Level=2) and TimeCreated[timediff(@SystemTime) <= 604800000]]]"
# A report bigger than this is left out rather than bloating the zip; a
# filtered 7-day evtx or an .nfo is a few MB, so only something broken hits it.
MAX_DIAG_FILE_BYTES = 200 * 1024 * 1024
# How often the wait loop checks for a stop request while a report runs.
_POLL_SEC = 0.25

REQUIRES_BATTERY = "battery"
REQUIRES_WINGET = "winget"

STATUS_OK = "ok"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"
_STOPPED = "stopped"


@dataclass(frozen=True)
class DiagnosticSpec:
    arcname: str  # file name inside diagnostics/
    argv: tuple[str, ...]  # _OUT is replaced by the output path
    timeout_sec: float
    # True: the command prints the report, which is saved as-is (raw bytes
    # in the console code page - nothing is decoded or parsed). False: the
    # command writes the file named by _OUT itself.
    stdout_report: bool
    sk: str
    en: str
    requires: str | None = None


# Fixed order: quick and most useful first, so a technician who gives up
# waiting still got the basics. powercfg /energy is deliberately missing:
# it observes the system for 60 s and adds little the others do not.
DIAGNOSTIC_REPORTS: tuple[DiagnosticSpec, ...] = (
    DiagnosticSpec(
        "systeminfo.csv", ("systeminfo", "/fo", "csv"), 120, True,
        "systeminfo – verzia Windows, hardvér, hotfixy, sieťové karty, doména, registrovaný vlastník.",
        "systeminfo - Windows version, hardware, hotfixes, network cards, domain, registered owner.",
    ),
    DiagnosticSpec(
        "ipconfig.txt", ("ipconfig", "/all"), 60, True,
        "ipconfig /all – IP adresy, MAC adresy, DNS servery, DHCP, názov počítača.",
        "ipconfig /all - IP and MAC addresses, DNS servers, DHCP, computer name.",
    ),
    DiagnosticSpec(
        "driverquery.csv", ("driverquery", "/v", "/fo", "csv"), 120, True,
        "driverquery /v – nainštalované ovládače, ich stav a cesty k súborom.",
        "driverquery /v - installed drivers, their state and file paths.",
    ),
    DiagnosticSpec(
        "System-errors-7d.evtx",
        ("wevtutil", "epl", "System", _OUT, _EVENT_QUERY, "/ow:true"), 180, False,
        "Kritické udalosti a chyby z denníka System za posledných 7 dní (otvorte v Zobrazovači udalostí).",
        "Critical and error events from the System log, last 7 days (open in Event Viewer).",
    ),
    DiagnosticSpec(
        "Application-errors-7d.evtx",
        ("wevtutil", "epl", "Application", _OUT, _EVENT_QUERY, "/ow:true"), 180, False,
        "Kritické udalosti a chyby z denníka Application za posledných 7 dní – môžu obsahovať "
        "názvy súborov a používateľov.",
        "Critical and error events from the Application log, last 7 days - may contain file and "
        "user names.",
    ),
    DiagnosticSpec(
        "battery-report.html", ("powercfg", "/batteryreport", "/output", _OUT), 120, False,
        "powercfg /batteryreport – kapacita a opotrebenie batérie, história nabíjania (len notebooky).",
        "powercfg /batteryreport - battery capacity and wear, charge history (laptops only).",
        requires=REQUIRES_BATTERY,
    ),
    DiagnosticSpec(
        "winget-export.json",
        ("winget", "export", "-o", _OUT, "--include-versions", "--accept-source-agreements"), 180, False,
        "winget export – zoznam aplikácií, ktoré pozná winget/Store, aj s verziami.",
        "winget export - list of installed applications known to winget/Store, with versions.",
        requires=REQUIRES_WINGET,
    ),
    DiagnosticSpec(
        "dxdiag.txt", ("dxdiag", "/t", _OUT), 180, False,
        "dxdiag /t – grafika, zvuk, monitory, ovládače DirectX.",
        "dxdiag /t - graphics, sound, displays, DirectX drivers.",
    ),
    # Last: the slowest (often a minute or more) and the most complete one.
    # "+all-loadedmodules" is the documented msinfo32 /categories form for
    # "everything except Loaded Modules" - that category (every DLL of every
    # process) is what usually drags msinfo32 on for minutes.
    DiagnosticSpec(
        "msinfo32.nfo", ("msinfo32", "/nfo", _OUT, "/categories", "+all-loadedmodules"), 300, False,
        "msinfo32 /nfo – úplné Systémové informácie (otvorte v msinfo32): hardvér, ovládače, "
        "služby, spustené programy, premenné prostredia.",
        "msinfo32 /nfo - full System Information (open in msinfo32): hardware, drivers, services, "
        "running programs, environment variables.",
    ),
)


@dataclass
class DiagnosticResult:
    arcname: str
    status: str  # STATUS_*
    detail: str = ""  # short and language-neutral: "exit 5", "300 s", "no battery"
    path: Path | None = None  # the collected file when status is ok


class HandoffCancelled(Exception):
    """The collection was stopped (the app is closing) - no zip is written."""


def _has_battery() -> bool | None:
    """True/False from GetSystemPowerStatus, None when it cannot tell (the
    report is then simply attempted and a failure noted)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _Status(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    status = _Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    # BatteryFlag 128 = no system battery (a desktop), 255 = unknown.
    if status.BatteryFlag == 255:
        return None
    return status.BatteryFlag != 128


def _find_winget() -> str | None:
    # Imported here: the lookup in winget_updates already handles the
    # elevated session whose PATH lacks WindowsApps.
    from .winget_updates import WingetScanError, find_winget_executable

    try:
        return find_winget_executable()
    except WingetScanError:
        return None


def _run_report(argv: list[str], timeout_sec: float, stdout_path: Path | None,
                should_stop: Callable[[], bool]) -> tuple[int | None, str]:
    """Run one report command: (exit code, "") when it finished, (None,
    STATUS_TIMEOUT or _STOPPED) when it was killed. OSError propagates."""
    out = open(stdout_path, "wb") if stdout_path is not None else None
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL,
            stdout=out if out is not None else subprocess.DEVNULL,
            # Never into the report file: stderr is warnings in the display
            # language and would break the CSVs; failure is the exit code.
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + timeout_sec
        # A polling wait instead of one proc.wait(timeout): closing the app
        # must not sit out the rest of a 5-minute msinfo32.
        while True:
            try:
                return proc.wait(timeout=_POLL_SEC), ""
            except subprocess.TimeoutExpired:
                pass
            stopped = should_stop()
            if stopped or time.monotonic() >= deadline:
                # The tree: msinfo32/dxdiag hand work to children (K3).
                kill_process_tree(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                return None, _STOPPED if stopped else STATUS_TIMEOUT
    finally:
        if out is not None:
            out.close()


def collect_diagnostics(
    work_dir: Path,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    reports: tuple[DiagnosticSpec, ...] = DIAGNOSTIC_REPORTS,
) -> list[DiagnosticResult]:
    """Generate every report into `work_dir`, one result per report, in
    order. A single report's failure never raises - only HandoffCancelled
    when `should_stop` turns true."""
    should_stop = should_stop or (lambda: False)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    results: list[DiagnosticResult] = []
    total = len(reports)
    for index, spec in enumerate(reports, start=1):
        if should_stop():
            raise HandoffCancelled()
        if progress is not None:
            progress(index, total, spec.arcname)
        argv = list(spec.argv)
        if spec.requires == REQUIRES_BATTERY and _has_battery() is False:
            results.append(DiagnosticResult(spec.arcname, STATUS_SKIPPED, "no battery"))
            continue
        if spec.requires == REQUIRES_WINGET:
            winget = _find_winget()
            if not winget:
                results.append(DiagnosticResult(spec.arcname, STATUS_SKIPPED, "winget not found or not safe to start"))
                continue
            argv[0] = winget
        else:
            # By absolute path: a bare name would also be looked up in the
            # working directory (the stick's root) - and this runs elevated.
            argv[0] = system_tool(argv[0])
        target = work_dir / spec.arcname
        argv = [str(target) if arg == _OUT else arg for arg in argv]
        try:
            code, killed = _run_report(
                argv, spec.timeout_sec, target if spec.stdout_report else None, should_stop
            )
        except (OSError, subprocess.SubprocessError) as exc:
            target.unlink(missing_ok=True)
            results.append(DiagnosticResult(spec.arcname, STATUS_FAILED, type(exc).__name__))
            continue
        if killed == _STOPPED:
            raise HandoffCancelled()
        if killed == STATUS_TIMEOUT:
            # A half-written report would look complete to whoever reads it.
            _discard(target)
            results.append(DiagnosticResult(spec.arcname, STATUS_TIMEOUT, f"{spec.timeout_sec:g} s"))
            continue
        try:
            size = target.stat().st_size if target.is_file() and not target.is_symlink() else 0
        except OSError:
            size = 0
        # Success is the exit code plus a non-empty file - never the text a
        # command prints, which is localized. winget export exits non-zero
        # when some package has no source but still writes the list, so a
        # file a command wrote itself is kept and the exit code noted.
        if size == 0 or (code != 0 and spec.stdout_report):
            _discard(target)
            results.append(DiagnosticResult(spec.arcname, STATUS_FAILED, f"exit {code}"))
            continue
        if size > MAX_DIAG_FILE_BYTES:
            _discard(target)
            results.append(DiagnosticResult(spec.arcname, STATUS_SKIPPED, f"{size // (1024 * 1024)} MB"))
            continue
        detail = "" if code == 0 else f"exit {code}"
        results.append(DiagnosticResult(spec.arcname, STATUS_OK, detail, target))
    return results


def _discard(path: Path) -> None:
    # A killed process may still hold its file for a moment on Windows; the
    # temp folder is removed afterwards anyway, so a failed unlink is fine.
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


_STATUS_TEXT = {
    STATUS_OK: ("zahrnuté", "included"),
    STATUS_SKIPPED: ("vynechané", "skipped"),
    STATUS_FAILED: ("zlyhalo", "failed"),
    STATUS_TIMEOUT: ("vypršal čas", "timed out"),
}


def diagnostics_readme(results: list[DiagnosticResult], hostname: str, run_id: str,
                       dry_run: bool = False,
                       reports: tuple[DiagnosticSpec, ...] = DIAGNOSTIC_REPORTS,
                       redacted: bool = False) -> str:
    """Bilingual diagnostics/README.txt: the personal data warning, what
    each file holds and what happened to every report."""
    specs = {spec.arcname: spec for spec in reports}
    width = max((len(r.arcname) for r in results), default=0)

    def _rows(lang: int) -> list[str]:
        rows = []
        for result in results:
            status = _STATUS_TEXT[result.status][lang]
            if result.detail:
                status += f" ({result.detail})"
            rows.append(f"  {result.arcname.ljust(width)}  [{status}]")
            spec = specs.get(result.arcname)
            if spec is not None:
                rows.append(f"  {' ' * width}  {spec.sk if lang == 0 else spec.en}")
        return rows

    lines = [
        "PortableFix - diagnostika Windows / Windows diagnostics",
        "=======================================================",
        "",
        f"Počítač / Computer:   {hostname}",
        f"Beh / Run ID:         {run_id}",
        f"Vytvorené / Created:  {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "SLOVENSKY",
        "---------",
        "Tieto súbory vytvorili vstavané nástroje Windows v čase uloženia balíka.",
        "POZOR: nič v nich nebolo anonymizované. Obsahujú osobné a citlivé údaje:",
        "názov počítača, mená používateľov a cesty k ich priečinkom, sieťové",
        "nastavenia (IP a MAC adresy, DNS, Wi-Fi), zoznam programov a udalosti",
        "systému. Balík odovzdajte len klientovi alebo osobe, ktorej to klient",
        "dovolil.",
        "Textové súbory (.txt, .csv) sú uložené presne tak, ako ich Windows",
        "vypísal (kódová stránka konzoly) - diakritika sa v inom editore môže",
        "zobraziť nesprávne.",
    ]
    if dry_run:
        lines += [
            "Beh bol v režime DRY-RUN (nič sa neopravovalo). Diagnostika sa aj tak",
            "zozbierala, lebo tieto príkazy systém iba čítajú.",
        ]
    if redacted:
        lines += [
            "Nastavenie „Redigovať pre klienta“ tieto súbory NEMENÍ - redigované sú",
            "len report a auditný záznam v koreni balíka.",
        ]
    lines += [
        "",
        *_rows(0),
        "",
        "ENGLISH",
        "-------",
        "These files were produced by Windows' built-in tools when the package",
        "was saved.",
        "WARNING: nothing in them was anonymized. They contain personal and",
        "sensitive data: the computer name, user names and their folder paths,",
        "network configuration (IP and MAC addresses, DNS, Wi-Fi), the list of",
        "programs and system events. Hand the package only to the client or to",
        "someone the client allowed.",
        "Text files (.txt, .csv) are stored exactly as Windows printed them (the",
        "console code page) - accented letters may look wrong in another editor.",
    ]
    if dry_run:
        lines += [
            "The run was a DRY-RUN (nothing was repaired). Diagnostics were still",
            "collected because these commands only read the system.",
        ]
    if redacted:
        lines += [
            "The \"Redact for the client\" setting does NOT change these files - only",
            "the report and the audit log at the top of the package are redacted.",
        ]
    lines += ["", *_rows(1), ""]
    return "\n".join(lines)


def default_package_name(hostname: str, run_id: str, redact: bool = False) -> str:
    # A redacted package goes to the client: no computer name in its file name.
    return f"PortableFix_{'pc' if redact else hostname}_{run_id}.zip"


def _check_name(value: str, what: str) -> None:
    if (
        not value
        or value in (".", "..")
        or ".." in value
        or _UNSAFE_NAME.search(value)
        or value != value.strip()
        or len(value) > 200
    ):
        raise ValueError(f"unsafe {what}: {value!r}")


def _inside(path: Path, root: Path) -> Path | None:
    """The resolved regular file behind `path`, or None when it is missing,
    not a regular file, a symlink, or resolves outside `root`."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root):
        return None
    return resolved


def package_sources(state_dir: Path, hostname: str, run_id: str) -> list[tuple[str, Path]]:
    """(arc name, resolved source) of every file of this run that exists and
    is safe to include, in a fixed order. Raises ValueError on a hostname or
    run_id that could escape state_dir."""
    _check_name(hostname, "hostname")
    _check_name(run_id, "run_id")
    root = Path(state_dir).resolve()
    html_path, json_path = history.run_report_paths(root / "Reports", hostname, run_id)
    candidates = [
        (ARC_REPORT_HTML, html_path),
        (ARC_REPORT_JSON, json_path),
        (ARC_AUDIT_LOG, audit_log_path(root, run_id)),
        (ARC_UNDO, root / "Backups" / run_id / "undo.ps1"),
    ]
    # The raw logs of the m24 scanners (research G28), next to the findings
    # parsed from them - only the logs\ copies, never the tools' data folders
    # (KVRT's holds its databases and quarantine).
    # pfx.exe keeps those of an action it ran under a run id of its own.
    engine_runs = _engine_runs(_inside(audit_log_path(root, run_id), root))
    # Its own id is in the log of a run that was pfx.exe's from the start.
    for run in dict.fromkeys(["", *(run for run in engine_runs if run != run_id)]):
        scanners = root / "Backups" / (run or run_id) / "scanners"
        if scanners.is_dir() and not scanners.is_symlink():
            for path in sorted(scanners.glob("*/logs/*")):
                if path.stat().st_size <= MAX_SCANNER_LOG_BYTES:
                    folder = f"{ARC_SCANNERS_DIR}/{run}/" if run else f"{ARC_SCANNERS_DIR}/"
                    candidates.append((f"{folder}{path.parent.parent.name}/{path.name}", path))
    found: list[tuple[str, Path]] = []
    for arcname, path in candidates:
        resolved = _inside(path, root)
        if resolved is not None:
            found.append((arcname, resolved))
    return found


def _write_text(zf: zipfile.ZipFile, arcname: str, text: str) -> None:
    info = zipfile.ZipInfo(arcname, date_time=datetime.now().timetuple()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    # CRLF: the client most likely opens it in Notepad on Windows.
    zf.writestr(info, text.replace("\n", "\r\n").encode("utf-8-sig"))


def _write_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    info = zipfile.ZipInfo(arcname, date_time=datetime.now().timetuple()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, data)


# The placeholders as they must appear in HTML source.
_HTML_PLACEHOLDERS = {
    p: p.replace("<", "&lt;").replace(">", "&gt;")
    for p in (redaction.USER, redaction.IP, redaction.MAC, redaction.SERIAL, redaction.KEY, redaction.SSID,
              redaction.DOMAIN, redaction.EMAIL, redaction.SID, redaction.KEY_ID, redaction.PC, redaction.DUID)
}


_JSON_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")


def _unescape_json_text(text: str) -> str:
    # A torn audit line or unparsable report.json is redacted as text, where
    # "Jiří" would leave the \uXXXX tail of a name readable.
    text = _JSON_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    # The two halves of an escaped emoji become one character; half a pair
    # cannot be written as UTF-8 and would fail the whole package.
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _decode_scanner_log(data: bytes) -> str | None:
    """The text of a scanner log, or None unless it is surely UTF-8 or
    UTF-16: in text decoded wrongly, or in part, no pattern matches and names
    stay readable. So no legacy code page either: ANSI (cp1250) and OEM
    (cp852) text both decode without an error, only one of them correctly."""
    if data.startswith(codecs.BOM_UTF16_LE):
        encoding, data = "utf-16-le", data[2:]
    elif data.startswith(codecs.BOM_UTF16_BE):
        encoding, data = "utf-16-be", data[2:]
    elif b"\0" in data:
        # No byte order mark: the NULs of Latin letters are the second bytes
        # in little endian, the first ones in big endian.
        first, second = data[::2].count(0), data[1::2].count(0)
        if max(first, second) * 4 < len(data) // 2:
            return None
        encoding = "utf-16-le" if second > first else "utf-16-be"
    else:
        encoding = "utf-8-sig"
    if encoding != "utf-8-sig":
        low, high = (data[::2], data[1::2]) if encoding == "utf-16-le" else (data[1::2], data[::2])
        # A NUL as the low byte: shifted by a byte, or the other byte order.
        # (Also a real U+xx00, as in some emoji: left out rather than guessed.)
        # Two ASCII characters in one unit: 8-bit text in between, even after
        # a byte order mark. U+20xx-27xx (… • ™ ─) is real text: read as 8-bit,
        # its high byte is a space or a mark, never a letter or digit of a name.
        if any(
            not 0x20 <= hi <= 0x27 and (lo == 0 or (32 <= lo < 127 and 32 <= hi < 127)) for lo, hi in zip(low, high)
        ):
            return None
    try:
        return data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None


def _load_report_json(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _engine_runs(audit_log: Path | None) -> list[str]:
    """The run ids of pfx.exe the audit log names. The log lies on the stick:
    a name that is not a plain folder name is left out."""
    runs = []
    for run in _audit_texts(audit_log, "engine_run") if audit_log else []:
        try:
            _check_name(run, "run_id")
        except ValueError:
            continue
        runs.append(run)
    return runs


def _audit_texts(source: Path, key: str) -> list[str]:
    """What the entries of an audit log hold under `key`, where it is text."""
    texts = []
    try:
        lines = source.read_bytes().splitlines()
    except OSError:
        return texts
    for raw in lines:
        try:
            entry = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get(key), str):
            texts.append(entry[key])
    return texts


def _redacted_audit_log(source: Path, keep: list[str], mask: list[str], hosts: list[str] = ()) -> bytes:
    """The audit log copy with every entry redacted, one JSON object per
    line as audit_log.append_entry writes them. Parsed first so a path is
    matched as the text it is, not as JSON-escaped backslashes; a line that
    is not JSON (a torn write) is redacted as plain text."""
    lines = source.read_bytes().splitlines()
    entries: list = []
    for raw in lines:
        text = raw.decode("utf-8", errors="replace")
        try:
            entries.append(json.loads(text))
        except ValueError:
            entries.append(text)
    # One call for the whole log: an SSID or serial number named by key in
    # one entry is masked in every other entry too.
    redacted = redaction.redact_data(
        [e for e in entries if not isinstance(e, str)], keep=keep, mask=mask, hosts=hosts,
    )
    for entry in redacted:
        if isinstance(entry, dict):
            report.rehash_device_ids(entry.get("metrics"), entry.get("run_id", ""))
    out = []
    parsed = iter(redacted)
    for entry in entries:
        if isinstance(entry, str):
            out.append(redaction.redact_text(_unescape_json_text(entry), keep, mask, hosts))
        else:
            out.append(json.dumps(next(parsed)))
    return ("\n".join(out) + ("\n" if out else "")).encode("utf-8")


def _redacted_report_html(redacted_report: dict | None, html_source: Path, keep: list[str],
                          mask: list[str], hosts: list[str]) -> bytes:
    # Re-rendered from the redacted JSON when there is one: the page then
    # carries the "Redacted for the client" banner, and every masked value
    # is escaped the way the report escapes everything else.
    if redacted_report is not None:
        try:
            return report.render_report_html(redacted_report).encode("utf-8")
        except (KeyError, TypeError, AttributeError, ValueError):
            pass  # Hand-edited or foreign JSON - fall back to the page itself.
    text = redaction.redact_text(html_source.read_text(encoding="utf-8", errors="replace"), keep, mask, hosts)
    for placeholder, escaped in _HTML_PLACEHOLDERS.items():
        text = text.replace(placeholder, escaped)
    return text.encode("utf-8")


def _decode_undo_script(data: bytes) -> str | None:
    """None unless it is UTF-8, as the app writes it: a copy re-saved in another
    encoding would leave names readable or change its commands."""
    try:
        return None if b"\0" in data else data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _redacted_undo_script(text: str, keep: list[str], mask: list[str], hosts: list[str]) -> str:
    """undo.ps1 masked like the other files, commands too. It then starts with
    a stop: run, it could write a masked path back into the registry."""
    def readable(match: re.Match) -> str:
        try:
            value = base64.b64decode(match.group(1), validate=True).decode("utf-8")
        except ValueError:
            return match.group(0)
        return "'" + value.replace("'", "''") + "'"

    text = _PS_BASE64.sub(readable, text.removeprefix("\ufeff"))
    # Names redact_text cannot know: a computer name too short for it ("PC")
    # and the account in the "Skipped the HKCU values" message (ops.undo_script).
    text = re.sub(r"(?m)^(# computer: )[^\r\n]*", rf"\1{redaction.PC}", text)
    text = re.sub(r"(Skipped the HKCU values of ).*?( \(S-1-)", rf"\1{redaction.USER}\2", text)
    text = re.sub(r"(Run undo\.ps1 as ).*?(\.' \})", rf"\1{redaction.USER}\2", text)
    return f"\ufeff{UNDO_COPY_STOP}\r\n" + redaction.redact_text(text, keep, mask, hosts)


def _write_redacted_sources(zf: zipfile.ZipFile, sources: list[tuple[str, Path]], hostname: str, run_id: str,
                            logs: dict[str, str | None]) -> None:
    paths = dict(sources)
    report_data = _load_report_json(paths.get(ARC_REPORT_JSON))
    job = report_data.get("job") if report_data is not None and isinstance(report_data.get("job"), dict) else {}
    # What the technician typed in stays readable; the computer name does not.
    keep = [str(value) for value in job.values()]
    hosts = [hostname, *redaction.local_hostnames()]
    # The package is saved on the client PC: its profile folders name the
    # people to hide even where a name is printed without its path.
    mask = redaction.local_profile_names() + redaction.local_account_names()
    # Plus every target user (research G25) the audit log recorded: an
    # AzureAD or renamed account need not match its profile folder name.
    if ARC_AUDIT_LOG in paths:
        mask += redaction.account_names(_audit_texts(paths[ARC_AUDIT_LOG], "target_user"))
    redacted_report = report.redact_report_data(report_data, mask) if report_data is not None else None
    for arcname, source in sources:
        if arcname == ARC_REPORT_JSON and redacted_report is not None:
            _write_bytes(zf, arcname, json.dumps(redacted_report, indent=2, ensure_ascii=False).encode("utf-8"))
        elif arcname == ARC_REPORT_JSON:
            text = _unescape_json_text(source.read_text(encoding="utf-8", errors="replace"))
            _write_bytes(zf, arcname, redaction.redact_text(text, keep, mask, hosts).encode("utf-8"))
        elif arcname == ARC_REPORT_HTML:
            _write_bytes(zf, arcname, _redacted_report_html(redacted_report, source, keep, mask, hosts))
        elif arcname == ARC_AUDIT_LOG:
            _write_bytes(zf, arcname, _redacted_audit_log(source, keep, mask, hosts))
        elif arcname in logs:
            # Scanner logs list file paths - user names included. Also undo.ps1.
            text = logs[arcname]
            if text is None:
                continue  # Named in README.txt.
            if arcname == ARC_UNDO:
                # Its report path names the PC in front of "_", where a whole word does not end.
                text = _redacted_undo_script(text, keep, mask, [*hosts, f"{hostname}_{run_id}"])
            else:
                text = redaction.redact_text(text, keep, mask, hosts)
            _write_bytes(zf, arcname, text.encode("utf-8"))


def build_handoff_zip(
    state_dir: Path, hostname: str, run_id: str, dest_path: Path,
    include_diagnostics: bool = False, dry_run: bool = False,
    progress: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    redact: bool = False,
) -> Path:
    """Write PortableFix_<host>_<run_id>.zip-style package to `dest_path`.

    Written to a temp file next to the destination and moved into place with
    os.replace, so a full/yanked USB stick never leaves a truncated zip under
    the final name. Raises ValueError for an unsafe hostname/run_id or when
    none of the run's files exist, OSError when writing fails, and
    HandoffCancelled when `should_stop` ends the diagnostics collection.

    include_diagnostics runs the Windows reports (minutes - call it from a
    worker thread) and adds them under diagnostics/; with it off no command
    is started at all.

    redact masks personal data in the package's copies of the report, the
    audit log and undo.ps1 (research G20); the files on disk stay as they are.
    """
    sources = package_sources(state_dir, hostname, run_id)
    if not sources:
        raise ValueError(f"no files found for run {run_id!r}")
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    # Reports go to a private temp folder on the client PC, not next to the
    # zip: other programs write them, and a slow USB stick would only make
    # msinfo32/dxdiag slower. Removed again right after zipping.
    diag_dir = Path(tempfile.mkdtemp(prefix="pf-diag-")) if include_diagnostics else None
    try:
        diag_results: list[DiagnosticResult] = []
        if diag_dir is not None:
            diag_results = collect_diagnostics(diag_dir, progress, should_stop)
        fd, tmp_name = tempfile.mkstemp(prefix=".handoff-", suffix=".tmp", dir=dest_path.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as zf:
                shown = redaction.PC if redact else hostname  # the client copy names no computer
                readme = README_TEXT.format(hostname=shown, run_id=run_id)
                if redact:
                    readme += REDACTED_README_NOTE
                    logs = {arcname: _decode_scanner_log(source.read_bytes()) for arcname, source in sources
                            if arcname.startswith(ARC_SCANNERS_DIR + "/")}
                    logs.update((arcname, _decode_undo_script(source.read_bytes())) for arcname, source in sources
                                if arcname == ARC_UNDO)
                    left_out = [arcname for arcname, text in logs.items() if text is None]
                    if left_out:
                        readme += LEFT_OUT_README_NOTE.format(files="\n".join(f"  {name}" for name in left_out))
                _write_text(zf, ARC_README, readme)
                if redact:
                    _write_redacted_sources(zf, sources, hostname, run_id, logs)
                else:
                    for arcname, source in sources:
                        zf.write(source, arcname=arcname)
                if diag_dir is not None:
                    _write_text(zf, ARC_DIAG_README, diagnostics_readme(
                        diag_results, shown, run_id, dry_run, redacted=redact,
                    ))
                    for result in diag_results:
                        if result.status == STATUS_OK and result.path is not None:
                            zf.write(result.path, arcname=f"{DIAG_DIR}/{result.arcname}")
            os.replace(tmp_path, dest_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    finally:
        if diag_dir is not None:
            # A report process killed on timeout may still hold its file for
            # a moment - a leftover in %TEMP% is harmless, a cleanup error
            # failing the handoff is not.
            shutil.rmtree(diag_dir, ignore_errors=True)
    return dest_path


class HandoffRunner(QThread):
    """Builds the package off the GUI thread when diagnostics are included."""

    # (index, total, report file name)
    progress = Signal(int, int, str)
    # (saved Path or None, error: "" | "no_files" | "failed" | "cancelled",
    # detail: the OSError of "failed", else text)
    result_ready = Signal(object, str, object)

    def __init__(self, state_dir: Path, hostname: str, run_id: str, dest_path: Path,
                 dry_run: bool = False, redact: bool = False, parent=None):
        super().__init__(parent)
        self._args = (Path(state_dir), hostname, run_id, Path(dest_path))
        self._dry_run = dry_run
        self._redact = redact
        self.finished.connect(self.deleteLater)

    def run(self) -> None:
        try:
            saved = build_handoff_zip(
                *self._args, include_diagnostics=True, dry_run=self._dry_run, redact=self._redact,
                progress=self.progress.emit, should_stop=self.isInterruptionRequested,
            )
        except HandoffCancelled:
            self.result_ready.emit(None, "cancelled", "")
        except ValueError as exc:
            self.result_ready.emit(None, "no_files", str(exc))
        except OSError as exc:
            self.result_ready.emit(None, "failed", exc)
        else:
            self.result_ready.emit(saved, "", "")

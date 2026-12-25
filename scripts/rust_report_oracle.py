"""Differential oracle for the reports of the Rust port
(rust/pfx-app/src/report/, branding.rs). Not shipped; runs the real
Python code and writes every result to JSON:

    python scripts/rust_report_oracle.py OUT.json TREE_DIR     # Windows

TREE_DIR (new or empty) receives made-up state folders, which the Rust test
reads again: keep it beside OUT.json. The clock, the computer name and the
Windows version of the reports are fixed.
"""
import base64
import copy
import json
import random
import re
import shutil
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import PySide6.QtCore  # noqa: F401
except ImportError:
    # Only report.ReportRunner needs Qt.
    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QThread = type("QThread", (), {})
    qtcore.Signal = lambda *a, **k: None
    sys.modules["PySide6"] = types.ModuleType("PySide6")
    sys.modules["PySide6.QtCore"] = qtcore

from portablefix import branding, history, intake, paths, redaction, report  # noqa: E402
from portablefix.i18n import translate  # noqa: E402
from portablefix.module_engine import load_all_modules  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "state_1x"
OS = "Windows-11-10.0.26200-SP0"
NOW = datetime(2026, 12, 20, 12, 30, 15, 123456, tzinfo=timezone.utc)
PNG = b"\x89PNG\r\n\x1a\n"
NAMES = {"people": ["Jan Novak", "servis-old"], "hosts": ["DESKTOP-AB12C", "dielna-pc01"]}
RUNS = [f"202612{day:02}T080000-0000000{day % 10}" for day in range(1, 7)]
rng = random.Random(8)

USER_MODULE = """
module_id: u01_shop
category: REPAIR
actions:
  - {id: shop_restart, label_sk: "Vlastn\u00e1", label_en: Own, risk: REQUIRES_REBOOT, command: "Write-Output 1"}
  - {id: shop_wipe, label_sk: "Vymaza\u0165", label_en: Wipe, risk: DESTRUCTIVE, command: "Write-Output 1"}
"""


def some(values, chance=0.85, other=None):
    return rng.choice(values) if rng.random() < chance else other


ODD = [None, True, False, 0, 1, -1, 0.0, 2.5, "", "x", "\u017elt\u00fd \U0001f600", [], {}, ["a", 1, None], {"a": [1.0]}, float("nan"), float("inf"),
       10**20, 1e300, 1e-7]
TIMES = ["2026-12-19T09:00:00.500000+00:00", "2026-12-19T09:10:00+00:00", "2026-12-19T09:10:00.499999+00:00", "2026-12-19T12:00:00+02:00",
         "2026-12-19T09:30:00", "2026-12-19T10:00:00Z", "2026-12-25T10:00:00+00:00", "20261219T0915", "nonsense", ""]
SUBJECTS = ["", "m01_fixture_basic/fx_failing", "m02_fixture_state/none", "u01_shop/shop_wipe", "a/b/c", "plain", "_uninstaller/7-Zip",
            "_uninstaller/orphan_cleanup:Old {x}", "_uninstaller/orphan_cleanup:B", "_winget/7zip.7zip", "_winget/Git.Git", "_uninstaller/", "_other/x"]
SENTENCES = [
    "Saved to continue after the restart: {}.", "Could not save the rest of the batch ({}) - start it again by hand.",
    "Continuing the batch after a restart (2 action(s): {}).", "Continuing the batch after a restart (x action(s): {}).",
    "Not in this version's catalog, not continued: {}.", "Technician declined to continue the batch after the restart: {}.",
    "m restarts Windows immediately. Saved to continue after the restart: {}.\n", "Saved to continue after the restart: {}. More.",
    "Saved to continue after the restart: a\nSaved to continue after the restart: {}.  \x1f\r\n", "Could not save the rest of the batch ({}", "{}"]
EVENTS = ["restore_point", "restore_point_decision", "restart_pending", "resumed_after_reboot", "resume_skipped", "resume_declined", "preflight",
          "hive_backup", "intake", "outtake", "work_timer", "work_timer", "batch_duration", "risk_declined", "running_programs_decision",
          "protected_program", "hive_backup_decision", "batch_review", "integrity_guard", "resume_hive_backup_missing"]
# What the window writes for them, and nearly that.
OUTPUTS = [
    "System Restore Point creation failed: <x> 'denied'", "System Restore Point creation failed.", "System Restore Point creation failed. \n",
    "\n System Restore Point creation failed 5", "System Restore Point creation failed\n", "System Restore Point creation failedX",
    "System Restore Point creation failed. More", "Registry hive backup saved: C:\\Backups\\<x>", "Registry hive backup saved.", "Registry hive backup saved\n",
    "Registry hive backup failed: disk full", "Registry hive backup failed", "Registry hive backup failed now", "Registry hive backup failed.\x1f",
    "Uninstall refused - protected program (gpu_driver).", "Uninstall refused (no_such_code)", "refused (Bad).", "refused ((a) ().", "refused (gpu_driver).. ",
    "Full registry hive backup requested; low_disk", "Registry hive backup of the first half not found: C:\\a.b, D:\\c.\n",
    "Registry hive backup of the first half not found: ", ""]
FINDINGS = ["disk.wear", "disk.smart", "boot.x", "sec.av", "upd"]


def finding(ids):
    raw = {"id": rng.choice(FINDINGS), "severity": rng.choice(["ok", "attention", "critical"]),
           "area": rng.choice(["disk", "crashes", "security", "updates", "battery", "boot", "hardware", "other"]),
           "msg_sk": some(["N\u00e1lez <b>", ""]), "msg_en": some(["Finding", ""]), "fix": rng.sample(ids + ["fx_gone"], rng.randrange(4))}
    if rng.random() < 0.1:
        raw[rng.choice(["id", "severity", "msg_en"])] = rng.choice(["?", None, 5])
    return {key: value for key, value in raw.items() if value is not None or key in ("severity", "area")}


def metric():
    kind = rng.choice(["disk", "disk", "battery", "x"])
    raw = {"kind": kind, "device": rng.choice(["00112233aabbccdd", "0" * 16, "f" * 16, "bad"]), "name": some(["ACME  SSD", "x" * 120, 5])}
    for name in ("wear_pct", "power_on_hours", "temperature_c", "full_charge_mwh", "cycle_count"):
        if rng.random() < 0.6:
            raw[name] = rng.choice([0, 1, 81, 12345, 38.5, 38.125, 0.1, 0.30000000000000004, 1e11, 1e13, True, None, "5", -2.675, 2.675])
    return raw


def text(limit):
    return rng.choice(["", "  ", "Nejde zvuk", " a\nb ", "x" * (limit - 1) + "  y", "\U0001f600" * (limit + 5), "\x1c z\u00a0", None, 5, ["x"]])


def intake_form():
    flags = [*intake.CONDITION_FLAGS, "burnt", 1, None]
    raw = {"problem": text(2000), "condition": text(1000), "accessories": text(500), "password": "secret",
           "condition_flags": rng.choice([rng.sample(flags, rng.randrange(6))] * 4 + ["scratches", None]),
           "backup": rng.choice(["", *intake.BACKUP_CHOICES, "no", None]), "password_handling": rng.choice(["", *intake.PASSWORD_CHOICES, 5])}
    return rng.choice([raw] * 9 + [{}, [], "x", None])


def outtake_form():
    checks = {key: rng.choice([*intake.CHECK_RESULTS, "", "maybe", None, 1]) for key in rng.sample([*intake.OUTTAKE_CHECKS, "smell"], rng.randrange(8))}
    raw = {"checks": rng.choice([checks] * 6 + [[], None]), "handed_to": text(120), "handed_at": text(32)}
    return rng.choice([raw] * 9 + [{}, [], 5])


def event(ids):
    kind = rng.choice(EVENTS)
    entry = {"module_id": "_system", "action_id": kind, "timestamp": rng.choice(TIMES), "exit_code": rng.choice([0, 0, 1, None]),
             "dry_run": rng.random() < 0.2, "output": "Text \u201e\u0160\u201c", "subject": rng.choice(SUBJECTS), "decision": rng.choice(["proceed", "skip", "confirmed", "override", "", "start"]),
             "risk": rng.choice(["", "MODERATE"]), "warning_text": rng.choice(["", "Zavrie \u201eChrome\u201c & <b>"]), "restore_point_sequence": some([5, 6]), "target_user": "PC\\Jana",
             "target_user_sid": "S-1-5-21-1", "target_user_status": rng.choice(["", "unknown", "same", "different", "no_user"]), "elevated": True}
    if rng.random() < 0.6:
        entry["output"] = rng.choice(OUTPUTS)
    if rng.random() < 0.5:
        entry["subjects"] = [rng.choice(SUBJECTS) for _ in range(rng.randrange(5))]
    if kind.startswith("res") and "point" not in kind:
        listed = ", ".join(rng.sample([*ids, "fx_gone", " x.y", "z\nq"], rng.randrange(4)))
        entry["output"] = rng.choice(SENTENCES).replace("{}", listed)
    if kind in ("intake", "outtake"):
        entry["output"] = some([json.dumps(intake_form() if kind == "intake" else outtake_form())], 0.9, rng.choice(["{torn", "", None, 5]))
    if kind == "batch_duration":
        entry["output"] = some([json.dumps({"seconds": rng.choice([0, 5, 3600, 604800, 604801, -1, 2.0, True, None])})], 0.9, "[]")
    if kind == "work_timer":
        entry["decision"] = rng.choice(["start", "stop"])
    return entry


def action(ids):
    entry = {"module_id": rng.choice(["m01_fixture_basic", "m01_fixture_basic", "m02_fixture_state", "u01_shop", "m99_gone"]), "action_id": rng.choice([*ids, "fx_gone"]),
             "timestamp": rng.choice(TIMES), "exit_code": rng.choice([0, 0, 0, 0, 7, -2, -3, -4, 4294967295, None, 0.0, False]),
             "dry_run": rng.random() < 0.2, "output": rng.choice(["ok", "a\r\nb\t\x00\x7f\u2028", "\u017elt\u00fd <b>&", "\U0001f600", "C:\\Users\\jnovak\\x 192.168.1.23 Jan Novak",
                                                                 "l<1>\r\n" * rng.choice([249, 250, 251, 400])]),
             "command": rng.choice(["Write-Output 'x'\n", "", "Get-Item  \"a\" |\n  " * 9, "x" * 79 + " y z"]), "risk": rng.choice(["", "SAFE", "MODERATE", "REQUIRES_REBOOT", "REQUIRES_REBOOT", "UNKNOWN"]), "warned": rng.random() < 0.5,
             "elevated": rng.random() < 0.95, "warning_text": "W", "decision": rng.choice(["", "", "already_applied"]), "items": ["a", "b"],
             "duration_sec": rng.choice([0, 1, 2.35, 0.25, 59.96, 75, 3600.5, -1, None, True]), "target_user_status": "same", "target_user": "PC\\Jan"}
    entry["findings"] = [finding(ids) for _ in range(rng.choice([0, 0, 1, 3]))]
    entry["metrics"] = [metric() for _ in range(rng.choice([0, 0, 1, 3]))]
    return entry


def damage(entry):
    """One field gone or of a type nobody expects."""
    key = rng.choice(list(entry))
    if rng.random() < 0.4:
        del entry[key]
    else:
        # shortcut: Rust counts seconds up to 2**127.
        entry[key] = rng.choice([value for value in ODD if key != "duration_sec" or value != 1e300])
    return entry


def log_bytes(ids):
    lines = []
    for _ in range(rng.randrange(25)):
        entry = (event if rng.random() < 0.5 else action)(ids)
        if rng.random() < 0.08:
            entry = damage(entry)
        line = json.dumps(entry, ensure_ascii=rng.random() < 0.8).encode()
        if rng.random() < 0.05:
            line = rng.choice([line[:rng.randrange(len(line))], b"", b"  ", b"[1]", b"5", b"\xef\xbb\xbf" + line, b"\x0c " + line + b"\xc2\xa0", b'{"output": "\xe1"}',
                               line.replace(b"{", b'{"module_id": 1, "run_id": 2, ', 1)])
        lines.append(line + rng.choice([b"\n", b"\n", b"\r\n", b"\r"]))
    return b"".join(lines)


def snapshot(ids):
    free = rng.choice([100, 100.5, 99.99, 0.1, 12.345, None, "x", True])
    snap = {"taken_at": "x", "free_gb": free}
    if rng.random() < 0.5:
        snap.update({key: rng.choice([0, 5, 900.5, 2048, None]) for key in ("temp_user_mb", "recycle_bin_mb", "startup_entries", "mem_available_mb")},
                    temp_user_complete=rng.random() < 0.7)
    if rng.random() < 0.7:
        snap["autostart"] = rng.choice([rng.sample(["Run (user): A", "Task: \\B", "Service: \u010c", 5, "D"], 3), None, "x"])
    if rng.random() < 0.7:
        snap["checks"] = {aid: rng.choice(["APPLIED", "NOT_APPLIED", "UNKNOWN", None]) for aid in rng.sample([*ids, "zz", "aa", "\u017e"], 5)}
    return snap


def old_report(ids, run):
    data = {"run_id": run, "generated_at": rng.choice(TIMES), "snapshot_after": snapshot(ids), "actions": [action(ids) for _ in range(rng.randrange(6))]}
    if rng.random() < 0.15:
        data["redacted"] = rng.choice([True, False, 1])
    if rng.random() < 0.25:
        damage(data)
    raw = json.dumps(data, indent=2).encode()
    return rng.choice([raw] * 12 + [raw[:50], b"[]", b"{}", b"\xff", b"\xef\xbb\xbf{}", b""])


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def made_up_states(tree, ids):
    """(state folder, computer name) with a few runs, their reports and other files."""
    for number in range(250):
        state, host = tree / f"{number:03}", rng.choice(["DIELNA-PC01", "DIELNA-PC01", "A[1]_\u017d", "pc"])
        for run in RUNS:
            if rng.random() < 0.8:
                write(state / "Logs" / f"{run}.jsonl", log_bytes(ids))
            if rng.random() < 0.6:
                write(state / "Reports" / f"{host}_{run}{rng.choice(['.json'] * 5 + ['.JSON', '_client.json', 'x.json'])}", old_report(ids, run))
                if rng.random() < 0.5:
                    write(state / "Reports" / f"{host}_{run}.html", b"")
            if rng.random() < 0.2:
                write(state / "Reports" / f"{rng.choice(['OTHER', 'pc', host.lower()])}_{run}{rng.choice(['.json', '_client.json'])}", old_report(ids, run))
        yield state, host
    # More damaged reports than are stepped over, a report that is too large, a folder with a report's name.
    for number, bad in ((19, "damaged19"), (20, "damaged20")):
        state = tree / bad
        write(state / "Logs" / f"{RUNS[5]}.jsonl", log_bytes(ids))
        write(state / "Reports" / f"PC_{RUNS[0]}.json", b'{"run_id": "old", "actions": []}')
        for i in range(number):
            write(state / "Reports" / f"PC_{RUNS[1]}{i:02}.json", b"{")
        yield state, "PC"
    state = tree / "large"
    write(state / "Reports" / f"PC_{RUNS[0]}.json", b'{"run_id": "old", "actions": []}')
    write(state / "Reports" / f"PC_{RUNS[1]}.json", b'{"actions": []}' + b" " * (10 * 1024 * 1024))
    (state / "Reports" / f"PC_{RUNS[2]}.json").mkdir()
    yield state, "PC"


class Clock(datetime):
    moment = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.moment


def report_case(out, state, host, run, modules, given):
    """The files of generate_report, or how it failed. The folder is left as it was."""
    folder = state / "Reports"
    files = dict(zip(("html", "json", "client_html", "client_json"),
                     (*history.run_report_paths(folder, host, run), *history.client_report_paths(folder, run))))
    kept = {path: path.read_bytes() if path.exists() else None for path in files.values()}
    case = {"base": state.relative_to(out).as_posix(), "host": host, "run": run, **given, "now": (Clock.moment - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)}

    def written(redact):
        report.generate_report(state, run, modules, given["language"], given["before"], given["after"], given["job"], given["fallback"], redact, given["branding"])
        return {name: short(path.read_bytes().decode("utf-8")) for name, path in files.items() if redact or name == "json"}

    with mock.patch.object(report.socket, "gethostname", return_value=host):
        try:
            case.update(written(True))
        except ERRORS as exc:
            case["error"] = repr(exc)
            # A page that cannot be made still leaves the data to compare.
            with mock.patch.object(report, "_render_html", return_value=""):
                try:
                    case.update(written(False))
                except ERRORS:
                    pass
    for path, before in kept.items():
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
    return case


ERRORS = (TypeError, KeyError, AttributeError, ValueError, OverflowError, OSError)


def short(page):
    """A page without its constant CSS and script (resources/ holds both)."""
    for name, constant in (("css", report._CSS), ("js", report._JS)):
        page = page.replace(constant.replace("\n", "\r\n"), f"{{{{{name}}}}}", 1).replace(constant, f"{{{{{name}}}}}", 1)
    return page


def edited(value):
    """A report.json somebody changed: one field, at any depth, gone or of another type."""
    while True:
        keys = list(value) if isinstance(value, dict) else range(len(value))
        key = rng.choice(keys)
        if not value[key] or not isinstance(value[key], (dict, list)) or rng.random() < 0.2:
            break
        value = value[key]
    if rng.random() < 0.3:
        del value[key]
    else:
        # Python walks a text or a mapping where a list belongs; Rust takes it as empty.
        odd = [value for value in ODD if isinstance(value, list)] if isinstance(value[key], list) else ODD
        value[key] = copy.deepcopy(rng.choice([value for value in odd if key != "duration_sec" or value != 1e300]))


def saved_cases(reports):
    """Pages made again from a saved report.json: the fixtures', of every version, and edited ones."""
    texts = [path.read_text(encoding="utf-8") for path in sorted(FIXTURES.glob("*/Reports/*.json"))]
    for case in rng.sample([c for c in reports if "client_json" in c], 700):
        data = json.loads(case[rng.choice(["json", "client_json"])])
        for _ in range(rng.randrange(1, 4)):
            edited(data)
        texts.append(json.dumps(data))
    cases = []
    for text in texts:
        case = {"json": text}
        try:
            case["html"] = short(report.render_report_html(json.loads(text)))
        except ERRORS as exc:
            case["error"] = repr(exc)
        cases.append(case)
    return cases


def given_by_the_window(ids):
    logo = base64.b64encode(PNG + b"abc").decode()
    brand = {"company": rng.choice(["  Servis \u017dilina ", "", "x" * 130, 5]), "company_id": rng.choice(["123", None]), "contact": rng.choice(["a\nb", " "]),
             "logo": rng.choice([logo, logo + "=", "", None, base64.b64encode(b"GIF89a").decode(), base64.b64encode(b"\xff\xd8\xff" + b"0" * (256 * 1024 - 3)).decode() if rng.random() < 0.02 else logo])}
    return {"language": rng.choice(["sk", "en", "de"]), "before": some([snapshot(ids)], 0.95, {}), "after": some([snapshot(ids)], 0.95, {}),
            "job": rng.choice([None, "x", {}, {"technician": " J\u00e1n ", "client": rng.choice(["", "Klient <s.r.o.>"]), "note": "a\nb", "x": 1}, {"client": 5, "note": "\u00a0"}]),
            "fallback": rng.random() < 0.2, "branding": rng.choice([None, brand, brand, "x"])}


def history_case(out, state, host):
    folder = state / "Reports"
    runs = [{"run_id": r.run_id, "date": r.display_date(), "actions": r.action_count, "failed": r.failed_count, "dry_run": r.dry_run,
             "html": r.html_path.name if r.html_path else None, "json": r.json_path.name} for r in history.recent_runs(folder, host, 5, RUNS[2])]
    return {"base": state.relative_to(out).as_posix(), "host": host, "exclude": RUNS[2], "runs": runs,
            "durations": [list(pair) for pair in history.typical_durations(folder, host).items()]}


def form_cases():
    cases = []
    for _ in range(1000):
        for kind, cls, raw in (("intake", intake.IntakeForm, intake_form()), ("outtake", intake.OuttakeForm, outtake_form())):
            form = cls.from_dict(raw)
            cases.append({"kind": kind, "raw": raw, "form": form.to_dict(), "empty": form.is_empty(), "output": intake.form_to_output(form)})
    return cases


def logo_cases(out, tree):
    cases = []
    for i, data in enumerate((PNG, PNG[:7], b"", b"\xff\xd8\xff", b"GIF89a", PNG + b"0" * (branding.MAX_LOGO_BYTES - 8), PNG + b"0" * branding.MAX_LOGO_BYTES, None)):
        path = tree / f"logo{i}.txt"
        if data is not None:
            path.write_bytes(data)
        try:
            result = {"logo": branding.load_logo_file(path)}
        except branding.LogoError as exc:
            result = {"error": exc.code}
        cases.append({"file": path.relative_to(out).as_posix(), **result})
    return cases


def os_cases():
    cases = []
    for product in (1, 2, 3):
        for build in (10240, 17762, 17763, 19045, 20347, 20348, 21999, 22000, 26099, 26100, 26200):
            version = types.SimpleNamespace(product_type=product, major=10, minor=0, build=build, service_pack_major=0)
            with mock.patch.object(sys, "getwindowsversion", return_value=version):
                cases.append({"workstation": product == 1, "build": build, "text": paths.os_version_text()})
    return cases


def main(argv):
    if len(argv) != 3 or sys.platform != "win32":
        print(__doc__)
        return 2
    out, tree = Path(argv[1]).resolve().parent, Path(argv[2]).resolve()
    if out not in tree.parents or (tree.exists() and any(tree.iterdir())):
        print(f"{tree} is not empty or not beside {argv[1]}")
        return 2
    app = tree / "app"
    shutil.copytree(FIXTURES / "Modules", app / "Modules")
    write(app / "UserModules" / "u01_shop" / "actions.yaml", USER_MODULE.encode())
    modules, errors = load_all_modules(app / "Modules", app / "UserModules")
    assert not errors and modules[-1].custom, errors
    ids = [a.id for m in modules for a in m.actions]

    states = list(made_up_states(tree / "made-up", ids))
    for name in ("v1.5.0", "v1.23.0", "current", "damaged"):
        shutil.copytree(FIXTURES / name, tree / name)
        states.append((tree / name, "DIELNA-PC01"))
    data = {"modules": app.relative_to(out).as_posix(), "app_version": report.APP_VERSION, "os": OS, "real_os": paths.os_version_text(), "names": NAMES,
            "history": [history_case(out, state, host) for state, host in states], "reports": []}
    with mock.patch.object(report, "datetime", Clock), mock.patch.object(report, "os_version_text", return_value=OS), \
            mock.patch.object(redaction, "local_profile_names", return_value=NAMES["people"]), \
            mock.patch.object(redaction, "local_account_names", return_value=[]), \
            mock.patch.object(redaction, "local_hostnames", return_value=NAMES["hosts"]):
        for state, host in states:
            runs = sorted(p.stem for p in (state / "Logs").glob("*.jsonl")) or [RUNS[5]]
            for run in [*runs, "none"]:
                Clock.moment = rng.choice([NOW, NOW.replace(microsecond=0), NOW - timedelta(days=30)])
                data["reports"].append(report_case(out, state, host, run, modules, given_by_the_window(ids)))
    data["saved"] = saved_cases(data["reports"])
    data.update({"forms": form_cases(), "logos": logo_cases(out, tree), "os_versions": os_cases(),
                 "durations": [[s, intake.format_duration(s)] for s in (-1, 0, 59, 60, 3599, 3600, 3900, 360000)]})
    whole = [json.loads(c["json"]) for c in data["reports"] if "json" in c]
    failed = [c["error"] for c in data["reports"] if "error" in c]
    counts = {key: sum(key in r for r in whole) for key in ("intake", "outtake", "work_time", "branding", "trends", "new_autostart", "drift")}
    print({key: len(value) for key, value in data.items()}, counts, f"stopped Python: {len(failed)}", sorted(set(failed))[:20])
    assert min(counts.values()) > 20 and len(failed) < len(whole) / 10
    errors = [c["error"] for c in data["saved"] if "error" in c]
    print(f"saved reports: {len(data['saved'])}, stopped Python: {len(errors)}")
    # Every text the page can show is on some page.
    pages = "\n".join(c["html"] + c["client_html"] for c in data["reports"] if "html" in c and c["language"] == "en")
    source = (ROOT / "portablefix" / "report.py").read_text(encoding="utf-8").split("def _render_facts", 1)[1]
    texts = {key: report.html.escape(translate(key, "en")).split("{")[0] for key in re.findall(r'"((?:report|snapshot|trend)_[a-z_]+)"', source)}
    unseen = {key for key, text in texts.items() if text != key and text not in pages}
    assert not unseen, unseen
    Path(argv[1]).write_text(json.dumps(data), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

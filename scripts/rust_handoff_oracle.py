"""Differential oracle for the hand-over package of the Rust port (phase 1,
rust/pfx-app/src/handoff.rs). Not shipped; runs the real Python code:

    python scripts/rust_handoff_oracle.py OUT.json WORK_DIR

WORK_DIR receives made-up state folders and Python's packages; the Rust test
builds its own from the same folders and compares every file inside. The
Windows reports are only read; msinfo32 and dxdiag (minutes) are not started.
"""
import json
import random
import shutil
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import handoff, redaction, report  # noqa: E402
from portablefix.ops import ps_str  # noqa: E402

rng = random.Random(1)
FIXTURES = ROOT / "tests" / "fixtures" / "state_1x"
REPORTS = sorted(FIXTURES.glob("current/Reports/*.json")) + sorted(FIXTURES.glob("v1.*/Reports/*.json"))
RUN = "20260924T100000-abcd1234"
HOST = "PC-KLIENT"
ENGINE_RUN = "20260924T100001-ffff1111"
NAMES = {"profiles": ["Jan Novak", "eva.kovacova"], "accounts": ["servis-old"], "hosts": ["DESKTOP-AB12C", "pc-klient"]}
SECRETS = [
    "SerialNumber : 5CD1234XYZ\nCleaned C:\\Users\\jnovak\\AppData\\Local\\Temp",
    "IPv4 192.168.1.23 MAC 00-1A-2B-3C-4D-5E\r\nSSID : Novakovci", "Joined Novakovci", "PC\\Jan Novak", "servis-old",
    "Owner novak, eva.kovacova@example.com", "on DESKTOP-AB12C and PC-KLIENT", "key VK7JG-NPHTM-C97JM",
    "S-1-5-21-1111111111-2222222222-3333333333-1001", "Ji\u0159\u00ed \U0001f600 <b>&amp;</b>", "Klient s.r.o.", "ok", "",
]


def text():
    return rng.choice([" | ", "\n"]).join(rng.sample(SECRETS, rng.randint(1, 4)))


def odd():
    return rng.choice([None, True, 0, 1.5, "", "x", [], {}, ["Jan Novak", {"a": "192.168.1.23"}], {"hostname": "PC-KLIENT"}])


def metrics():
    return [rng.choice([{"name": "disk_wear", "device": rng.choice(["0123456789abcdef", "\u017e", 5, None]), "value": 3}, "x"])
            for _ in range(rng.randrange(3))]


def report_data():
    data = {
        "run_id": rng.choice([RUN, RUN, None, 7]), "hostname": rng.choice([HOST, "ABCD1-EFGH2", "", None]),
        "language": "sk", "job": {"technician": "J\u00e1n", "client": "Klient s.r.o.", "note": rng.choice(["", None, 5, ["a"]])},
        "target_user": {"user": rng.choice(["AzureAD\\JanNovak", "", None]), "status": "different"},
        "actions": [{"action_id": "a", "output": text(), "metrics": metrics()} for _ in range(rng.randrange(4))],
        "trends": metrics(), "outtake": {"handed_to": rng.choice(["Eva Kovacova", "", None]), "note": text()},
        "branding": rng.choice([None, {"company": "Servis Novak", "logo": "TmFtZQ==", "logo_mime": "image/png"}]),
        "system": {text(): text()}, "redacted": False,
    }
    if rng.random() < 0.5:
        # A real report with these texts in it: the page is rendered again.
        real = json.loads(rng.choice(REPORTS).read_bytes())
        for action in real["actions"]:
            action.update(output=text(), metrics=metrics())
        return {**real, **{key: data[key] for key in ("job", "target_user", "outtake", "branding") if data[key]}}
    for key in rng.sample([k for k in data if k not in ("actions", "trends")], rng.randrange(4)):
        if rng.random() < 0.5:
            del data[key]
        else:
            data[key] = odd()
    return data


def audit_line():
    entry = {"run_id": RUN, "hostname": HOST, "output": text(), "metrics": metrics(),
             "target_user": rng.choice(["AzureAD\\JanNovak", "PC-KLIENT\\eva", "", None])}
    if rng.random() < 0.5:
        entry["engine_run"] = rng.choice([ENGINE_RUN, ENGINE_RUN, RUN, "", None, "../x", f"../Backups/{ENGINE_RUN}"])
    line = json.dumps(entry)
    roll = rng.random()
    if roll < 0.2:
        line = line[:rng.randrange(len(line))]  # a torn write
    elif roll < 0.3:
        line = json.dumps(rng.choice([text(), 5, None, [text()], {"a": float("nan")}]))
    return line.encode() + rng.choice([b"\n", b"\n", b"\r\n", b"\r", b"\n\n", b"\xff\xe1\n", b"\xf0\x9f\n"])


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def made_up_state(state: Path) -> None:
    """Some of the files a run can leave, whole, foreign or damaged."""
    page = ("<html>\r\n<pre>" + text() + "</pre> &lt;ip&gt; 10.1.2.3</html>").encode()
    if rng.random() < 0.8:
        write(state / "Reports" / f"{HOST}_{RUN}.html", rng.choice([page, page + b"\xff\xfe"]))
    if rng.random() < 0.8:
        body = json.dumps(report_data(), ensure_ascii=rng.random() < 0.5, indent=rng.choice([None, 2])).encode()
        body = rng.choice([body, body, body, body[:-3], b"\xef\xbb\xbf" + body, b"[" + body + b"]", body + b"\xff"])
        write(state / "Reports" / f"{HOST}_{RUN}.json", body)
    write(state / "Logs" / f"{RUN}.jsonl", b"".join(audit_line() for _ in range(rng.randrange(6))))
    backups = state / "Backups" / RUN
    if rng.random() < 0.5:
        body = "Copy-Item 'C:\\Users\\jnovak\\x'\r\n"
        full = (
            f"# PortableFix undo script\r\n# computer: {HOST}\r\n# full report: C:\\Users\\jnovak\\Reports\\{HOST}_{RUN}.html\r\n\r\n"
            "# undo step 1 of 1\r\n& { try {\r\n# a: restores (C:\\Users\\Jan Novak\\a.json)\r\n"
            f"Write-Output 'Skipped the HKCU values of {HOST}\\eva (S-1-5-21-1-2-3-4): x. Run undo.ps1 as {HOST}\\eva.' }}\r\n"
            f"# C:\\Users\\jnovak in a value\r\n{body}"
            f"$a = {ps_str('C:' + chr(92) + 'Users' + chr(92) + 'O\u2019Brien' + chr(92) + 'x')}, 'HKU\\S-1-5-21-1-2-3-1001_Classes'\r\n"
            "$b = ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('/w=='))), 'C:\\Users\\J\u00e1n Kov\u00e1\u010d\\y'\r\n"
        )
        data = ("\ufeff" + rng.choice([body, full, full.replace("\r\n", "\n")])).encode()
        write(backups / "undo.ps1", rng.choice([data, data, data, data + b"\xe1", full.encode("utf-16")]))
    if rng.random() < 0.5:
        logs = backups / "scanners" / rng.choice(["msert_scan", "KVRT"]) / "logs"
        found = "Threat in C:\\Users\\jnovak\\a.exe\r\nUser: Jan Novak \u0159" + rng.choice(["", "\u2026 \u2022\u2122\u2500", "\U0001f601", "\U0001f600"])
        for name, encoding in (("b.log", "utf-8"), ("A.txt", "utf-8-sig"), ("c.log", "utf-16"), ("\u017elt\u00fd.log", "cp1250")):
            write(logs / name, found.encode(encoding, errors="replace"))
        write(logs / "d.log", b"\xfe\xff" + found.encode("utf-16-be") + b"x")
        write(logs / "e.log", found.encode("utf-16-le") + rng.choice([b"", b"x", b"\0\0", b" Jan Novak"]))
        write(logs / "f.log", found.encode("utf-16-be") + rng.choice([b"", b"x", b"\0\0", b" Jan Novak"]))
        write(logs / "g.log", found.encode() + rng.choice([b"\0", b"\0" * 200]))
        for name, mark, encoding in (("i.log", b"", "utf-16-le"), ("j.log", b"", "utf-16-be"),
                                     ("k.log", b"\xff\xfe", "utf-16-le"), ("l.log", b"\xfe\xff", "utf-16-be")):
            body = found.encode(encoding)
            middle = rng.choice([b"", b"x", b"\0", b"Jan Novak ", b"\x00\xd8", b"\xd8\x00"])
            body = body[:20] + middle + body[20:]
            write(logs / name, mark + rng.choice([body, body, body + b"x", body[1:]]))
        write(logs / "m.log", b"\xff\xfe" + found.encode("utf-16-be"))
        write(logs / "h.log", bytes(rng.choice(b"\0\0ab\xc5\r\n") for _ in range(rng.randrange(8))))
        write(logs / "sub" / "x.log", b"x")
        write(logs.parent / "kvrt_data" / "base.dat", b"x")
        write(logs.parents[1] / "loose.log", b"x")
    if rng.random() < 0.5:
        logs = state / "Backups" / ENGINE_RUN / "scanners" / "msert_scan" / "logs"
        write(logs / "b.log", b"Threat in C:\\Users\\jnovak\\b.exe\r\n")
    write(state / "Data" / "settings.json", b"{}")
    write(state / "Logs" / "20260901T080000-ffff0000.jsonl", b"another run\n")


def package(state: Path, host: str, run: str, dest: Path, redact: bool, names=None, **options) -> dict:
    """What Python packs; `rendered`: whether it could render the report page again."""
    rendered = []
    render = report.render_report_html

    def recorded(data):
        page = render(data)
        rendered.append(page)
        return page

    patches = [mock.patch.object(report, "render_report_html", recorded)]
    if names is not None:
        patches += [mock.patch.object(redaction, "local_profile_names", lambda users_dir=None: list(names["profiles"])),
                    mock.patch.object(redaction, "local_account_names", lambda: list(names["accounts"])),
                    mock.patch.object(redaction, "local_hostnames", lambda: list(names["hosts"]))]
    case = {"state": str(state), "host": host, "run": run, "redact": redact, "names": names, "zip": None}
    for patch in patches:
        patch.start()
    try:
        case["zip"] = str(handoff.build_handoff_zip(state, host, run, dest, redact=redact, **options))
    except ValueError as exc:
        # Refused, never a crash on content (an encoding error is a ValueError too).
        assert type(exc) is ValueError, exc
    finally:
        for patch in patches:
            patch.stop()
    case["rendered"] = bool(rendered)
    return case


def package_cases(work: Path) -> list[dict]:
    states = []
    for page in sorted(FIXTURES.glob("*/Reports/*.*")):
        host, _, run = page.stem.partition("_")
        if (page.parents[1], host, run) not in states:
            states.append((page.parents[1], host, run))
    assert len(states) >= 4
    for n in range(200):
        state = work / f"state{n}"
        made_up_state(state)
        try:
            handoff.report.redact_report_data(json.loads((state / "Reports" / f"{HOST}_{RUN}.json").read_bytes()), [])
        except (AttributeError, TypeError):
            # Fields Python's own redaction stumbles over: no package to compare.
            shutil.rmtree(state)
            continue
        except (OSError, ValueError):
            pass
        states.append((state, HOST, RUN))
    (work / "empty").mkdir()
    states.append((work / "empty", HOST, RUN))
    return [package(state, host, run, work / f"{n}-{redact}.zip", redact, NAMES)
            for n, (state, host, run) in enumerate(states) for redact in (False, True)]


def name_cases(work: Path) -> list[dict]:
    state = work / "names"
    good = ["PC-\u017dilina", "a b", "x.", "~", "{hostname}{run_id}", "x" * 80]
    bad = ["", " ", ".", "..", "a..b", " x", "x ", "x\n", "\x1cx", "x\u00a0", "a/b", "a\\b", "C:evil", "x\x00y", "x\x1fy",
           "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b", "../x", "x" * 201]
    for name in good:
        write(state / "Logs" / f"{name}.jsonl", b"{}\n")
    cases = []
    for name in good + bad:
        for host, run in ((name, "ok"), ("PC", name)):
            case = {"state": str(state), "host": host, "run": run, "sources": None}
            try:
                case["sources"] = [[arc, str(path)] for arc, path in handoff.package_sources(state, host, run)]
            except ValueError:
                pass
            cases.append(case)
    return cases


def readme_cases() -> list[dict]:
    statuses = [handoff.STATUS_OK, handoff.STATUS_SKIPPED, handoff.STATUS_FAILED, handoff.STATUS_TIMEOUT]
    cases = []
    for n in range(40):
        specs = rng.sample(handoff.DIAGNOSTIC_REPORTS, rng.randrange(10))
        results = [handoff.DiagnosticResult(s.arcname, rng.choice(statuses), rng.choice(["", "exit 5"])) for s in specs]
        dry_run, redacted = bool(n & 1), bool(n & 2)
        with mock.patch.object(handoff, "datetime", SimpleNamespace(now=lambda: datetime(2026, 9, 4, 7, 5, 9))):
            shown = handoff.diagnostics_readme(results, HOST, RUN, dry_run, redacted=redacted)
        cases.append({"results": [[r.arcname, r.status, r.detail] for r in results], "host": HOST, "run": RUN,
                      "created": "2026-09-04 07:05", "dry_run": dry_run, "redacted": redacted, "text": shown})
    return cases


def live_case(work: Path) -> dict:
    """The names of this PC and its real reports, without the two slow ones."""
    state = work / "live"
    made_up_state(state)
    quick = tuple(s for s in handoff.DIAGNOSTIC_REPORTS if s.argv[0] not in ("msinfo32", "dxdiag"))
    collect = handoff.collect_diagnostics
    with mock.patch.object(handoff, "collect_diagnostics", lambda *args: collect(*args, reports=quick)):
        case = package(state, HOST, RUN, work / "live.zip", True, include_diagnostics=True, dry_run=True)
    case["people"] = redaction.local_profile_names() + redaction.local_account_names()
    case["hosts"] = redaction.local_hostnames()
    return case


def main() -> None:
    out, work = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True)
    result = {
        "specs": [{"arcname": s.arcname, "argv": s.argv, "timeout_sec": s.timeout_sec, "stdout_report": s.stdout_report,
                   "sk": s.sk, "en": s.en, "requires": s.requires} for s in handoff.DIAGNOSTIC_REPORTS],
        "names": name_cases(work),
        "readmes": readme_cases(),
        "packages": package_cases(work),
        "live": [live_case(work)] if sys.platform == "win32" else [],
    }
    out.write_text(json.dumps(result), encoding="utf-8")
    print({name: len(cases) for name, cases in result.items()})
    packages = result["packages"]
    print(sum(1 for c in packages if c["rendered"]), "pages rendered again,",
          sum(1 for c in packages if c["redact"] and not c["rendered"]), "masked as text")


if __name__ == "__main__":
    main()

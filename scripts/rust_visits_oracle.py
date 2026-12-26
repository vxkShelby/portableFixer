"""Differential oracle for the visits log and the client-data purge of the
Rust port (rust/pfx-app/src/visits.rs and retention.rs). Not shipped; runs
the real Python code and writes every result to JSON:

    python scripts/rust_visits_oracle.py OUT.json TREE_DIR     # Windows

TREE_DIR (new or empty) receives made-up state folders, each twice: Python
purges the first copy, the Rust test the second. Nothing else is deleted.
"""
import _winapi
import json
import os
import random
import shutil
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import retention, visits  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "state_1x"
NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
rng = random.Random(1)


def dates():
    """generated_at values: real ones, changed ones, times without a zone around the clock changes."""
    good = ["2026-09-24T10:00:00+00:00", "2026-12-07T08:00:01.123456+00:00", "2026-07-01T23:59:59.9999999-05:30", "20260924T100000Z",
            "2026-09-24", "20260924", "2026-09-24T10", "2026-09-24 10:15", "2026-09-24T101530,5+0200", "2026-09-24T10:15:30+01:02:03.5"]
    out = [*good, None, True, 20260924, 20260924.12, "", "None", [], {}, "2026-02-29", "2024-02-29T00:00", "0001-01-01T00:00:00+14:00",
           "9999-12-31T23:59:59-14:00", "3000-12-31T23:59:59+00:00", "3001-06-01T00:00:00+00:00", "1970-01-01T00:00:00+00:00",
           "1970-01-01T12:00:00", "1970-01-02T12:00:00", "1970-01-03T12:00:00", "1969-12-31T23:59:59+00:00", "2026-09-24\u017e10:00",
           "2026-09-24T10:00:00+24:00", "2026-09-24T10:00:00-23:59", "2026-09-24T24:00:00", "2026-09-24T", "2026-09-24T1"]
    for year in (1985, 2026, 2030):
        for day in (28, 29, 30, 31):
            for month in (3, 10):
                out += [f"{year}-{month:02}-{day}T{hour:02}:{minute}:00{zone}" for hour in range(5) for minute in (15, 59) for zone in ("", "Z")]
    for _ in range(1500):
        text = list(rng.choice(good))
        for _ in range(rng.randrange(1, 3)):
            at = rng.randrange(len(text))
            text[at:at + rng.randrange(2)] = rng.choice("0123456789:-+.,TZ ")
        # ISO week dates are a listed difference.
        if "W" not in text:
            out.append("".join(text))
    return out


def odd_report():
    numbers = [0, 1, 59, 60, 3725, 4.2, 0.0, 0.9, -1, True, False, None, "5", float("nan"), 10**20, 1e30]
    texts = ["J\u00e1n", "Nov\u00e1k; s.r.o.", 'Smith "Co"', "=cmd|' /c calc'!A1", "+421", "-x", "@a", "\tx", "\rx", "a\nb", "a\r\nb",
             "<b>&'", " PC ", "\u00a0", "", None, 0, 5, 1.5, True, ["x"], {"a": None}, "\U0001f600"]

    def some(values, chance=0.8):
        return rng.choice(values) if rng.random() < chance else None

    def action():
        entry = {"exit_code": rng.choice([0, 0, 0, 1, 0.0, False, True, None, "0"]), "dry_run": rng.choice([True, True, False, 1])}
        if rng.random() < 0.7:
            entry["duration_sec"] = rng.choice(numbers)
        return rng.choice([entry] * 8 + ["junk", {}])

    data = {
        "run_id": some(["20260901T080000-aaaaaaaa", "r1", "", 7, None], 0.6), "hostname": some(texts), "generated_at": some(["2026-09-24T10:00:00+00:00", "x"]),
        "job": rng.choice([{"technician": some(texts), "client": some(texts)}] * 5 + ["x", None]),
        "work_time": rng.choice([{"batch_seconds": some(numbers), "timer_seconds": some(numbers)}] * 5 + ["x", None]),
        "actions": rng.choice([[action() for _ in range(rng.randrange(5))]] * 9 + ["x"]),
    }
    return {key: value for key, value in data.items() if value is not None or rng.random() < 0.5}


def visit_cases(tree):
    folder = tree / "Reports"
    folder.mkdir(parents=True)
    # Never the same run id twice: those keep the folder's order, which NTFS sorts and other file systems do not.
    for i, value in enumerate(dates()):
        (folder / f"DATE_{i:05}.json").write_text(json.dumps({"hostname": "PC", "generated_at": value, "actions": []}), encoding="utf-8")
    for i in range(1500):
        stem = rng.choice(["PC", "A_B", "\u017dLT\u00dd", "."]) + f"_{i:05}x"
        (folder / f"{stem}{rng.choice(['.json', '.json', '.JSON'])}").write_text(json.dumps(odd_report()), encoding="utf-8")
    raw = {"BAD_1.json": b"{not json", "LIST_1.json": b"[1]", "BINARY_1.json": b"\xff\xfe\x00bad", "BOM_1.json": b'\xef\xbb\xbf{"actions":[]}',
           "x_client.json": b'{"actions":[]}', "x_client.JSON.json": b'{"actions":[]}', "noid.json": b'{"actions":[]}', "y.txt": b'{"actions":[]}',
           "BIG_1.json": b'{"actions":[]}' + b" " * (10 * 1024 * 1024), "z.json.": b""}
    for name, data in raw.items():
        (folder / name).write_bytes(data)
    (folder / "folder_1.json").mkdir()

    cases = []
    for reports in (folder, tree / "missing", *(FIXTURES / name / "Reports" for name in ("v1.5.0", "v1.23.0", "current", "damaged"))):
        for since in (None, "2026-09-24", "2026-12-07"):
            for redact in (False, True):
                for language in ("sk", "en"):
                    rows = visits.collect_visits(reports, datetime.strptime(since, "%Y-%m-%d").date() if since else None, redact)
                    csv = visits.write_csv(rows, tree / "v.csv", language).read_bytes().decode("utf-8")
                    page = visits.write_html(rows, tree / "v.html", language).read_bytes().decode("utf-8")
                    cases.append({"reports": str(reports), "since": since, "redact": redact, "language": language, "csv": csv, "html": page})
    return cases


def since_cases():
    texts = ["2026-09-24", "2026-9-4", "2026-1-32", "2026-13-01", "2026-00-10", "2026-01-00", "2026-02-30", "2024-02-29", "0000-01-01", "x", "", "26-01-01",
             "2026-01-01 ", " 2026-01-01", "2026-1-011", "2026-01-3x", "2026/01/01", "2026-12-45", "2026-010-1", "it's"]
    for _ in range(500):
        text = list("2026-10-31")
        text[rng.randrange(10)] = rng.choice("0123456789- x")
        texts.append("".join(text))
    cases = []
    for text in texts:
        try:
            result = {"date": datetime.strptime(text, "%Y-%m-%d").date().isoformat()}
        except ValueError as exc:
            result = {"error": str(exc)}
        cases.append({"text": text, **result})
    return cases


def write(path, data=b"x", when=None, read_only=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if when:
        os.utime(path, (when, when))
    if read_only:
        os.chmod(path, stat.S_IREAD)


def build(top, fixtures=("v1.5.0", "v1.23.0", "current", "damaged"), links=True):
    """A state folder, a stick and a folder outside both that must never lose a file."""
    state, stick, outside = top / "state", top / "stick", top / "outside"
    for name in fixtures:
        shutil.copytree(FIXTURES / name, state, dirs_exist_ok=True)
    # Names that look like a run, but are none.
    for name in ("notes.txt", "20261207T080001-0000000G", "20261207T080001-000000", "20261207-080001-00000001", "x20261207T08000-00000001",
                 "\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e\u017e", "\U0001f600" * 8):
        for folder in retention.STATE_FOLDERS:
            write(state / folder / name)
    for name in ("Data/keep.json", "Reports/visits.csv", "Reports/visits.html", "outside.txt"):
        write(state / name, b"x" * 2000, 1_790_000_000)
    line = json.dumps({"hostname": "LOG-PC"}).encode()
    write(state / "Logs/20260101T100000-0000000a.jsonl", line + b"\r\n{}\n")
    write(state / "Logs/20260101T100001-0000000b.jsonl", b"[1]\n")
    write(state / "Logs/20260101T100002-0000000c.jsonl", b'{"hostname": "\xc5\xa1"')
    write(state / "Logs/20260101T100003-0000000d.jsonl", b" " * 70_000 + line)
    write(state / "Logs/20260101T100000-0000000a_msi/deep/er/install.log", b"y" * 1500, read_only=True)
    write(state / "Reports/A_B_20260101T100004-0000000e.json", b"{")
    write(state / "Reports/20260101T100005-0000000f.json", b'{"actions":[],"hostname":"NAMED"}')
    write(state / "Reports/_20260101T100006-00000010.json", b"{")
    write(state / "Reports/handoff_\u017dLT\u00dd_20260101T100004-0000000e.zip", b"z" * 3_000_000)
    for name, when in (("crash.log", 1_760_000_000), ("native_crash.log", 1_790_000_000), ("qt.log", 1_700_000_000.5)):
        write(state / "Logs" / name, name.encode(), when)
    write(state / "Logs/native_crash.prev.log", b"")
    for name in ("LOG-PC_20260101_100000", "log-pc_20260329_023000", "ST\u1e9e_20261025_023000", "A_B_20260704_120000", "_20260101_100000",
                 "20260101_100000", "X_20261301_100000", "X_20260101_250000", "X_20260101_100000x"):
        write(stick / retention.STICK_BACKUPS / name / "Files" / "r.txt", b"r" * 700, read_only=True)
    os.chmod(stick / retention.STICK_BACKUPS / "LOG-PC_20260101_100000" / "Files", stat.S_IREAD)
    prep = stick / retention.STICK_REINSTALL_PREP
    for name in ("LOG-PC/20260101_100000_WiFi/Home.xml", "LOG-PC/20260101_100001_OEM.txt", "A_B/20260704_120000_x", "A_B/notes.txt", "loose.txt",
                 "LOG-PC2/20260704_120000"):
        write(prep / name)
    write(outside / "sub/precious.txt", b"p" * 100)
    write(outside / "20260101_100000_WiFi/precious.txt")
    if links:
        for name in (state / "Backups/20260101T100000-0000000a", state / "Logs/20260101T100000-0000000a_msi/link",
                     stick / retention.STICK_BACKUPS / "LOG-PC_20260101_100009", prep / "LOG-PC/20260101_100009_link", prep / "LINKED-PC"):
            _winapi.CreateJunction(str(outside), str(name))
        try:
            os.symlink(outside / "sub/precious.txt", state / "Reports/A_B_20260101T100007-00000011.json")
            os.symlink(outside / "sub/precious.txt", state / "Logs/20260101T100000-0000000a_msi/file-link")
            os.symlink(outside, state / "Logs/20260101T100000-0000000a_msi/folder-link", target_is_directory=True)
        except OSError:
            pass  # without the right to make symlinks: junctions only, in both copies


def tree_files(top):
    """Every path under `top`, no link entered."""
    found = []
    for entry in os.scandir(top):
        found.append(entry.path)
        if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
            found += tree_files(entry.path)
    return found


def purge_cases(tree):
    options = [{"days": days, "pc": pc} for days in (None, 0, 14, 60, 400) for pc in (None, "dielna-pc01", " log-pc ", "A_B", "stss", " ", "", "nobody")]
    # A data folder that is itself a junction; no stick; a file another program holds open.
    options += [{"junction": name} for name in retention.STATE_FOLDERS] + [{"no_stick": True}]
    options += [{"held": "state/Logs/20260101T100000-0000000a.jsonl"}, {"held": "state/Backups/20261207T090001-00000002/undo.ps1"}]
    cases = []
    for number, option in enumerate(options):
        copies = [tree / f"{number:02}" / engine for engine in ("python", "rust")]
        for top in copies:
            build(top)
            if "junction" in option:
                folder = top / "state" / option["junction"]
                folder.rename(top / "real")
                _winapi.CreateJunction(str(top / "real"), str(folder))
        top = copies[0]

        def shown(text):
            return str(text).replace(str(top).replace("\\", "\\\\"), "<top>").replace(str(top), "<top>")

        found = retention.find_artefacts(top / "state", None if option.get("no_stick") else top / "stick",
                                         older_than_days=option.get("days"), pc=option.get("pc"), now=NOW)
        # A link's own time is not used; a file's is a float in Python, so compare to the millisecond.
        listed = [[shown(a.path), a.hostname, a.size, round(a.when.timestamp() * 1000), shown(retention.describe(a))] for a in found]
        held = open(top / option["held"], "rb") if "held" in option else None
        deleted, failed = retention.purge(found)
        if held:
            held.close()
        cases.append({"top": str(copies[1]), "option": option, "now": int(NOW.timestamp()), "listed": listed, "deleted": [shown(p) for p in deleted],
                      "failed": [[shown(p), shown(error)] for p, error in failed], "left": sorted(map(shown, tree_files(top)))})
    return cases


def swap_cases(tree):
    """Trees the Rust test swaps a folder in, after the listing."""
    cases = []
    for name in ("folder", "above"):
        top = tree / f"swap-{name}"
        build(top, links=False)
        build(top / "other", links=False)
        _winapi.CreateJunction(str(top / "other/state/Reports"), str(top / "reports-link"))
        _winapi.CreateJunction(str(top / "state"), str(top / "link"))
        _winapi.CreateJunction(str(top / "other/state"), str(top / "other-link"))
        cases.append(str(top))
    return cases


def main(argv):
    if len(argv) != 3 or sys.platform != "win32":
        print(__doc__)
        return 2
    tree = Path(argv[2]).resolve()
    if tree.exists() and any(tree.iterdir()):
        print(f"{tree} is not empty")
        return 2
    data = {"visits": visit_cases(tree / "visits"), "since": since_cases(), "purge": purge_cases(tree / "purge"), "swap": swap_cases(tree / "purge")}
    assert any(c["listed"] for c in data["purge"]) and any(c["failed"] for c in data["purge"])
    Path(argv[1]).write_text(json.dumps(data), encoding="utf-8")
    print({key: len(value) for key, value in data.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

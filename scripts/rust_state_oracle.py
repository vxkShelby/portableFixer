"""Differential oracle for the settings, the state-folder search, the
Apps & Features version, the restore point and the registry backup of the
Rust port (phase 1, rust/pfx-app). Not shipped; runs the real Python code and writes every result to JSON:

    python scripts/rust_state_oracle.py OUT.json TREES_DIR     # Windows

TREES_DIR receives the folders of the "state_dirs" cases, which the Rust test
searches again. The registry and the restore point are fakes; nothing outside TREES_DIR is
written.
"""
import base64
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import _winapi
import winreg
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import elevation, hive_backup, install_registry, paths, restore_point, settings  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "state_1x"
PNG = b"\x89PNG\r\n\x1a\n"
HIVES = {winreg.HKEY_CURRENT_USER: "HKCU", winreg.HKEY_LOCAL_MACHINE: "HKLM", winreg.HKEY_USERS: "HKU"}


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def settings_files():
    """(name, bytes) of every settings.json to read. Left out, because Rust
    differs (pfx-app/src/json.rs): an integer beyond i128, 129 to about 3000
    nested levels, the characters U+10D800..U+10DFFF."""
    for path in sorted([*FIXTURES.glob("settings/*.json"), *FIXTURES.glob("*/Data/settings.json")]):
        yield path.relative_to(FIXTURES).as_posix(), path.read_bytes()

    values = [None, True, False, 0, 1, "true", "", [], {}, 1.5, ["a", 1, None], {"a": "b", "c": 1}, {"a": ["b", 2]}]
    for field in settings.Settings.__dataclass_fields__:
        for value in values:
            yield f"{field}={value!r}", json.dumps({"dry_run": False, "language": "en", field: value}).encode()

    texts = [" a ", "\x1c\x1fa\x85\xa0", "\u200ba", "\u3000", "x" * 400, "\U0001f600" * 400, "x" * 59 + " y",
             "\ud800" * 400, " \udfff ", "\ud800\ue000", "a\"\\/\b\f\n\r\t\x00\x7f\u2028"]
    for text in texts:
        fields = dict.fromkeys(("technician_name", "last_host", "branding_company", "branding_company_id",
                                "branding_contact"), text)
        yield f"text {text[:20]!r}", json.dumps(fields).encode()
        maps = {"custom_presets": {text: [text], text[:40]: [text], text[:41]: ["b"]},
                "winget_updated_unknown": {text: text}, "winget_ignored_ids": [text]}
        yield f"key {text[:20]!r}", json.dumps(maps).encode()

    big = b64(PNG + bytes(256 * 1024 - len(PNG)))
    for logo in [b64(PNG), b64(b"\xff\xd8\xff"), b64(b"GIF89a"), big, b64(PNG + bytes(256 * 1024 - 7)), big + "AAAA",
                 "iVBORw0KGgp=", "iVBORw0KGgo", "iVBORw0KGgo==", "iVBORw0KGgo=\n", "iVBORw0KGgo=AAAA", "/9j/=", "/9j_",
                 "/9j/A===", "/9j/AA==", "/9j/AB==", "=9j/", "/9j/\u017e", " /9j/"]:
        yield f"logo {logo[:16]!r} {len(logo)}", json.dumps({"branding_logo": logo}).encode()

    for number in ["-0", "-1", "00", "01", "+1", "1.", ".5", "1e2", "1E+2", "1e", "1e+", "1.0", "-", "--1", "1e999",
                   "NaN", "-NaN", "Infinity", "-Infinity", "+Infinity", "nan", "NaN1", "0x10", "1_000", "\u0661",
                   str(2**63), str(2**64), str(2**127 - 1), str(-2**127), "1" * 4301]:
        yield f"number {number[:20]!r}", f'{{"language": "en", "winget_auto_check_minutes": {number}}}'.encode()
    for value in [r'"\ud83d\ude00"', r'"\uD83D\uDE00"', r'"\ude00\ud83d"', r'"\ud83d\u0041"', r'"\ud83d\ud83d\ude00"',
                  r'"\ud83dx"', r'"\ud83d\n"', r'"\ud83d\u12g4"', r'"\u12"', r'"\u 123"', r'"\x41"', r'"\"', '"\t"',
                  '"\x7f"', "tru", "True", "'a'", "[1,]", "[,1]", "[1 2]", "[", '{"a" 1}', '{"a":}', "{1:2}", '{"a":1,}',
                  "[" * 100 + "]" * 100, "[" * 100_000, "[" * 100_000 + "]" * 100_000, ""]:
        yield f"value {value[:20]!r}", f'{{"language": "en", "last_host": {value}}}'.encode()
    for text in [" ", "{", "{}{}", "\x0b{}", '{"language":"en"}\r\n\t ', '{"language":"en"}\0', '{"language":"en"}\u00a0',
                 '\ufeff{"language":"en"}', '{"language":"sk","language":"en"}', '{"language":"en","language":1}',
                 '"en"', "1", "true", "NaN"]:
        yield f"file {text!r}", text.encode()
    yield "raw surrogate", b'{"language": "en", "last_host": "\xed\xa0\x80"}'

    full = (FIXTURES / "settings" / "valid_full.json").read_bytes()
    rng = random.Random(1)
    for n in range(1000):
        data = bytearray(full)
        for _ in range(rng.randint(1, 3)):
            at = rng.randrange(len(data))
            data[at:at + rng.randint(0, 2)] = rng.choice([b"", b'"', b"\\", b",", b"}", b"]", b"{", b"0", b"-", b" ", b"\xc5",
                                                          bytes([rng.randrange(256)])])
        yield f"mutation {n}", bytes(data)


def settings_cases(base: Path) -> list[dict]:
    """What Python saves after loading each file: every field is in it."""
    path = settings.settings_path(base)
    path.parent.mkdir(parents=True)
    cases = []
    for name, data in settings_files():
        path.write_bytes(data)
        settings.save_settings(base, settings.load_settings(base))
        cases.append({"name": name, "file": b64(data), "saved": b64(path.read_bytes())})
    return cases


def host_cases() -> list[dict]:
    cases = []
    for dry_run in (True, False):
        for last, host in [("PC-A", "pc-a"), ("PC-A", "PC-B"), ("", ""), ("", "PC"), ("PC", ""), ("stra\u00dfe", "STRASSE")]:
            loaded = settings.Settings(dry_run=dry_run, last_host=last)
            switched = loaded.start_on_host(host)
            cases.append({"dry_run": dry_run, "last": last, "host": host, "switched": switched,
                          "after": [loaded.dry_run, loaded.last_host]})
    return cases


def state_dir_cases(trees: Path) -> list[dict]:
    """A folder below a file cannot be made: that is the "not writable" here.
    TEMP or TMP is usable in every case, so that Python never goes on to
    C:\\temp and the working folder, which differ between the two programs."""
    shutil.rmtree(trees, ignore_errors=True)
    for name in ("local", "temp", "tmp", "home/AppData/Local/Temp"):
        (trees / name).mkdir(parents=True)
    # Folders in which "PortableFix" is a file.
    for name in ("no_local", "no_temp", "no_home"):
        (trees / name).mkdir()
        (trees / name / "PortableFix").write_text("x", encoding="utf-8")
    (trees / "file").write_text("x", encoding="utf-8")
    # The state of 1.25 and older; "taken": the new folder has its own; "linked": a junction among the four.
    for name in ("old/PortableFix/Data", "old/PortableFix/Backups", "taken/PortableFix/Logs", "linked/PortableFix/Data"):
        (trees / name).mkdir(parents=True)
    _winapi.CreateJunction(str(trees / "old"), str(trees / "linked/PortableFix/Logs"))

    def at(name):
        return str(trees / name)

    bad = at("file/app")
    home = trees / "home"
    envs = [
        (at("app"), {}),
        (at("new/app"), {"LOCALAPPDATA": at("local")}),
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("temp")}),
        (at("file"), {"LOCALAPPDATA": at("local"), "TEMP": at("temp")}),
        (bad, {"LOCALAPPDATA": at("local").replace("\\", "/") + "/", "TEMP": at("temp")}),
        (bad, {"LOCALAPPDATA": at("local/new/deep"), "TEMP": at("temp")}),
        (bad, {"LOCALAPPDATA": at("file"), "TEMP": at("temp"), "TMP": at("tmp")}),
        (bad, {"TEMP": at("temp"), "TMPDIR": at("tmp")}),
        (bad, {"TEMP": at("missing"), "TMP": at("tmp")}),
        (bad, {"TEMP": at("file"), "TMP": at("temp/../tmp/")}),
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("old"), "USERPROFILE": str(trees)}),
        (bad, {"LOCALAPPDATA": at("taken"), "TEMP": at("old"), "USERPROFILE": str(trees)}),
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("linked"), "USERPROFILE": str(trees)}),
        # A temp folder outside the profile, also one only named like it, and no profile at all.
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("old"), "USERPROFILE": at("home")}),
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("old"), "USERPROFILE": at("ol")}),
        (bad, {"LOCALAPPDATA": at("local"), "TEMP": at("old")}),
        (bad, {"USERPROFILE": at("home")}),
        (bad, {"TEMP": at("no_temp"), "USERPROFILE": at("home")}),
        (bad, {"TEMP": at("no_temp"), "HOMEDRIVE": home.drive, "HOMEPATH": str(home)[2:]}),
        (bad, {"TEMP": at("no_temp")}),
        (bad, {"LOCALAPPDATA": at("no_local"), "TEMP": at("no_temp"), "USERPROFILE": at("no_home")}),
    ]
    cases = []
    for base, env in envs:
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tempfile, "tempdir", None), \
                mock.patch.object(elevation, "is_admin", lambda: True):  # nothing is moved, as in Rust
            try:
                found, fallback = paths.resolve_writable_base_dir(Path(base))
                result = {"dir": str(found), "fallback": fallback}
                result["entries"] = len(os.listdir(found))
                if not result["entries"]:
                    shutil.rmtree(found)  # Rust has to make it again.
            except RuntimeError as e:
                result = {"error": str(e)}
        cases.append({"base": base, "env": env, **result})
    return cases


def registry_cases() -> list[dict]:
    install = r"C:\Tools\Portable\u017dFix".replace(r"\u017d", "\u017d")
    sid = "S-1-5-21-1-2-3-1001"
    locations = [install, install + "\\", install.upper(), install.replace("\\", "/"), r"C:\Tools\.\x\..\Portable" + "\u017eFix",
                 r"C:\..\Tools\Portable" + "\u017dFix", r"D:\Tools\Portable" + "\u017dFix", install + "2", r"C:\Tools", "", ".", 7]
    entries = [{"HKCU": [location, "1.0"]} for location in locations]
    entries += [{"HKCU": [install, version]} for version in ("2.0", "", 7)]
    entries += [{}, {"HKLM": [install, "1.0"]}, {"HKCU": [install, "1.0"], "HKLM": [install, "1.0"], "HKU": [install, "1.0"]}]
    cases = []
    for present in entries:
        for target in (None, "", sid):
            for refused in ([], ["HKLM"]):
                writes = []

                def read(root, key, present=present):
                    if HIVES[root] not in present:
                        raise FileNotFoundError(key)
                    return tuple(present[HIVES[root]])

                def write(root, key, version, refused=refused, writes=writes):
                    if HIVES[root] in refused:
                        raise PermissionError(key)
                    writes.append([HIVES[root], key])

                changed = install_registry.sync_display_version(Path(install), "2.0", target, read=read, write=write)
                cases.append({"install": install, "entries": present, "sid": target, "refused": refused,
                              "changed": changed, "writes": writes})
    return cases


DESCRIPTIONS = ["PortableFix run_1", "", "O'Brien's PC", 'a "quoted" $1 `t', "D\u2019Arcy", "two\r\nlines\t", "\u017dlt\u00fd k\u00f4\u0148 \U0001f600",
                "{} %s \\", "\x7f"]


def restore_command_cases() -> list[dict]:
    return [{"description": text, "command": restore_point.build_restore_point_command(text)} for text in DESCRIPTIONS]


def recorded_lookup(description: str) -> str:
    """What the last part of the command prints in Windows PowerShell. It only
    reads, and the list of restore points it reads is made up here."""
    command = restore_point.build_restore_point_command(description)
    points = "".join(
        f"[pscustomobject]@{{ SequenceNumber = [uint32]{number}; CreationTime = '20260924101530.123456-000'; Description = {text} }}; "
        for number, text in [(41, "$desc"), (4294967295, "$desc"), (7, "$desc"), (4294967295, "'another'")])
    script = (f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; $desc = {restore_point.ps_str(description)}; "
              f"function Get-ComputerRestorePoint {{ {points}}}; " + command[command.index("try { $rp = "):])
    output = paths.run_powershell(script, 120).stdout
    point = restore_point.parse_restore_point_output(output)
    assert point["sequence_number"] == 4294967295 and point["description"] == description, output
    return output


def restore_output_cases() -> list[dict]:
    """Left out, because Rust differs: a sequence number beyond 64 bits, a lone surrogate."""
    mark = restore_point.RESULT_MARKER
    good = mark + '{"sequence":123,"created":"c","description":"PortableFix r1"}'
    outputs = [recorded_lookup(text) for text in DESCRIPTIONS if text]
    outputs += ["", "WARNING: something\n", mark, f"noise\r\n{good}\r\n", f" \x1f{good}\u3000\n", f"x{good}", f"noise\x0b{good}",
                f"noise\u2028{good}", f"{good}\n{mark}[]", f"{mark}[]\n{good}", f"\ufeff{good}", good + "x"]
    for value in ["{not json", "[1, 2]", "7", "null", "{}", '{"created":"x"}', '{"sequence":NaN}', '{"sequence":-1}',
                  '{"sequence":1,"sequence":2}', '{"sequence":1,"created":"\t"}',
                  f'{{"sequence":{2**63 - 1}}}', f'{{"sequence":{-2**63}}}']:
        outputs.append(mark + value)
    for value in ['"12"', "true", "false", "null", "1.0", "1e3", "[]", "{}", "0"]:
        outputs.append(f'{mark}{{"sequence":{value}}}')
    for value in ["null", "false", "true", "0", "5", "0.0", "1.5", "NaN", '""', "[]", "{}", '[1, "a\'b", null]', '{"a": true}']:
        outputs.append(f'{mark}{{"sequence":1,"created":{value},"description":{value}}}')
    return [{"stdout": text, "point": restore_point.parse_restore_point_output(text)} for text in outputs]


class FakeThrottle:
    """winreg with one value. state: None = access denied, () = absent, (data, type)."""

    HKEY_LOCAL_MACHINE, KEY_READ, KEY_SET_VALUE, KEY_WOW64_64KEY = "HKLM", 1, 2, 0x100

    def __init__(self, state):
        self.state, self.writes = state, []

    def OpenKey(self, *args):
        return mock.MagicMock()

    def QueryValueEx(self, key, name):
        if self.state is None:
            raise PermissionError(name)
        if not self.state:
            raise FileNotFoundError(name)
        return self.state

    def SetValueEx(self, key, name, reserved, reg_type, data):
        self.writes.append((data, reg_type))

    def DeleteValue(self, key, name):
        self.writes.append(())
        if not self.state:
            raise FileNotFoundError(name)


def restore_run_cases() -> list[dict]:
    marker = (restore_point.RESULT_MARKER + '{"sequence":42,"created":"c","description":"d"}\n').encode()
    default, lifted = (b"\xa0\x05\0\0", 4), (b"\0\0\0\0", 4)
    registry = [(default, default), (default, lifted), (default, ()), (default, None), ((), ()), ((), lifted), ((), None),
                (None, lifted), (None, None), (lifted, lifted), ((b"6\0", 1), (b"6\0", 3))]
    # (exit code or how it ended, stdout, stderr, cancelled)
    ends = [(0, marker, b"", False), (0, b"noise\n", b"ignored", False), (0, b"\xff\xfe" + marker, b"", False), (0, marker, b"", True),
            (1, marker, b"Access is denied.\r\n", False), (1, b"", b" \x1f\xc5\xbd \xff\xc5 \xe2\x82x\n", False), (1, b"", b"", False),
            (4294967295, b"", b"x", False), (1, b"", b"x", True), ("timeout", b"", b"", False), ("timeout", b"", b"", True),
            ("boom \u017e", b"", b"", False)]
    encode = lambda state: None if state is None else [[state[1], b64(state[0])]] if state else []  # noqa: E731
    cases = []
    for before, after in registry:
        for end, stdout, stderr, cancelled in ends:
            fake, started = FakeThrottle(before), []

            def popen(argv, end=end, fake=fake, after=after, started=started, output=(stdout, stderr), **kwargs):
                started.append(argv[1:])

                def communicate(timeout):
                    fake.state = after
                    started.append(timeout)
                    if end == "timeout":
                        raise subprocess.TimeoutExpired(argv, timeout)
                    if isinstance(end, str):
                        raise OSError(end)
                    return output

                return SimpleNamespace(communicate=communicate, returncode=end)

            canceller = SimpleNamespace(cancelled=cancelled, attach=lambda process: None, detach=lambda: None)
            with (mock.patch.object(restore_point, "_winreg", fake), mock.patch.object(subprocess, "Popen", popen),
                  mock.patch.object(restore_point, "kill_process_tree", lambda process: None)):
                result = restore_point.create_restore_point("d", canceller)
            info = dict(result.info)
            cases.append({
                "before": encode(before), "after": encode(after), "end": end, "stdout": b64(stdout), "stderr": b64(stderr),
                "cancel": cancelled, "args": started[0], "timeout": started[1], "success": result[0], "detail": result[1],
                "cancelled": info.pop("cancelled", False), "point": info, "writes": [encode(state) for state in fake.writes],
            })
    return cases


def hive_dir_cases(trees: Path) -> list[dict]:
    """Rust looks for a free name among the folders made here."""
    cases = []
    for seconds in (0, 951782399, 1790244000, 1798761599):
        now = datetime.fromtimestamp(seconds, timezone.utc)
        for existing in range(4):
            run_id = f"run{seconds}-{existing}"
            for _ in range(existing):
                hive_backup.backup_dir(trees, run_id, now).mkdir(parents=True)
            found = hive_backup.backup_dir(trees, run_id, now)
            cases.append({"base": str(trees), "run_id": run_id, "seconds": seconds, "dir": str(found),
                          "text": hive_backup.command_text(found)})
    return cases


def hive_size_cases() -> list[dict]:
    cases = []
    for sizes in ({"SOFTWARE": 300, "SYSTEM": 40}, {"SOFTWARE": 0, "SYSTEM": 0}, {"SYSTEM": 40}, {"SOFTWARE": 300}, {}):
        with tempfile.TemporaryDirectory() as root:
            config = Path(root, "System32", "config")
            config.mkdir(parents=True)
            for hive, size in sizes.items():
                (config / hive).write_bytes(bytes(size))
            with mock.patch.dict(os.environ, {"SystemRoot": root}):
                cases.append({"sizes": sizes, "total": hive_backup.estimate_bytes()})
    return cases


def hive_run_cases(trees: Path) -> list[dict]:
    """Each end: [exit code or how it ended, whether reg.exe left a file]."""
    ends = [[0, True], [0, False], [1, False], [1, True], [4294967295, False], ["timeout", True], ["timeout", False], ["boom", False]]
    dest = trees / "hives" / "new"
    cases = []
    for blocked, before in ((False, []), (False, ["keep.txt"]), (False, ["SOFTWARE.hiv", "SYSTEM.hiv"]), (True, [])):
        for first in ends:
            for second in ends if first == [0, True] else [[0, True]]:
                shutil.rmtree(dest.parent, ignore_errors=True)
                if blocked:
                    dest.parent.write_text("x", encoding="utf-8")
                elif before:
                    dest.mkdir(parents=True)
                for name in before:
                    (dest / name).write_text("x", encoding="utf-8")
                calls, left = [], [first, second]

                def run(argv, calls=calls, left=left, **kwargs):
                    calls.append([argv, kwargs["timeout"]])
                    end, leaves_file = left.pop(0)
                    if leaves_file:
                        Path(argv[3]).write_bytes(b"regf")
                    if end == "timeout":
                        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
                    if isinstance(end, str):
                        raise OSError(end)
                    return SimpleNamespace(returncode=end)

                result = hive_backup.save_hives(dest, run=run)
                cases.append({
                    "dest": str(dest), "blocked": blocked, "before": before, "ends": [first, second], "calls": calls,
                    "success": result.success, "detail": result.detail, "files": [str(file) for file in result.files],
                    "after": sorted(file.name for file in dest.iterdir()) if dest.is_dir() else None,
                })
                if blocked:
                    dest.parent.unlink()
    shutil.rmtree(dest.parent, ignore_errors=True)
    return cases


def main() -> None:
    out, trees = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        settings_results = settings_cases(Path(tmp))
    result = {
        "settings": settings_results,
        "presets": list(settings.PRESETS.items()),
        "hosts": host_cases(),
        "state_dirs": state_dir_cases(trees),
        "registry": registry_cases(),
        "restore_commands": restore_command_cases(),
        "restore_outputs": restore_output_cases(),
        "restore_runs": restore_run_cases(),
        "hive_dirs": hive_dir_cases(trees),
        "hive_sizes": hive_size_cases(),
        "hive_runs": hive_run_cases(trees),
    }
    out.write_text(json.dumps(result), encoding="utf-8")
    print({name: len(cases) for name, cases in result.items()})


if __name__ == "__main__":
    main()

"""Differential oracle for the settings, the state-folder search and the
Apps & Features version of the Rust port (phase 1, rust/pfx-app). Not
shipped; runs the real Python code and writes every result to JSON:

    python scripts/rust_state_oracle.py OUT.json TREES_DIR     # Windows

TREES_DIR receives the folders of the "state_dirs" cases, which the Rust test
searches again. The registry is a fake; nothing outside TREES_DIR is written.
"""
import base64
import json
import os
import random
import shutil
import sys
import tempfile
import winreg
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import install_registry, paths, settings  # noqa: E402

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
        (bad, {"USERPROFILE": at("home")}),
        (bad, {"TEMP": at("no_temp"), "USERPROFILE": at("home")}),
        (bad, {"TEMP": at("no_temp"), "HOMEDRIVE": home.drive, "HOMEPATH": str(home)[2:]}),
        (bad, {"TEMP": at("no_temp")}),
        (bad, {"LOCALAPPDATA": at("no_local"), "TEMP": at("no_temp"), "USERPROFILE": at("no_home")}),
    ]
    cases = []
    for base, env in envs:
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tempfile, "tempdir", None):
            try:
                found, fallback = paths.resolve_writable_base_dir(Path(base))
                result = {"dir": str(found), "fallback": fallback}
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
    }
    out.write_text(json.dumps(result), encoding="utf-8")
    print({name: len(cases) for name, cases in result.items()})


if __name__ == "__main__":
    main()

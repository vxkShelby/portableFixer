"""Differential oracle for the pre-flight check and the panel safety rules of
the Rust port (phase 1, rust/pfx-app/src/preflight.rs). Not shipped; runs the
real Python code on generated cases and writes every result to JSON:

    python scripts/rust_preflight_oracle.py OUT.json

Nothing on this PC is asked or changed: every probe is a fake.
"""
import ctypes
import dataclasses
import itertools
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import disk_health, module_engine, panel_safety, preflight  # noqa: E402

GB = 1024**3
RAISES = "raises"  # the probe raises; Rust gets None, its only way to fail
rng = random.Random(1)


def disk(disk="0", status="OK", reasons="-", system="no", name="Disk"):
    return f"VERDICT: disk={disk} system={system} status={status} reasons={reasons} name={name}"


STATUSES = ("OK", "UNKNOWN", "WARNING", "FAILING")
DISKS = [None, RAISES, "", "no verdict", "VERDICT: disk=0 system=yes status=GOOD reasons=- name=x"]
DISKS += [disk(status=s, system=y) for s in STATUSES for y in ("yes", "no")]
DISKS += ["\n".join([disk("0", a, "R1", "yes", "Sys"), disk("1", b, "R2,R3", "no", "USB  stick"), disk("?", c, name="-")])
          for a, b, c in itertools.product(STATUSES, repeat=3)]
DISKS += ["\n".join([disk("0", a), disk("1", b, "WEAR,TEMP", name="{min}")]) for a, b in itertools.product(STATUSES, repeat=2)]

# Every probe's answers; the first one of each is what a healthy PC gives.
VALUES = {
    "disk_health": [disk(system="yes"), *DISKS],
    "internet": [True, False, None, RAISES],
    "bitlocker_on": [False, True, None, RAISES],
    "busy_tasks": [[], ["winget"], ["a, b", "{min} \u017e"], None, RAISES],
    "is_admin": [True, False, None, RAISES],
    "pending_reboot": [[], None, RAISES] + [list(c) for n in (1, 2, 3)
                                            for c in itertools.combinations(("cbs", "wu", "file_rename"), n)],
    "system_free_bytes": [50 * GB, None, RAISES, 0, 1, 5 * GB - 1, 5 * GB, 5 * GB + 1, 10 * GB - 1, 10 * GB]
                         + [n * GB // 100 for n in range(5, 1000, 35)] + [rng.randrange(10 * GB) for _ in range(20)],
    "power": [[False, None], None, RAISES, *([b, p] for b in (True, False, None) for p in (None, 0, 29, 30, 31, 100))],
}


def answer(probe, value):
    if value is RAISES:
        raise OSError("probe failed")
    if probe == "disk_health" and value is not None:
        return disk_health.parse_verdicts(value)
    if probe == "power" and value is not None:
        return preflight.PowerStatus(*value)
    return value


def could_not_tell(probe, value):
    if value is None or value is RAISES:
        return True
    if probe == "disk_health":
        return disk_health.worst(disk_health.gate_disks(disk_health.parse_verdicts(value))) == disk_health.UNKNOWN
    return probe == "power" and value[0] is None


def decisions() -> dict:
    """Batch profile x probe values -> issues. Values and issues are kept
    once, a case holds their numbers."""
    probes = list(VALUES)
    issues, cases, seen = [], [], set()

    def add(profile, picks):
        if (profile, picks) in seen:
            return
        seen.add((profile, picks))
        asked = []

        def probe(name, value):
            def run():
                asked.append(name)
                return answer(name, value)
            return run

        values = {name: VALUES[name][i] for name, i in zip(probes, picks, strict=True)}
        result = preflight.run_preflight(
            preflight.BatchProfile(*profile), preflight.Probes(**{name: probe(name, v) for name, v in values.items()}))
        found = []
        for issue in result.issues:
            entry = {"code": issue.code, "severity": issue.severity, "overridable": issue.overridable,
                     "params": issue.params, "text": {lang: issue.text(lang) for lang in ("sk", "en", "xx")}}
            if entry not in issues:
                issues.append(entry)
            found.append(issues.index(entry))
        cases.append({"profile": profile, "values": picks, "asked": asked, "issues": found,
                      "unknown": [name for name in asked if could_not_tell(name, values[name])],
                      "summary": result.summary(), "hard_blocked": result.hard_blocked})

    profiles = [(*flags, net, bit) for flags in itertools.product((False, True), repeat=5) for net in (0, 2) for bit in (0, 3)]
    healthy = tuple(0 for _ in probes)
    silent = tuple(VALUES[name].index(None) for name in probes)
    for profile in profiles:
        for base in (healthy, silent):
            for at, name in enumerate(probes):
                for i in range(len(VALUES[name])):
                    add(profile, base[:at] + (i,) + base[at + 1:])
        for _ in range(100):
            add(profile, tuple(rng.randrange(len(VALUES[name])) for name in probes))
    shown = {name: [None if v is RAISES else v for v in values] for name, values in VALUES.items()}
    return {"values": shown, "issues": issues, "cases": cases}


def profile_cases() -> dict:
    """Each catalog action alone, random batches, and two made-up modules
    with every combination the rules look at."""
    made_up = []
    for category in ("REPAIR", "CLEANUP"):
        actions = []
        for risk, changes, inactivity, cap in itertools.product(
            ("SAFE", "MODERATE", "DESTRUCTIVE", "REQUIRES_REBOOT"), (None, True, False), (None, 599, 600), (None, 3599, 3600)
        ):
            if risk == "DESTRUCTIVE" and changes is False:
                continue  # the loader rejects it
            n = len(actions)
            action = {"id": f"{category.lower()}_{n}", "label_sk": "a", "label_en": "a", "risk": risk, "command": "x",
                      "changes_system": changes, "inactivity_timeout_sec": inactivity, "hard_cap_sec": cap,
                      "stresses_disk": n % 2 == 0, "needs_internet": n % 3 == 0, "bitlocker_sensitive": n % 5 == 0}
            actions.append({key: value for key, value in action.items() if value is not None})
        made_up.append(json.dumps({"module_id": f"made_up_{category}", "category": category, "actions": actions}))
    modules, errors = module_engine.load_all_modules(ROOT / "Modules")
    assert not errors, errors
    modules += [module_engine.load_module(Path("made_up.yaml"), text) for text in made_up]
    pairs = [(module, action) for module in modules for action in module.actions]
    batches = [[], *([pair] for pair in pairs), *(rng.sample(pairs, rng.randint(2, 6)) for _ in range(500))]
    return {"made_up": made_up, "cases": [
        {"batch": [action.id for _, action in batch], "profile": dataclasses.astuple(preflight.profile_for(batch)),
         "changes": [preflight.needs_restore_point(*pair) for pair in batch]}
        for batch in batches
    ]}


def power_cases() -> list:
    cases = []
    for line, flag, percent in itertools.product((0, 1, 2, 255), (0, 1, 8, 127, 128, 129, 255), (0, 29, 100, 254, 255)):
        def fill(ref, line=line, flag=flag, percent=percent):
            ref._obj.ACLineStatus, ref._obj.BatteryFlag, ref._obj.BatteryLifePercent = line, flag, percent
            return 1

        windll = SimpleNamespace(kernel32=SimpleNamespace(GetSystemPowerStatus=fill))
        with mock.patch.object(ctypes, "windll", windll):
            status = preflight._windows_power()
        cases.append({"raw": [line, flag, percent], "on_battery": status.on_battery, "percent": status.percent})
    return cases


ENV = {
    "SystemRoot": "C:\\Windows", "WINDIR": "C:\\WINDOWS\\", "ProgramFiles": "C:\\Program Files",
    "ProgramFiles(x86)": "C:\\Program Files (x86)", "ProgramW6432": "C:\\Program Files", "ProgramData": "C:\\ProgramData",
    "LOCALAPPDATA": "C:\\Users\\\u017d\\AppData\\Local", "APPDATA": "C:\\Users\\\u017d\\AppData\\Roaming",
    "USERPROFILE": "C:\\Users\\\u017d", "CommonProgramFiles": "C:\\Program Files\\Common Files", "CommonProgramFiles(x86)": "",
}


def panel_cases() -> dict:
    """protected_reason, program_paths and running_matches. Left out, because
    Rust differs (README): "C:.\\a" and letters only one side folds."""
    names = ["", " PortableFix 1.12 ", "portablefix", "My PortableFix", "Microsoft Store", " App Installer ", "App Installer 2",
             "Windows Package Manager", "Windows Security", "WINDOWS DEFENDER", "NVIDIA Grafiktreiber", "AMD Software",
             "Radeon Settings", "AMD Chipset Software", "Intel(R) Graphics Driver", "Graphics Command Center",
             "graphics\ndriver", "driver graphics", "graphics graphics\ndriver", "Realtek Audio", "Realtek Card Reader",
             "Intel Chipset Device Software", "Microsoft Edge WebView2 Runtime", "Microsoft Edge", "\u017dTRA\u03a3"]
    publishers = ["", "Advanced Micro Devices, Inc.", " AMD", "Intel Corporation", "Not Intel", "Realtek Semiconductor Corp.",
                  "NVIDIA", "Microsoft Corporation"]
    uninstall = "SOFTWARE\\...\\Uninstall\\"
    keys = ["", uninstall + "{G}_Display.Driver", uninstall + "{G}_HDAudio.Driver", uninstall + "Microsoft EdgeWebView",
            uninstall + "{G}_Display.Driver\\", "a/_display.driver", "C:_Display.Driver", "\\\\s\\x_Display.Driver", uninstall + "Foo"]
    cases = [{"name": n, "publisher": p, "registry_path": k} for n in names for p in publishers for k in keys]

    roots = ["C:\\", "c:/", "D:\\", "\\\\srv\\share\\", "//srv/share/", "\\\\?\\C:\\", "\\\\?\\UNC\\srv\\share\\", "\\", "", "\\\\srv",
             "\\\\\\", "\u00e9:\\", "ab:\\"]
    parts = ["Program Files", "Program Files (x86)", "PROGRA~1", "Windows", "System32", "WindowsApps", "Foo", "foo", "FooBar",
             "Users", "\u017d", "\u017e", "AppData", "Local", "..", ".", "", " ", "ProgramData", "Common Files", "\u0130\u017f\u03a3"]

    def path():
        text = rng.choice(roots) + rng.choice("\\\\\\/").join(rng.choice(parts) for _ in range(rng.randint(0, 4)))
        return rng.choice([text] * 4 + [text + "\\", f'"{text}"', f' "{text}\\" '])

    def exe():
        return path().strip(' "') + rng.choice(["\\", "/"]) + rng.choice(["foo.exe", "FOO.EXE", "bar.exe", "x.ico", "..", "a,b.exe"])

    places = [*ENV.values(), "C:\\", "C:", "C:\\Windows\\System32", "C:\\WindowsApps", "D:\\Tools\\Repair\\", '""', '"', " \\ "]
    for _ in range(6000):
        location = rng.choice([path(), path(), rng.choice(places)])
        icon = rng.choice(["", exe(), exe() + ",0", f'"{exe()}",0', exe() + ",-1", location + "\\foo.exe,0"])
        images = [exe(), exe(), location + "\\bin\\foo.exe", location + "x\\foo.exe", icon.rsplit(",", 1)[0], location, "", "."]
        cases.append({"name": "Foo", "install_location": location, "display_icon": icon, "images": images,
                      "app_dir": rng.choice([None, path(), location, location + "\\App", location + "2"])})
    results = []
    for case in cases:
        fields = ("name", "publisher", "registry_path", "install_location", "display_icon")
        program = SimpleNamespace(**{name: case.get(name) for name in fields})
        processes = [panel_safety.RunningProcess(pid, image) for pid, image in enumerate(case.get("images", []))]
        results.append({
            **case,
            "reason": panel_safety.protected_reason(program, case.get("app_dir"), ENV),
            "paths": panel_safety.program_paths(program, ENV),
            "running": [p.pid for p in panel_safety.running_matches(program, processes, ENV, own_pid=1)],
            "exe_names": [p.exe_name for p in processes],
        })
    return {"env": ENV, "cases": results}


def main() -> None:
    result = {"decisions": decisions(), "profiles": profile_cases(), "power": power_cases(), "panels": panel_cases()}
    Path(sys.argv[1]).write_text(json.dumps(result), encoding="utf-8")
    print({name: len(part if isinstance(part, list) else part["cases"]) for name, part in result.items()})


if __name__ == "__main__":
    main()

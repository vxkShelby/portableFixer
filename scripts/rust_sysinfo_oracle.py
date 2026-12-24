"""Differential oracle for the snapshot and the static system information of
the Rust port (phase 1, rust/pfx-app/src/snapshot.rs and sysinfo.rs). Not
shipped; runs the real Python code and writes every result to JSON:

    python scripts/rust_sysinfo_oracle.py OUT.json TREE_DIR     # Windows

TREE_DIR receives made-up Startup and task folders that the Rust test lists
again. Everything asked of this PC is only read.
"""
import base64
import dataclasses
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from portablefix import snapshot, sysinfo  # noqa: E402

rng = random.Random(1)


def compare_cases():
    numbers = [0, 1, 7, 1023, 1024, 1025, 5000, -3, 0.0, 0.04, 0.05, 0.125, 0.25, 1.005, 2.675, 12.5, 1023.96, 1024.5,
               99999.99, 123456789.12, -0.4]
    odd = [None, True, False, "5", [], {}]
    cases = [{"before": b, "after": a} for b in (None, [], "x", {}, {"free_gb": 1}) for a in (None, {}, {"free_gb": 2.5})]
    entries = ["a", "b", "Task: \\x", "\u017e", 1, None]

    def snap():
        out = {}
        for metric in snapshot.METRICS:
            roll = rng.random()
            if roll < 0.75:
                out[metric.key] = rng.choice(numbers) if roll < 0.4 else round(rng.uniform(0, 3000), rng.randrange(4))
            elif roll < 0.9:
                out[metric.key] = rng.choice(odd)
            if metric.complete_key and rng.random() < 0.8:
                out[metric.complete_key] = rng.choice([True, False, None])
        if rng.random() < 0.8:
            out["autostart"] = rng.choice([None, "a", rng.sample(entries, rng.randrange(len(entries) + 1))])
        return out

    cases += [{"before": snap(), "after": snap()} for _ in range(3000)]
    for case in cases:
        case["rows"] = snapshot.compare_snapshots(case["before"], case["after"])
        case["new_autostart"] = snapshot.new_autostart_entries(case["before"], case["after"])
    return cases


def startup_cases():
    """The Run and StartupApproved keys: null = refused, "missing", or [name, data] pairs."""
    keys = [(hive, key) for hive, run, approved in snapshot._RUN_KEYS for key in (run, approved)]
    flags = [b"\x02" + bytes(11), b"\x03" + bytes(11), b"\x01", b"\x00", b"", 3, 2, "\x03"]
    cases = []
    for _ in range(400):
        store = {}
        for n, (hive, key) in enumerate(keys):
            names = rng.sample(["", "One", "one", "Two", "\u017dlt\u00fd"], rng.randrange(6))
            pairs = [[name, rng.choice(flags) if n % 2 else "x.exe"] for name in names]
            store[hive + "\\" + key] = rng.choice([None, "missing", pairs, pairs, pairs])

        def read(hive, key):
            values = store[hive + "\\" + key]
            if values is None:
                raise PermissionError(5, "refused")
            return None if values == "missing" else dict(values)

        count = snapshot.count_startup_entries(read)
        encoded = {
            key: [[name, {"b64": base64.b64encode(data).decode()} if isinstance(data, bytes) else data]
                  for name, data in values] if isinstance(values, list) else values
            for key, values in store.items()
        }
        cases.append({"keys": encoded, "count": count})
    return cases


def hardware_cases():
    speeds = ["", " \r\n", "3200\r\n", " 0 \n", "3200\n2666\n", "fast"]
    healths = ["", "\r\n", "Disk A: Healthy\nUSB: x: Warning\r\n", "A: 0\nB: 1\n\n C : 2 ", "A: 3", "1", "no colon", ": "]
    cases = []
    for speed in speeds:
        for health in healths:
            answer = SimpleNamespace(stdout=f"{speed}---PF_SEP---\n{health}")
            with mock.patch.object(sysinfo, "run_powershell", return_value=answer):
                cases.append({"speed": speed, "health": health, "result": sysinfo._get_ram_speed_and_disk_health()})
    return cases


def os_name_cases():
    cases = []
    for product in (None, "", "Windows 10 Pro", "Windows 11 Home", "Windows Server 2025 Datacenter"):
        for build in (None, "", "19045", "21999", "22000", "26200", "x"):
            for display in (None, "", "25H2"):
                values = {"ProductName": product, "CurrentBuildNumber": build, "DisplayVersion": display}
                with mock.patch.object(sysinfo, "_read_reg", lambda hive, path, name: values.get(name)), \
                        mock.patch.object(sysinfo, "_get_ram_speed_and_disk_health", return_value=(None, None)):
                    cases.append({**values, "os_name": sysinfo.get_static_info().os_name})
    return cases


def temp_dir_cases():
    cases = []
    for temp in (None, "", r"C:\Users\x\Temp", r"C:\Windows\TEMP", "c:/windows/temp/", r"C:\Windows\x\..\Temp"):
        for tmp in (None, r"C:\Windows\Temp", r"D:\t"):
            for root in ({}, {"SystemRoot": r"C:\Windows"}, {"windir": r"C:\WINDOWS"}, {"SystemRoot": "", "windir": r"C:\W"}):
                env = {**root, **{k: v for k, v in (("TEMP", temp), ("TMP", tmp)) if v is not None}}
                cases.append({"env": env, "dirs": snapshot._default_temp_dirs(env)})
    return cases


def walk_cases():
    cases = []
    for folder in ("Modules", "Vendor", "docs", "no such folder", "main.py"):
        for limit in (10**9, 0, 1, 10, 40):
            path = str(ROOT / folder)
            found = snapshot.walk_folder_size(path, time_budget=600, entry_budget=limit)
            cases.append({"path": path, "limit": limit, "result": found and dataclasses.astuple(found)})
    return cases


def inventory_case(tree: Path):
    """Made-up Startup and task folders; the Run keys and all services
    of this PC (its Windows folder is not the made-up one)."""
    startup = Path("Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    files = [Path("pd") / startup / "All.lnk", Path("pd") / startup / "Desktop.INI", Path("ad") / startup / "\u017dlt\u00fd.lnk"]
    tasks = Path("win", "System32", "Tasks")
    files += [tasks / "Vendor" / "Update \u010d", tasks / "Top", tasks / "Microsoft" / "Windows" / "Defrag",
              tasks / "MicrosoftEdgeUpdate", tasks / "Vendor" / "Microsoft"]
    for file in files:
        (tree / file).parent.mkdir(parents=True, exist_ok=True)
        (tree / file).write_text("x")
    env = {"ProgramData": str(tree / "pd"), "APPDATA": str(tree / "ad"), "SystemRoot": str(tree / "win")}
    names = snapshot.autostart_inventory(env=env)
    assert names and any(name.startswith("Service: ") for name in names), names
    return {"env": env, "names": names}


def main() -> None:
    out, tree = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
    # A loaded runner must not turn a probe into "unknown"; the Rust test has the same limits.
    snapshot.RECYCLE_BIN_TIMEOUT_SEC = snapshot.INVENTORY_TIME_BUDGET_SEC = sysinfo._PS_TIMEOUT_SEC = 60
    result = {
        "compare": compare_cases(),
        "startup": startup_cases(),
        "hardware": hardware_cases(),
        "os_names": os_name_cases(),
        "temp_dirs": temp_dir_cases(),
        "walks": walk_cases(),
        "inventory": [inventory_case(tree)],
        "live": [{"snapshot": snapshot.take_snapshot(checks={"b": "applied", "a": None}),
                  "static": dataclasses.asdict(sysinfo.get_static_info())}],
    }
    out.write_text(json.dumps(result), encoding="utf-8")
    print({name: len(cases) for name, cases in result.items()})


if __name__ == "__main__":
    main()

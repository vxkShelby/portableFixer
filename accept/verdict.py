"""python accept/verdict.py <run id>...: every check, a later run replacing the same job of an earlier one, from its result files, not from its colour."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCENARIOS = """portable-ntfs@1.25.0 portable-ntfs@1.26.0 portable-fat32@1.25.0 portable-fat32@1.26.0 portable-exfat@1.25.0 portable-exfat@1.26.0 setup@1.25.0 setup@1.26.0 engine@1.26.0
defender@1.26.0 interrupted@1.26.0 drives@1.26.0 fips@1.26.0 gui@1.26.0 probe@1.26.0 signatures@1.26.0 user_backup@1.26.0 changes@1.26.0""".split()
sys.stdout.reconfigure(encoding="utf-8")
folder = Path(tempfile.mkdtemp())
for run in sys.argv[1:]:
    part = folder / run
    subprocess.run(["gh", "run", "download", run, "-R", "vxkShelby/portableFixer", "-p", "out-*", "-D", str(part)], check=False)
    for job in part.glob("out-*"):
        shutil.rmtree(folder / job.name, ignore_errors=True)
        job.rename(folder / job.name)
rows, bad = {}, 0
for system in ("windows-2022", "windows-2025"):
    for scenario in SCENARIOS:
        path = folder / f"out-{scenario}-{system}" / "results.json"
        if not path.is_file():
            print("NOT TESTED (no result file):", scenario, system)
            bad += 1
            continue
        for r in json.loads(path.read_text(encoding="utf-8")):
            rows.setdefault((scenario, r["name"]), {})[system] = r
for (scenario, name), got in rows.items():
    states = [got.get(s, {"state": "NOT RUN"})["state"] for s in ("windows-2022", "windows-2025")]
    bad += states != ["passed", "passed"]
    print(scenario, "|", name, "|", " / ".join(states))
    for s, r in got.items():
        if r["state"] != "passed":
            print("    ", s, r["detail"][:900].replace("\n", " "))
print(len(rows), "checks,", bad, "not passed everywhere; files in", folder)

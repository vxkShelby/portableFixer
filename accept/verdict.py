"""python accept/verdict.py <run id>...: every check, a later run replacing the same job of an earlier one, from its result files, not from its colour."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCENARIOS = [n + "@1.27.0" for n in "portable-ntfs portable-fat32 portable-exfat setup engine signatures refusals notes startup new127 defender interrupted drives fips gui probe user_backup changes".split()]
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

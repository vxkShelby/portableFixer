"""Stands in for `pfx.exe engine` in tests/test_rust_engine.py: the same JSON
lines, and nothing is run. argv: this file, "engine", its arguments. The
action id says what happens."""
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[2:]
state = Path(args[args.index("--state-dir") + 1])
with open(state / "starts.txt", "a", encoding="utf-8") as starts:
    starts.write(json.dumps(args) + "\n")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from portablefix.version import APP_VERSION  # noqa: E402

HELLO = {"type": "hello", "seq": None, "protocol": 1, "version": APP_VERSION, "errors": []}
bad = os.environ.get("FAKE_PFX_HELLO", "")
if bad == "exit":
    print("refused: An update is being installed", file=sys.stderr)
    sys.exit(1)
if bad == "crash":
    print("cannot start", file=sys.stderr)
    sys.exit(1)
if bad == "text":
    print("not json", flush=True)
    time.sleep(60)


def say(**reply):
    print(json.dumps(reply), flush=True)


say(**{**HELLO, **(json.loads(bad) if bad else {})})
waiting = None
for line in sys.stdin:
    request = json.loads(line)
    seq, action = request["seq"], request.get("action")
    with open(state / "requests.txt", "a", encoding="utf-8") as requests:
        requests.write(line)
    run_id = f"engine-{seq}"
    if request["type"] == "cancel":
        say(type="result", seq=waiting, run_id=request["run_id"], exit_code=-3, output=["stopped"], pfjson=[],
            check_state=None, already_applied=False, undo_steps=[], irreversible="x - exit -3", recorded=True)
        say(type="result", seq=seq, run_id=request["run_id"])
        continue
    if action == "dies_silent":
        os._exit(3)
    say(type="started", seq=seq, run_id=run_id)
    if action == "refused":
        say(type="error", seq=seq, code="refused", text="refused: not today")
        continue
    if action == "unknown":
        say(type="error", seq=seq, code="unknown_action", text="unknown action")
        continue
    if action == "bug":
        say(type="error", seq=seq, code="internal_error", text="oops")
        sys.exit(1)
    say(type="line", seq=seq, text="50 %")
    if action == "waits":
        waiting = seq
        continue
    if action == "ops":
        folder = state / "Backups" / run_id / "state"
        folder.mkdir(parents=True)
        (folder / f"{action}.json").write_text("{}")
    if action in ("dies", "ops"):
        os._exit(3)
    logs = state / "Backups" / run_id / "scanners" / action / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "scan.txt").write_text(run_id)
    say(type="result", seq=seq, run_id=run_id, exit_code=0, output=["done"], pfjson=[{"undo": {}}], check_state="APPLIED",
        already_applied=False, undo_steps=["Write-Output undo"], irreversible="", recorded=action != "unrecorded")

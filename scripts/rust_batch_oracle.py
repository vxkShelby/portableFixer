"""Differential oracle for preset batches in the Rust port (rust/pfx-app/src/batch.rs,
batch_resume.rs). Not shipped.

    python scripts/rust_batch_oracle.py cases OUT.json
    python scripts/rust_batch_oracle.py live DIR              # CI only
    python scripts/rust_batch_oracle.py compare PYTHON RUST PYTHON [RUST PYTHON ...]

`cases` runs the real cli._Run and batch_resume.py on generated cases and
writes what they did. Nothing on this PC is asked or changed: every process,
probe, restore point, registry backup and report is a fake.

`live` runs `--preset full_diagnostic --live` (SAFE, read-only) through Python,
through Rust's batch runner with its real gate on a signed copy of the catalog
(rust/pfx-app/tests/batch_live.rs), and through Python again, and compares, up to ROUNDS times.

`compare` compares such runs: each argument is a state folder, with the --json
output of its run beside it (<folder>.json). Exit code 0 the same, 1 command
output differs (add another RUST PYTHON and ask again), 2 anything else differs.
"""
import base64
import dataclasses
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rust_oracle  # noqa: E402  (also stands in for Qt where there is none)
from rust_oracle import ROOT  # noqa: E402

from portablefix import (  # noqa: E402
    action_service, batch_resume, cli, disk_health, hive_backup, module_engine, preflight, restore_point, signing, undo,
)
from portablefix.settings import Settings  # noqa: E402
from portablefix.target_user import TargetUser  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "state_1x"
NOW = datetime(2026, 12, 24, 10, 0, 0, 123456, timezone.utc)
RUN_ID = "20261224T090000-abcd1234"
rng = random.Random(6)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def us(when: datetime) -> int:
    return (when - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)


# --- batch_resume.py ---------------------------------------------------------

def _pending(**fields) -> batch_resume.PendingBatch:
    values = dict(
        run_id=RUN_ID, action_ids=["sfc_scannow", "dism_restorehealth"], restart_after="disk_full_scan_reboot",
        job={"technician": "J\u00e1na", "client": "Nov\u00e1k \"&\" <syn>", "note": "a\nb\t\u2028\U0001f600\x7f\x01"},
        undo_steps=["Write-Output 'sp\u00e4\u0165'\nexit\r\n"], irreversible=["[MODERATE] X (x)"],
        hive_backups=["Backups\\r\\hives-1"], items={"sfc_scannow": ["run-1", "{A} b"]},
        snapshot_before={"free_gb": 12.5, "n": 3, "big": 1e22, "small": 1.5e-7, "none": None, "autostart": ["\u017e"], "checks": {}},
    )
    return batch_resume.PendingBatch(**{**values, **fields})


def save_cases(state: Path) -> list[dict]:
    batches = [
        _pending(), _pending(dry_run=True), _pending(restart_after="", job={}, items={}, snapshot_before={}),
        _pending(undo_steps=[], irreversible=[], hive_backups=[]),
        _pending(action_ids=[f"a{n}" for n in range(500)], items={}), _pending(undo_steps=["x" * 300_000]),
    ]
    cases = []
    for batch in batches:
        for now in (NOW, NOW.replace(microsecond=0), datetime(2028, 2, 29, 23, 59, 59, 7, timezone.utc)):
            for computer in ("PC-KLIENT", "stra\u00dfe"):
                path = batch_resume.save_pending(state, batch, now=now, computer=computer)
                cases.append({"pending": dataclasses.asdict(batch), "now_us": us(now), "computer": computer,
                              "bytes": b64(path.read_bytes())})
    return cases


def load_files():
    """(name, file, now, computer, only Rust drops it)."""
    for version in ("v1.23.0", "current", "damaged"):
        data = (FIXTURES / version / "Data" / "pending_batch.json").read_bytes()
        saved = json.loads((FIXTURES / "current" / "Data" / "pending_batch.json").read_bytes())
        if version != "damaged":
            saved = json.loads(data)
        created = datetime.fromisoformat(saved["created"])
        yield f"fixture {version}", data, created + timedelta(hours=1), saved["computer"], False
        yield f"old {version}", data, created + timedelta(days=2), saved["computer"], False

    good = json.loads(json.dumps(dataclasses.asdict(_pending(computer="PC-A", created=NOW.isoformat()))))

    def case(name, change, now=NOW, computer="pc-a", rust_drops=False):
        raw = {**good, **change}
        raw = {key: value for key, value in raw.items() if value is not Ellipsis}
        return name, json.dumps(raw).encode(), now, computer, rust_drops

    yield case("good", {})
    for seconds in (-301, -300, -299.999999, 0, 86399.999999, 86400, 86400.000001):
        yield case(f"age {seconds}", {}, now=NOW + timedelta(seconds=seconds))
    for computer in ("PC-B", "", "PC-A "):
        yield case(f"computer {computer!r}", {}, computer=computer)
    yield case("computer folded", {"computer": "STRASSE"}, computer="stra\u00dfe")
    odd = [None, True, False, 0, 1, 1.0, 2, "", "x", [], ["a", 1, None, ""], {}, {"a": "b", "c": 1, "x": ["y"]}, Ellipsis]
    for field in good:
        for value in odd:
            # Python takes True and 1.0 for the version 1.
            drops = field == "version" and value is not Ellipsis and not isinstance(value, (list, dict, str, type(None))) \
                and value == 1 and type(value) is not int
            yield case(f"{field} = {value!r}", {field: value}, rust_drops=drops, computer="")
            yield case(f"{field} = {value!r}, same PC", {field: value}, rust_drops=drops)
    for picks in [["ok", "x;rm"], ["a", "a"], [" a"], "a", [1], ["a"] * 501, [f"i{n}" for n in range(501)], [], None]:
        yield case(f"items {str(picks)[:20]}", {"items": {"sfc_scannow": picks, "dism_restorehealth": ["f"], "other": ["a"]}})
    # A run id is a folder name.
    for run_id in ("..\\..\\x", "a/b", "..", ".x", "C:x", "a b", "\u017e"):
        yield case(f"run id {run_id!r}", {"run_id": run_id}, rust_drops=True)
    for created in ("2026-12-24T11:00:00+01:00", "2026-12-24 10:00:00+00:00", "20261224T100000Z", "2026-12-24T10:00:00.5+00:00"):
        yield case(f"created {created}", {"created": created}, rust_drops=True)
    for created in ("2026-12-24T10:00:00", "2026-02-30T10:00:00+00:00", "yesterday", NOW.isoformat() + " "):
        yield case(f"created {created}", {"created": created})
    text = json.dumps(good)
    for name, data in [("empty", b""), ("cut", text[:200].encode()), ("bom", b"\xef\xbb\xbf" + text.encode()),
                       ("list", b"[]"), ("cp1250", b'{"run_id": "\x9e"}'), ("nul", bytes(100)), ("crlf", json.dumps(good, indent=2).replace("\n", "\r\n").encode())]:
        yield name, data, NOW, "PC-A", False


def load_cases(state: Path) -> list[dict]:
    path = batch_resume.resume_path(state)
    cases = []
    for name, data, now, computer, rust_drops in load_files():
        path.write_bytes(data)
        pending = batch_resume.load_pending(state, now=now, computer=computer)
        assert path.exists() == (pending is not None)
        cases.append({"name": name, "file": b64(data), "now_us": us(now), "computer": computer,
                      "rust_drops": rust_drops and pending is not None,
                      "pending": None if pending is None else dataclasses.asdict(pending)})
    return cases


def sync_cases(state: Path) -> list[dict]:
    path = batch_resume.resume_path(state)
    fixture = (FIXTURES / "current" / "Data" / "pending_batch.json").read_bytes()
    cases = []
    for data in (fixture, fixture[:300], b"[]"):
        for run_id in (json.loads(fixture)["run_id"], "other"):
            for lists in (([], [], []), (["a\nb", "\u017e"], ["x"], ["Backups\\h"])):
                path.write_bytes(data)
                synced = batch_resume.sync_undo(
                    state, run_id, undo_steps=lists[0], irreversible=lists[1], hive_backups=lists[2])
                cases.append({"file": b64(data), "run_id": run_id, "undo": lists[0], "irreversible": lists[1],
                              "hives": lists[2], "synced": synced, "after": b64(path.read_bytes())})
    return cases


def order_cases() -> list[dict]:
    cases = []
    for _ in range(300):
        queue = rng.sample("abcdefgh", rng.randint(0, 8))
        restarts, before = rng.sample("abcdefgh", rng.randint(0, 3)), rng.sample("abcdefgh", rng.randint(0, 3))
        ordered = batch_resume.order_restarting_last(queue, restarts.__contains__)
        split = batch_resume.plan_restart_split(ordered, restarts.__contains__, before.__contains__)
        cases.append({"queue": queue, "restarts": restarts, "before": before, "ordered": ordered,
                      "at": split.restart_action_id, "waiting": list(split.waiting_ids)})
    return cases


def hive_cases(state: Path, other: Path) -> list[dict]:
    inside, outside = state / "Backups" / "r" / "hives-1", state.parent / "elsewhere"
    cases = []
    for paths in ([], [inside], [outside], [inside, outside, state / "x"]):
        saved = batch_resume.saved_hive_paths(state, paths)
        loaded = batch_resume.hive_paths_on_load(other, saved)
        cases.append({"paths": [str(p) for p in paths], "saved": saved, "loaded": [str(p) for p in loaded]})
    return cases


# --- load_preset -------------------------------------------------------------

PRESET_DECOYS = ["quick_clean", "shop", "plain"]
DECOY = '{"actions": ["decoy"]}'


def preset_cases(folder: Path) -> list[dict]:
    settings = Settings(custom_presets={"shop": ["a", "b"], "\u017e": ["c"]})
    file = folder / "p1.json"
    ids = [["a", "b", "a"], [], ["x"] * 501, [str(n) for n in range(500)], "a", None, ["a", ""], ["a", 1], {"a": "b"}]
    items = [{}, None, [], 0, "", {"a": ["1", "2", "1"]}, {"a": []}, {"a": "1"}, {"a": [1]}, {"a": ["it's"]}, {"a": ["x;y"]},
             {"a": ["\u017e"]}, {"b": ["1"], "a": ["2"]}, ["a"], "a", 1, {"a": [f"i{n}" for n in range(501)]}]
    contents = [json.dumps({"name": "n", "actions": value}) for value in ids]
    contents += [json.dumps({"actions": ["a"], "items": value}) for value in items]
    contents += [json.dumps({"name": value, "actions": ["a"]}) for value in ("", "\u017e", None, 1, ["a"])]
    contents += [json.dumps({"items": {"a": ["?"]}}), "{}", "[1]", "null", "", "{not json", '{"actions": ["a"],}', "\ufeff{}",
                 '{"actions": ["a"], "actions": ["b"]}']
    cases = []

    def add(value, case):
        try:
            preset = cli.load_preset(value, settings)
            case["preset"] = [preset.name, preset.action_ids, preset.items]
        except cli.CliError as exc:
            case["error"] = str(exc).replace(str(file), "<file>")
        cases.append(case)
    for content in contents:
        file.write_text(content, encoding="utf-8")
        add(str(file), {"file": b64(file.read_bytes())})
    # Files in the current folder: a name is never one of them, a path is.
    before = os.getcwd()
    os.chdir(folder)
    try:
        for name in PRESET_DECOYS:
            Path(name).write_text(DECOY, encoding="utf-8")
        for value in ("quick_clean", "full_diagnostic", "privacy_debloat", "shop", "\u017e", "nope", "it's", "missing.JSON",
                      "plain", "./plain", ".\\plain", "./quick_clean", "sub/plain", "Quick_Clean"):
            add(value, {"value": value})
    finally:
        os.chdir(before)
    assert cases[-6]["error"].startswith("unknown preset") and cases[-5]["preset"] == ["plain", ["decoy"], {}]
    return cases


# --- cli._Run ----------------------------------------------------------------

def _catalog() -> dict[str, str]:
    """pf:<action>:<what> in a command tells the fakes which one runs."""
    def action(name, risk, **fields):
        lines = {"label_sk": f"\u017d {name}", "label_en": f"The {name}", "risk": risk, "command": f"'pf:{name}:run '", **fields}
        return f"  - id: {name}\n" + "".join(f"    {key}: {json.dumps(value)}\n" for key, value in lines.items())

    undo_command, items = "Write-Output 'back'", "'pf:{}:items '"
    first = [
        action("read", "SAFE"), action("diag", "SAFE", preview_command="'pf:diag:preview '"),
        action("disk", "SAFE", stresses_disk=True), action("online", "SAFE", needs_internet=True, inactivity_timeout_sec=900),
        action("quiet_change", "SAFE", changes_system=True, undo_command=undo_command),
        action("pick_safe", "SAFE", items_command=items.format("pick_safe"), undo_command="'undo ' + $__pfItem"),
    ]
    second = [
        action("change", "MODERATE", undo_command=undo_command, check_command="'pf:change:check '", hard_cap_sec=4000),
        action("cache", "MODERATE", changes_system=False), action("user_change", "MODERATE", undo_command="$__pfUserHive"),
        action("pick", "MODERATE", items_command=items.format("pick")),
        action("first_restart", "REQUIRES_REBOOT", restart_before_next=True, bitlocker_sensitive=True),
        action("reboot", "REQUIRES_REBOOT", undo_command=undo_command), action("wipe", "DESTRUCTIVE"),
        action("wipe_undo", "DESTRUCTIVE", undo_command=undo_command), action("offline", "REQUIRES_REBOOT", restarts_pc=True),
    ]
    return {
        "Modules/m90_a/actions.yaml": "module_id: m90_a\ncategory: DIAGNOSTICS\nactions:\n" + "".join(first),
        "Modules/m91_b/actions.yaml": "module_id: m91_b\ncategory: REPAIR\nactions:\n" + "".join(second),
    }


def _finding(name, severity) -> dict:
    return {"findings": [{"id": name, "severity": severity, "area": "disk", "msg_sk": "\u017dl\u00e9", "msg_en": f"{name} is {severity}"}]}


def _disk(status) -> str:
    return f"VERDICT: disk=0 system=yes status={status} reasons=R1 name=Disk"


def _pick(*choices):
    return rng.choice(choices)


def _random_case(actions: list[str], n: int) -> dict:
    usual = rng.random() < 0.6
    live = n % 4 != 0
    queue = rng.sample(actions, rng.randint(0, 6))
    if rng.random() < 0.05:
        queue.append("missing")
    outcomes = {}
    for name in queue:
        lines = _pick([], [f"{name} ok"], ["\u017elt\u00fd", "", "  two  "])
        outcome = {"lines": lines, "code": 0 if rng.random() < 0.7 else _pick(1, 7, -1, -2, 4294967295), "pfjson": []}
        if name in ("diag", "read") and rng.random() < 0.6:
            outcome["pfjson"] = [_finding(_pick("disk.a", "disk.b"), _pick("ok", "attention", "critical")), {"metrics": [{"kind": "disk", "device": "0" * 16, "wear_pct": 1.5}]}]
        if name.startswith("pick"):
            outcome["pfjson"] = [{"undo": {"id": item, "prior": {"Value": 1}}} for item in _pick([], ["i1"], ["i1", "i2"])]
            listed = [json.dumps({"id": item}) for item in _pick([], ["i1"], ["i1", "i2", "i3"])]
            outcomes[f"{name}:items"] = {"lines": ["noise", *listed], "code": _pick(0, 0, 0, 1)}
        if name == "change" and rng.random() < 0.3:
            outcome |= {"skipped": True, "code": 0}
        outcomes[f"{name}:run"] = outcomes[f"{name}:preview"] = outcome
    probes = {"is_admin": True, "pending_reboot": [], "system_free_bytes": 50 * 1024**3, "power": [False, None],
              "disk_health": _disk("OK"), "internet": True, "bitlocker_on": False}
    if not usual:
        probes |= {
            "is_admin": _pick(True, True, False, None), "pending_reboot": _pick([], ["cbs"], ["file_rename"], ["wu", "file_rename"], None),
            "system_free_bytes": _pick(1024**3, 7 * 1024**3, 50 * 1024**3, None), "power": _pick([True, 10], [True, 80], [False, None], None),
            "disk_health": _pick(_disk("OK"), _disk("UNKNOWN"), _disk("WARNING"), _disk("FAILING"), "", None),
            "internet": _pick(True, False, None), "bitlocker_on": _pick(True, False, None),
        }
    sid = _pick(None, "S-1-5-21-1-2-3-1001")
    made = rng.random() < 0.75
    return {
        "queue": queue, "items": {name: _pick(["i1"], ["i2", "gone"], ["i1", "i2"]) for name in queue if name.startswith("pick") and rng.random() < 0.8},
        "live": live, "accept_risk": _pick(None, "MODERATE", "DESTRUCTIVE", "DESTRUCTIVE", "DESTRUCTIVE"), "language": _pick("sk", "en"),
        "outcomes": outcomes, "probes": probes, "is_admin": probes["is_admin"] is not False,
        "target_sid": sid, "target_user": "PC\\J\u00e1n" if sid else "", "target_status": "different" if sid else "unknown",
        "restore_point": {"success": made, "detail": "" if made else _pick("", "VSS off", "a: ", "timed out."), "sequence": _pick(None, 42) if made else None},
        # From this call on undo.ps1 cannot be written.
        "undo_breaks_at": rng.randint(0, 6) if rng.random() < 0.2 else None,
        "hive_ok": rng.random() < 0.75, "hive_detail": _pick("", "reg save failed (exit 1)."),
    }


def _mask(text: str, state: Path) -> str:
    text = text.replace(json.dumps(str(state))[1:-1], "<state>").replace(str(state), "<state>")
    return re.sub(r"hives-2.{14}", "hives-<time>", text)


def _break_undo(state: Path) -> None:
    """A folder where undo.ps1 should be."""
    path = undo.undo_script_path(state, "R1")
    path.unlink(missing_ok=True)
    path.mkdir(parents=True)


def _run_batch(case: dict, modules: list, state: Path) -> None:
    """Adds to `case` what cli._Run does with it."""
    calls = case["calls"] = []

    def call(*parts):
        if len(calls) == case["undo_breaks_at"]:
            _break_undo(state)
        calls.append(list(parts))

    class FakeRun:
        def __init__(self, plan, inactivity_timeout_sec=None, hard_cap_sec=None, check_plan=None):
            self.plan, self.check_state = plan, None
            call("run", plan.display_command, inactivity_timeout_sec, hard_cap_sec, check_plan and check_plan.display_command)
            marker = plan.display_command.split("pf:")[1].split(" ")[0]
            outcome = case["outcomes"].get(marker, {}) if plan.argv else {}
            self.captured_output, self.pfjson = outcome.get("lines", []), outcome.get("pfjson", [])
            self.code, self.skipped_applied = outcome.get("code", 0), outcome.get("skipped", False)

        def run(self, emit=lambda line: None):
            for line in self.captured_output:
                emit(line)
            return self.code

    def make_restore_point(description):
        call("restore_point", description)
        made = case["restore_point"]
        info = {} if made["sequence"] is None else {"sequence_number": made["sequence"], "creation_time": "20261224"}
        return restore_point.RestorePointResult(made["success"], made["detail"], info)

    def save_hives(dest):
        call("save_hives", _mask(str(dest), state))
        return hive_backup.HiveBackupResult(case["hive_ok"], case["hive_detail"], dest)

    values = case["probes"]
    probes = preflight.Probes(
        power=lambda: values["power"] and preflight.PowerStatus(*values["power"]),
        disk_health=lambda: None if values["disk_health"] is None else disk_health.parse_verdicts(values["disk_health"]),
        **{name: (lambda n=name: values[n]) for name in ("pending_reboot", "system_free_bytes", "is_admin", "internet", "bitlocker_on")},
    )
    lines = []
    target = TargetUser(status=case["target_status"], target_sid=case["target_sid"], target_user=case["target_user"])
    deps = cli.Deps(is_admin=lambda: case["is_admin"], target_user=lambda: target, probes=lambda: probes,
                    create_restore_point=make_restore_point, save_hives=save_hives,
                    take_snapshot=lambda checks=None: {}, out=lines.append)
    args = SimpleNamespace(live=case["live"], accept_risk=case["accept_risk"], job_client="")
    run = cli._Run(args, cli.Preset("t", case["queue"], case["items"]), modules, state, Settings(), case["language"], deps, False)
    run.run_id = "R1"
    chosen, choose = [], run.choose_items
    run.choose_items = lambda queue: chosen.extend(choose(queue)) or list(chosen)
    with mock.patch.object(cli, "PlanRun", FakeRun), mock.patch.object(action_service, "PlanRun", FakeRun), \
            mock.patch.object(cli.report, "generate_report", lambda *a, **k: ("r.html", None)), \
            mock.patch.object(undo, "_record_sha256", lambda *a: None):
        try:
            case["exit_code"] = run.execute()
        except cli.CliError as exc:
            lines.append(f"[PortableFix] {exc}")
            case["exit_code"] = cli.EXIT_ERROR
    case["lines"] = [_mask(line, state) for line in lines if not line.startswith("[PortableFix] Report: ")]
    case["results"], case["findings"] = run.results, deps.result.get("findings")
    audit, files = [], {}
    for path in sorted((p for p in state.rglob("*") if p.is_file()), key=lambda p: "/" + p.relative_to(state).as_posix()):
        content = _mask(path.read_bytes().decode("utf-8"), state)
        if path.parent.name != "Logs":
            files["/" + path.relative_to(state).as_posix()] = content
            continue
        for line in content.splitlines():
            entry = {**json.loads(line), "timestamp": "", "hostname": "", "duration_sec": None}
            if entry["action_id"] == "batch_duration":
                entry["output"] = ""
            audit.append(json.dumps(entry))
    case["audit"], case["files"] = audit, files
    # Rust starts no batch that stresses a disk of unknown health, or services
    # Windows when it is not known whether a restart is pending.
    profile = preflight.profile_for([run.find(aid) for aid in chosen])
    known = disk_health.worst(disk_health.gate_disks(probes.disk_health() or [])) != "UNKNOWN"
    refused = (profile.stresses_disk and not known) or (profile.servicing and values["pending_reboot"] is None)
    case["rust_refuses"] = case["live"] and refused and any(json.loads(e)["action_id"] == "preflight" for e in audit)


def batch_cases(folder: Path) -> tuple[dict, list[dict]]:
    catalog = _catalog()
    modules = [module_engine.load_module(Path(path), text) for path, text in catalog.items()]
    names = [a.id for m in modules for a in m.actions]
    usual = [name for name in names if name != "offline"]
    cases = [_random_case(names if n % 25 == 0 else usual, n) for n in range(900)]
    for n, case in enumerate(cases):
        state = folder / f"batch-{n}"
        state.mkdir()
        _run_batch(case, modules, state)
        shutil.rmtree(state)
    return catalog, cases


def cases(out: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="pf-batch-") as tmp:
        folder = Path(tmp).resolve()
        catalog, batches = batch_cases(folder)
        result = {
            "saves": save_cases(folder), "loads": load_cases(folder), "syncs": sync_cases(folder), "orders": order_cases(),
            "hives": hive_cases(folder, folder.parent / "other"), "presets": preset_cases(folder), "batches": batches,
        }
        print({name: len(found) for name, found in result.items()})
        result |= {"hive_state": str(folder), "hive_other": str(folder.parent / "other"), "catalog": catalog,
                   "preset_decoys": PRESET_DECOYS, "decoy": DECOY}
    out.write_text(json.dumps(result), encoding="utf-8")
    return 0


# --- full_diagnostic for real ------------------------------------------------

PRESET = "full_diagnostic"
ROUNDS = 5  # the workflow's not elevated step has the same number


def _audit(state: Path) -> list[dict]:
    (log,) = (state / "Logs").glob("*.jsonl")
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _compare_round(first: Path, rust: Path, last: Path) -> tuple[list[str], dict[str, list[str]]]:
    """The audit log and the --json object of Rust against the Python runs
    before and after it, and the parts of the report: the same entries in the same order, every field equal
    but the times, the run id and the engine's mark. Command output holds times and counters: where
    the two Python runs differ, Rust must have every line that both have.
    Returns what differs, and by action the command output that does."""
    problems, output = [], {}
    logs = [_audit(state) for state in (first, rust, last)]
    # Rust records every real action once more before it starts (rust/README.md, Deviations).
    begun = [entry["subject"].split("/")[1] for entry in logs[1] if entry["action_id"] == "action_started"]
    logs[1] = [entry for entry in logs[1] if entry["action_id"] != "action_started"]
    ran = [entry["action_id"] for entry in logs[1] if entry["module_id"] != "_system"]
    if begun != ran or ran != cli.PRESETS[PRESET]:
        problems.append(f"actions: started {begun}, ran {ran}")
    names = [[(entry["module_id"], entry["action_id"]) for entry in log] for log in logs]
    if not names[0] == names[1] == names[2]:
        problems.append(f"entries: {names}")
    identical = 0
    for before, ours, after in zip(*logs):
        name = ours["action_id"]
        if (before.get("engine_run"), ours.get("engine_run")) != (None, ours["run_id"]):
            problems.append(f"{name}: engine_run {ours.get('engine_run')!r}, python {before.get('engine_run')!r}")
        for field in before.keys() | ours.keys():
            a, r, b = before.get(field), ours.get(field), after.get(field)
            if field in ("timestamp", "run_id", "duration_sec", "engine_run") or r in (a, b):
                continue
            if field == "output" and name != "batch_duration":
                case = [{"exit_code": 0, "check_state": None, "skipped": False, "captured": (x or "").split("\n")} for x in (a, r, b)]
                if wrong := rust_oracle._safe_problems(name, *case)[1]:
                    output[name] = wrong
            elif field in ("findings", "metrics") and a != b:
                # Measured values: the same records.
                ids = [[(x.get("id"), x.get("severity"), x.get("device")) for x in records] for records in (a, r, b)]
                if ids[1] not in (ids[0], ids[2]):
                    problems.append(f"{name}: {field} {r!r}, python {a!r} / {b!r}")
            elif name != "batch_duration" or field != "output":
                problems.append(f"{name}: {field} {r!r}, python {a!r} / {b!r}")
        identical += ours["output"] in (before["output"], after["output"])
    told = [json.loads(state.with_name(state.name + ".json").read_text(encoding="utf-8-sig")) for state in (first, rust, last)]
    for field in ("exit_code", "dry_run", "results"):
        if told[1][field] not in (told[0][field], told[2][field]):
            problems.append(f"--json {field}: {told[1][field]!r}, python {told[0][field]!r} / {told[2][field]!r}")
    reports = []
    for state, log in zip((first, rust, last), logs):
        (path,) = (state / "Reports").glob("*.json")
        rust_oracle._run_file(path)  # the page is the one Python makes of this report.json
        data = json.loads(path.read_text(encoding="utf-8"))
        reports.append((list(data), [event["kind"] for event in data["events"]], [a["action_id"] for a in data["actions"]], data["app_version"], data["os"]))
        assert path.name.removesuffix(".json").endswith(log[0]["run_id"]), path
    if reports[1] not in (reports[0], reports[2]):
        problems.append(f"report: {reports}")
    print(f"{PRESET} --live: {len(ran)} actions, {len(logs[1])} audit entries, {identical} with the same output, "
          f"exit {[t['exit_code'] for t in told]}")
    return problems, output


def compare(*runs: Path) -> int:
    """Python, Rust, Python, Rust, ...: every round must be the same but for
    command output, and each action's output must be right in one round. What the
    engine does wrong comes back every time; a load, a size or the order in
    which Windows lists the disks does not.
    shortcut: a fault in output that shows only now and then passes, read the
    AGAIN lines of the log if one is suspected."""
    rounds = [_compare_round(*runs[n:n + 3]) for n in range(0, len(runs) - 2, 2)]
    problems = [problem for wrong, _ in rounds for problem in wrong]
    always = set.intersection(*(set(output) for _, output in rounds))
    for n, (_, output) in enumerate(rounds, 1):
        for name, text in output.items():
            print("MISMATCH" if name in always else "AGAIN", f"round {n} {name}: {text[0][:3000]}")
    for problem in problems:
        print("MISMATCH", problem)
    print(f"{len(rounds)} round(s), {len(problems)} mismatch(es), output never the same: {sorted(always)}", flush=True)
    return 2 if problems else 1 if always else 0


def live(folder: Path) -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("live runs a whole preset for real - CI runners only")
    # What a release holds of the catalog, signed with the test key.
    app, manifest = folder / "app", f"#portablefix-version:{rust_oracle.APP_VERSION}\n"
    shutil.copytree(ROOT / "Modules", app / "Modules")
    for path in sorted(p for p in (app / "Modules").rglob("*") if p.is_file()):
        manifest += f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(app).as_posix()}\n"
    (app / "Data").mkdir()
    (app / "Data" / "SHA256SUMS").write_bytes(signing.sign(manifest.encode(), rust_oracle.TEST_SEED))
    key = bytes(rust_oracle.SigningKey(rust_oracle.TEST_SEED).verify_key).hex()

    def python(name: str) -> None:
        with (folder / f"{name}.json").open("wb") as out:
            subprocess.run([sys.executable, ROOT / "main.py", "--preset", PRESET, "--live", "--json", "--language", "en",
                            "--out", folder / name], stdout=out, cwd=ROOT, timeout=900)

    def rust(name: str) -> None:
        subprocess.run(["cargo", "test", "--locked", "-p", "pfx-app", "--test", "batch_live", "--", "--nocapture"], cwd=ROOT / "rust",
                       check=True, timeout=900, env={**os.environ, "PFX_BATCH_LIVE": str(folder), "PFX_BATCH_KEY": key})
        for end in ("", ".json"):
            (folder / f"rust{end}").rename(folder / f"{name}{end}")

    python("python0")
    runs, code = [folder / "python0"], 1
    for n in range(1, ROUNDS + 1):
        rust(f"rust{n}")
        python(f"python{n}")
        runs += [folder / f"rust{n}", folder / f"python{n}"]
        code = compare(*runs)
        if code != 1:
            break
    return code


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    name, count = argv[1] if len(argv) > 1 else "", len(argv) - 2
    command = {"cases": cases, "live": live, "compare": compare}.get(name)
    if command is None or not (count >= 3 and count % 2 if name == "compare" else count == 1):
        print(__doc__)
        return 2
    return command(*(Path(arg).resolve() for arg in argv[2:]))


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""The Python side of the Rust differential test (rust/README.md). Not shipped.

    rust_oracle.py resources              rewrites every generated file under rust/*/resources
    rust_oracle.py oracle <out.json>      catalog, symptoms, plans, phase 2a cases to compare
    rust_oracle.py live <out.json>        runs curated read-only/SAFE plans with Python's executor
    rust_oracle.py safe-live <out.json>   runs every SAFE action with Python's executor (CI only)
    rust_oracle.py compare-safe <python.json> <rust.json>
                                          compares, and runs those that differ once more with Python
    rust_oracle.py check-audit <log>      Python reads a Rust-written audit log line for line
    rust_oracle.py compare-cli <pfx.exe>  --list-actions / --symptom / --json: main.py and pfx, same bytes and exit code

`resources` writes the constant texts (PowerShell fragments, the SK/EN table,
the report's fixed head, CSS and script, the update swap script) once, so the
Rust side embeds the very same text instead of a hand-typed copy; CI
regenerates them and fails when a committed copy is stale.

`oracle` dumps what the Python engine builds - every module and action as
loaded, the symptom table, and the execution plan of every action in every
mode that applies - for `cargo test` (rust/pfx-core/tests/differential.rs) to
compare string by string. Windows only: the plans contain paths, which
pathlib joins with the OS separator.
"""
import collections
import dataclasses
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
from pathlib import Path
from unittest import mock

import yaml
from nacl.signing import SigningKey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import PySide6.QtCore  # noqa: F401
except ImportError:
    # Only the QThread wrappers need Qt; the plan builder and the loader do not.
    qtcore = types.ModuleType("PySide6.QtCore")
    qtcore.QThread = type("QThread", (), {})
    qtcore.Signal = lambda *a, **k: None
    sys.modules["PySide6"] = types.ModuleType("PySide6")
    sys.modules["PySide6.QtCore"] = qtcore

from portablefix import (  # noqa: E402
    action_service, audit_log, backup_acl, disk_health, elevation, executor, ops, paths, pfjson, ps_helpers, report,
    signing, symptoms, undo, update_swap,
)
from portablefix import items as items_mod  # noqa: E402
from portablefix import target_user  # noqa: E402
from portablefix.i18n import _STRINGS  # noqa: E402
from portablefix.module_engine import load_all_modules, load_catalog  # noqa: E402
from portablefix.target_user import TargetUser  # noqa: E402
from portablefix.update_swap_script import SWAP_SCRIPT  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rust_redaction_oracle  # noqa: E402

TARGET_USER = TargetUser(
    status="DIFFERENT", process_sid="S-1-5-21-1-2-3-500", target_sid="S-1-5-21-1111111111-2222222222-3333333333-1001",
    target_user="PC\\client", admin_protection=True, profile="C:\\Users\\D\u2019Arcy $x",
)
TEMP_PROTECT = r"C:\Users\tech\AppData\Local\Temp\PortableFix-stick"
ITEM_IDS = ["Item.One", "{GUID-2}", "Item.One"]


def _json_text(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def report_head() -> str:
    """The report's constant HTML: the <head> lines before <title>, with the
    CSP hash of report.js. Unpacking fails if they ever depend on the language."""
    with tempfile.TemporaryDirectory(prefix="pf-oracle-") as tmp:
        [head] = {
            report.render_report_html(report.build_report_data(Path(tmp), "run", [], language, {}, {}))
            .split("<head>", 1)[1].split("<title>", 1)[0]
            for language in _STRINGS
        }
    return head


def resources() -> dict[str, str]:
    """Every generated file: path under rust/ -> text."""
    return {
        "pfx-core/resources/ps_text.json": _json_text(ps_text()),
        "pfx-app/resources/i18n.json": _json_text(_STRINGS),
        "pfx-app/resources/report_head.html": report_head(),
        "pfx-app/resources/report.css": report._CSS,
        "pfx-app/resources/report.js": report._JS,
        "pfx-app/resources/update_swap.ps1": SWAP_SCRIPT,
    }


def ps_text() -> dict:
    return {
        "helpers": [[name, body] for name, body in ps_helpers.HELPERS.items()],
        "harden_ps": backup_acl.HARDEN_PS,
        "undo_save_paths": undo.SAVE_PATHS_PS,
        "undo_safe_paths": undo.SAFE_PATHS_PS,
        "undo_restore_paths": undo.RESTORE_PATHS_PS,
        "ops_engine": ops._ENGINE,
        "ops_apply": ops._APPLY,
        "ops_hive_funcs": ops._HIVE_FUNCS,
    }


def op_json(op) -> dict:
    fields = {k: (list(v) if isinstance(v, tuple) else v) for k, v in vars(op).items()}
    return {ops.op_kind(op): fields}


def action_json(action) -> dict:
    data = {k: v for k, v in vars(action).items() if k != "ops"}
    data["risk"] = action.risk.value
    data["ops"] = [op_json(op) for op in action.ops]
    data["has_undo"] = action.has_undo
    return data


def plan_json(plan) -> dict:
    # argv[0] is this machine's powershell.exe path - compared separately.
    return {
        "mode": plan.mode,
        "display": plan.display_command,
        "argv": plan.argv[1:] if plan.argv else None,
        "cleanup_argv": plan.cleanup_argv[1:] if plan.cleanup_argv else None,
        # What CreateProcess gets after the program.
        "command_line": subprocess.list2cmdline(plan.argv[1:]) if plan.argv else None,
    }


def plan_cases(modules, state_dir: Path) -> list[dict]:
    cases = []

    def add(case: dict, plan) -> None:
        cases.append({"case": case, "plan": plan_json(plan)})

    for module in modules:
        for action in module.actions:
            temp = TEMP_PROTECT if action.id in (action_service.USER_TEMP_ID, action_service.SYSTEM_TEMP_ID) else None
            for mode, dry_run, user in (("run", False, True), ("run", False, False), ("dry_run", True, True)):
                run_id = f"R{len(cases)}"
                prepared = action_service.prepare_plan(
                    action, dry_run=dry_run, state_dir=state_dir, run_id=run_id,
                    target_user=TARGET_USER if user else None, temp_protect=Path(temp) if temp else None,
                    item_ids=ITEM_IDS if action.items_command else None,
                )
                add({
                    "action": action.id, "mode": mode, "user": user, "run_id": run_id,
                    "temp_protect": temp, "item_ids": ITEM_IDS if action.items_command else None,
                }, prepared.plan)
            check = action_service.check_plan(action, dry_run=False, target_user=TARGET_USER)
            if check is not None:
                add({"action": action.id, "mode": "check", "user": True}, check)
            if action.items_command:
                plan = executor.build_execution_plan(
                    action.items_command, dry_run=False, target_user=TARGET_USER, harden_backups=False,
                )
                add({"action": action.id, "mode": "items", "user": True}, plan)
            if action.undo_command and not action.items_command:
                for user in (True, False):
                    outcome = action_service.undo_outcome(
                        action, 0, language="en", target_user=TARGET_USER if user else None,
                    )
                    cases.append({"case": {"action": action.id, "mode": "undo", "user": user}, "undo": outcome.steps})
    return cases


SYNTHETIC_OPS = [
    [{"reg_set": {"path": "HKLM\\SOFTWARE\\Pf Test\\{A}", "name": "(default)", "type": "string", "value": "it's \u2019q\u2019"}},
     {"reg_set": {"path": "HKCU\\Software\\Classes\\pf.test\\shell", "name": "Bin", "type": "Binary", "value": [0, 15, 255]}},
     {"reg_set": {"path": "HKCU\\Software\\Classes", "name": "Multi", "type": "MultiString", "value": ["a", "b'c", ""]}},
     {"reg_set": {"path": "HKU\\.DEFAULT\\Control Panel", "name": "Q", "type": "QWord", "value": 18446744073709551615}},
     {"reg_set": {"path": "HKCR\\pf", "name": "D", "type": "DWord", "value": 4294967295}},
     {"reg_set": {"path": "HKCU\\Software\\X", "name": "E", "type": "ExpandString", "value": "%SystemRoot%\\x"}},
     {"reg_delete": {"path": "HKCU\\Software\\X", "name": "Old.Value"}},
     {"service_start_type": {"name": "DiagTrack", "start_type": "automatic_delayed"}},
     {"service_start_type": {"name": "Svc_1", "start_type": "manual"}},
     {"task_state": {"path": "\\Microsoft\\Windows\\Pf (x)\\Task 1", "enabled": True}},
     {"task_state": {"path": "\\RootTask", "enabled": False}}],
    [{"reg_delete": {"path": "HKLM\\SOFTWARE\\X", "name": "V"}}],
]
PS_STR_SAMPLES = ["", "plain", "it's", "C:\\Users\\D\u2019Arcy", "\u2018\u201a\u201b", "tab\there", "line\nbreak",
                  "del\x7f", "$env:x `n", "\u017eluťou\u010dk\u00fd k\u00f4\u0148", "\U0001F600"]
HELPER_SAMPLES = ["Remove-PfSafe $x", "Remove-Pf\u017fafe", "Get-PfProf\u0131les", "Get-PfProf\u0130les", "remove-pfsafe", "XRemove-PfSafe", "Remove-PfSafeX", "-Get-PfProfiles",
                  "Get-PfProfiles-", "a;Get-PfProfiles;b", "Get-PfVal\nTest-PfReparse", "Grant-PfAdminTree x",
                  "_Get-PfVal", "Get-PfVal_", "\u00e9Get-PfVal", "Get-PfVal1", "Get-PfVal.", ""]


# --- phase 2a: output decoding, undo, audit log, PFJSON ------------------------

DECODE_SAMPLES = [
    b"plain\r\nlines\nand a tail",
    b"progress 10%\rprogress 50%\rprogress 100%\r\ndone\r\r\n",
    "Overenie 100 % dokon\u010den\u00e9.\r\n\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430\r\n".encode("utf-16-le"),
    "\u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430\u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0430".encode("utf-16-le"),
    b"utf8 first\n" + "then sfc \u010d\r\n".encode("utf-16-le") + b"\nback to utf8 \xc5\xbe\n",
    b"bad \xff utf8 \xe2\x82\n\xc5",
    b"x" * 4095 + b"\r\n" + b"y" * 5000 + b"\r" + b"z\n",
    b"a" * 4095 + "\u017e".encode() + b"\n",
    b"nul\x00 inside\x00\n\x00\n",
    bytes([0x41, 0, 0, 0xD8, 0x42, 0, 0, 0xDC, 0x0A, 0, 0x3D, 0xD8, 0x00, 0xDE, 0x0A, 0]),
    "line\r\n".encode("utf-16-le") * 1500,
    b"",
    b"\r\r\r",
    b"PFJSON:{\"undo\": {\"id\": \"A\"}}\r\nPFJSON:[1]\nPFJSON:  {\"findings\": []}  \n",
]

PFJSON_LINES = [
    'PFJSON:{"undo": {"id": "run-0a1b2c3d4e5f", "prior": {"src": "user"}}}',
    'PFJSON:{"findings": [{"id": "disk.smart", "severity": "critical", "area": "disk", "msg_en": " Disk \\n failing ",'
    ' "msg_sk": "", "fix": ["chkdsk_scan", "bad id!", 5]}, {"id": "disk.smart", "severity": "ok", "area": "disk",'
    ' "msg_en": "dup"}, {"id": "Bad", "severity": "ok", "area": "disk", "msg_en": "x"},'
    ' {"id": "sec.fw", "severity": "attention", "area": "security", "msg_en": "x", "fix": "sec_firewall_status"}]}',
    'PFJSON:{"findings": {"id": "one.only", "severity": "ok", "area": "boot", "msg_en": "single object"}}',
    'PFJSON:{"metrics": {"value": [{"kind": "disk", "device": "0123456789abcdef", "name": " Samsung \\t SSD ",'
    ' "wear_pct": 3, "temperature_c": 41.5, "power_on_hours": 1e13, "x": 1}], "Count": 1}}',
    'PFJSON:{"metrics": [{"kind": "battery", "device": "fedcba9876543210", "cycle_count": true, "wear_pct": 12.25},'
    ' {"kind": "battery", "device": "fedcba9876543210", "wear_pct": 1}, {"kind": "gpu", "device": "0123456789abcdef"}]}',
    'PFJSON:{"a": 1, "a": 2}',
    "PFJSON:not json",
    "PFJSON:[1, 2]",
    "PFJSON:",
    "not a pfjson line",
]

ITEM_LINES = ['{"id": "A b", "label": "x"}', '{"id": " bad"}', "x", '{"id": "A b"}', '  {"id": "C"}  ', "[1]",
              '{"id": 5}', '{"id": "a$b"}', '{"id": "D", "id": "E"}']
CHECK_SAMPLES = [["x", " applied ", ""], ["NOT_APPLIED", "maybe"], [], ["", "  "], ["Not_Applied"], ["unknown"]]
VERDICT_SAMPLE = (
    "noise\nVERDICT: disk=0 system=yes status=WARNING reasons=smart.wear,temp name=Samsung SSD \n"
    "  VERDICT: disk=? system=no status=OK reasons=- name=-\nVERDICT: disk=1 system=maybe status=OK reasons=- name=-\n"
    "VERDICT: disk=2 system=no status=BAD reasons=- name=x\nVERDICT: disk=3 system=no status=FAILING reasons=a name=\n"
)


def _decode_cases(tmp: Path) -> list:
    cases = []
    for i, data in enumerate(DECODE_SAMPLES):
        path = tmp / f"decode{i}.bin"
        path.write_bytes(data)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            segments = [[text, real] for text, real in executor._iter_output_segments(fd)]
        finally:
            os.close(fd)
        cases.append({"hex": data.hex(), "segments": segments, "clean": [executor._clean_line(t) for t, _ in segments]})
    return cases


def _state_entries(op_list, variant: int) -> list:
    """A plausible captured state per op; `variant` flips existed/kinds."""
    entries = []
    for i, op in enumerate(op_list):
        kind = ops.op_kind(op)
        existed = (i + variant) % 2 == 0
        if isinstance(op, (ops.RegSet, ops.RegDelete)):
            entry = {"i": i, "op": kind, "key": op.path, "name": op.name, "existed": existed}
            if existed:
                reg_type = op.type if isinstance(op, ops.RegSet) else ["DWord", "String", "MultiString", "Binary", "QWord", "ExpandString"][i % 6]
                entry["kind"] = reg_type
                entry["value"] = {
                    "DWord": [7, -1, 4294967295][i % 3], "QWord": [18446744073709551615, -5, 0][i % 3],
                    "String": "it's \u017e", "ExpandString": "%SystemRoot%\\x", "MultiString": [["a", "b'c"], "solo"][i % 2],
                    "Binary": [[0, 15, 255], 7][i % 2],
                }[reg_type]
            elif isinstance(op, ops.RegSet) and variant == 0:
                parent = op.path.rsplit("\\", 1)[0]
                entry["missing_from"] = parent if parent.count("\\") >= 1 else op.path
        elif isinstance(op, ops.ServiceStartType):
            entry = {"i": i, "op": kind, "name": op.name, "existed": existed, "start": [2, 3, 4, 0][i % 4],
                     "delayed": i % 2 == 0}
        else:
            entry = {"i": i, "op": kind, "path": op.path, "existed": existed, "enabled": i % 2 == 1}
        entries.append(entry)
    return entries


def _ops_undo_cases(modules) -> list:
    sets = [(a.id, a.ops, None) for m in modules for a in m.actions if a.ops]
    sets += [("pf_synthetic", ops.parse_ops(raw), raw) for raw in SYNTHETIC_OPS]
    cases = []

    def add(action_id, op_list, raw, state, path):
        text = json.dumps(state, ensure_ascii=False)
        try:
            result, error = ops.undo_script(action_id, op_list, json.loads(text), path), None
        except ops.OpsStateError as exc:
            result, error = None, str(exc)
        cases.append({"action": action_id, "ops": raw, "state": text, "path": path, "result": result, "error": error})

    for action_id, op_list, raw in sets:
        for version in (1, 2):
            for variant in (0, 1):
                state = {"version": version, "action": action_id, "sid": TARGET_USER.target_sid,
                         "user": "PC\\client  name", "entries": _state_entries(op_list, variant)}
                add(action_id, op_list, raw, state, f"C:\\PF\\Backups\\R{variant}\\state\\{action_id}.json")
        base = {"version": 2, "action": action_id, "sid": TARGET_USER.target_sid, "entries": _state_entries(op_list, 0)}
        add(action_id, op_list, raw, {**base, "action": "other"}, None)
        add(action_id, op_list, raw, {**base, "version": 3}, None)
        add(action_id, op_list, raw, {**base, "entries": base["entries"][1:]}, None)
        add(action_id, op_list, raw, {**base, "sid": "S-1-5-21-x"}, None)
        tampered = json.loads(json.dumps(base))
        tampered["entries"][0]["i"] = 99
        add(action_id, op_list, raw, tampered, None)
        bad_value = json.loads(json.dumps(base))
        first = bad_value["entries"][0]
        first.update({"existed": True, "kind": "DWord", "value": True} if "key" in first else {"existed": "yes"})
        add(action_id, op_list, raw, bad_value, None)
    return cases


def _undo_outcome_cases(modules) -> list:
    cases = []
    payload_sets = [
        [],
        [{"undo": [{"id": "Item.One", "prior": {"src": "user", "n": 5, "big": 18446744073709551615, "on": True,
                                              "none": None}},
                   {"id": "{GUID-2}"}, {"id": "Item.One"}, {"id": "Other"}, {"id": "{GUID-2}", "prior": {"x": 1}}]}],
        [{"undo": {"id": "{GUID-2}", "prior": {"bad-key": 1}}}],
    ]
    for module in modules:
        for action in module.actions:
            for exit_code in (0, 1, -3):
                for user in (True, False):
                    for p, payloads in enumerate(payload_sets if action.items_command else payload_sets[:1]):
                        language = "en" if exit_code else "sk"
                        outcome = action_service.undo_outcome(
                            action, exit_code, language=language, target_user=TARGET_USER if user else None,
                            ops_state=None, item_ids=["Item.One", "{GUID-2}"], payloads=payloads,
                        )
                        cases.append({"action": action.id, "exit_code": exit_code, "user": user, "language": language,
                                      "payloads": json.dumps(payloads), "steps": outcome.steps,
                                      "irreversible": outcome.irreversible})
    return cases


def _undo_script_cases(tmp: Path) -> list:
    cases = []
    samples = [
        ([], [], []),
        (["step one", "Import-It \"$env:ProgramData\\PortableFix\\x.reg\""], ["[MODERATE] X (x) -\nexit 1", "two  words"],
         [tmp / "hives" / "R1"]),
        (["\u017e step"], [], [Path("C:\\Hive\nBackup")]),
    ]
    for i, (steps, irreversible, hives) in enumerate(samples):
        state_dir = tmp / f"undo{i}"
        # verified=False: nothing is recorded in this PC's registry.
        path = undo.create_undo_script(state_dir, f"R{i}", steps=steps, irreversible=irreversible, hive_backups=hives,
                                       verified=False)
        raw = path.read_bytes()
        cases.append({"state_dir": str(state_dir), "run_id": f"R{i}", "steps": steps, "irreversible": irreversible,
                      "hive_backups": [str(h) for h in hives], "bom": raw.startswith(b"\xef\xbb\xbf"),
                      "text": raw.decode("utf-8-sig")})
    return cases


def _audit_lines() -> list:
    entries = [
        audit_log.make_entry("m01", "os_info", "Get-CimInstance x", 0, "line \u017e\n\"quoted\"\t\x01", False, "R1",
                             risk="SAFE", elevated=True, items=["a", "{b}"],
                             findings=[{"id": "x", "severity": "ok", "n": 1.5, "big": 10 ** 15, "f": 1e16}],
                             metrics=[{"kind": "disk", "wear_pct": 0.1}], target_user="PC\\u",
                             target_user_sid="S-1-5-21-1-2-3-1001", target_user_status="DIFFERENT"),
        audit_log.make_entry("_system", "restore_point", "Checkpoint-Computer", None, "", True, "R2",
                             restore_point_sequence=42, restore_point_created="20261222", subjects=["m/a", "m/b"],
                             decision="skip", warned=True, warning_text="Pozor \U0001F600"),
    ]
    entries[0].duration_sec = round(12.3456, 2)
    entries[1].duration_sec = 0.0001
    lines = [json.dumps(dataclasses.asdict(e)) for e in entries]
    # An older line without the later fields: read with the defaults.
    lines.append(json.dumps({k: v for k, v in dataclasses.asdict(entries[0]).items()
                             if k not in ("metrics", "duration_sec", "items")}))
    return lines


def phase2(tmp: Path, modules) -> dict:
    return {
        "decode": _decode_cases(tmp),
        "pfjson": [{"line": line, "parsed": pfjson.parse_line(line), "is_pfjson": pfjson.is_pfjson(line)}
                   for line in PFJSON_LINES],
        "findings": pfjson.findings([p for p in map(pfjson.parse_line, PFJSON_LINES) if p]),
        "metrics": pfjson.metrics([p for p in map(pfjson.parse_line, PFJSON_LINES) if p]),
        "pfjson_dumps": [json.dumps(p) for p in map(pfjson.parse_line, PFJSON_LINES) if p],
        "check_state": [[lines, executor.parse_check_state(lines)] for lines in CHECK_SAMPLES],
        "verdicts": [dataclasses.asdict(v) for v in disk_health.parse_verdicts(VERDICT_SAMPLE)],
        "ops_undo": _ops_undo_cases(modules),
        "undo_outcome": _undo_outcome_cases(modules),
        "undo_script": _undo_script_cases(tmp),
        "hostname": socket.gethostname(),
        # [line, what Python writes back after reading it]
        "audit_lines": [[line, json.dumps(dataclasses.asdict(audit_log.AuditEntry(**json.loads(line))))]
                        for line in _audit_lines()],
        "item_lines": ITEM_LINES,
        "item_ids_parsed": [i.id for i in items_mod.parse_items(ITEM_LINES)],
        "powershell_executable": paths.powershell_executable(),
    }


# Complaints beside every phrase, title and synonym of symptoms.yaml: error
# codes, misspellings, odd punctuation, characters that fold in odd ways.
SYMPTOM_QUERIES = [
    "", "   ", "?!", "_", "pc", "qwertzuiop", "nejde", "problem", "nejde internet", "NEJDE INTERNET!!!", "nejde internt",
    "internett nefunguje", "outlok sa neotvara", "Outlook sa neotv\u00e1ra", "Outlook sa neotva\u0301ra", "outlook",
    "tlaciaren netlac\u00ed", "tlaciarn", "tla\u010diare\u0148 nejde vobec", "printr not printing", "wi-fi", "WiFi won't connect",
    "won\u2019t boot", "e-mail", "'e-mail'", "`-'", "blue screen", "bluescreen", "modr\u00e1 obrazovka smrti", "pomaly pocitac",
    "slow computer very slow", "pocitac je pomaly a nejde internet a netlaci", "zvuk nehra bluetooth sluchadla",
    "0x80073712", "0X80073712", "80073712", "0x8007", "0x80070005", "0x800f081f", "0x80070643", "0x8024402c", "0x80240034",
    "0x0000011b", "0x00000709", "0x7E", "0xc0000005", "0xc000021a", "0x80004005", "error 0x80070002 update", "chyba 1068",
    "INACCESSIBLE_BOOT_DEVICE", "inaccessible boot device", "VCRUNTIME140.dll", "err_connection_reset", "DNS_PROBE_FINISHED_NXDOMAIN",
    "\uff29\uff2e\uff34\uff25\uff32\uff2e\uff25\uff34", "\U0001d422\U0001d427\U0001d42d\U0001d41e\U0001d42b\U0001d427\U0001d41e\U0001d42d",
    "\ufb01rewall", "\u0130NTERNET", "\u212aeyboard", "internet\u4e2dwifi", "\u0441\u0435\u0442\u044c internet", "disk \u00bd plny", "\U0001f600 internet",
    "internet\u200bwifi", "internet\nwifi\ttlac", "a" * 299 + " internet", "x " * 146 + "internet", "x " * 147 + "internet",
]

# What the shipped file does not hold: colliding and malformed synonyms, weak
# words that are not text, a tie, a phrase of weak or stop words only.
SYNTHETIC_SYMPTOMS = """
synonyms:
  spusta: [spustenie, 'two words', 5, pad]
  pada: [pad, padne, spusti]
  'not one': [x]
  42: [answer]
  tlac: notalist
weak: [nejde, problem, 3, null]
symptoms:
  - {id: b_tie, title_sk: B, title_en: B, why_sk: w, why_en: w, phrases_sk: [alfa beta, nejde], diagnostics: [d]}
  - {id: a_tie, title_sk: A, title_en: A, why_sk: w, why_en: w, phrases_en: [alfa beta, the pc], diagnostics: [d]}
  - {id: c_weak, title_sk: C, title_en: C, why_sk: w, why_en: w, phrases_sk: [nejde alfa problem gama], diagnostics: [d], fixes: [d, e]}
  - {id: d_syn, title_sk: D, title_en: D, why_sk: w, why_en: w, phrases_sk: [padne spustenie], diagnostics: [d]}
  - {id: a_tie, title_sk: A, title_en: A, why_sk: w, why_en: w, phrases_en: [x], diagnostics: [d]}
  - 7
"""
SYNTHETIC_QUERIES = ["alfa beta", "alfa", "alfabeta", "nejde", "nejde problem", "nejde alfa", "problem gama nejde", "pad", "spusti",
                     "answer", "42", "beta gama alfa nejde problem"]


def _matches(table, queries) -> list:
    return [
        {"query": q, "matches": [[m.symptom.id, m.score, list(m.matched_words)] for m in symptoms.suggest(table, q)]}
        for q in queries
    ]


def _ranges(test) -> list:
    """[first, last] of every run of code points `test` holds for."""
    runs = []
    for c in range(0x110000):
        if test(chr(c)):
            if runs and runs[-1][1] == c - 1:
                runs[-1][1] = c
            else:
                runs.append([c, c])
    return runs


def symptom_matching(table) -> dict:
    """symptoms.suggest() on every phrase, title and synonym of the table
    plus the lists above, and the character tables behind words()."""
    raw = yaml.safe_load((ROOT / "Modules" / symptoms.SYMPTOMS_FILE).read_text(encoding="utf-8"))
    queries = [t for s in table.symptoms for t in (*s.phrases, s.title_sk, s.title_en)]
    queries += [str(w) for canonical, variants in raw["synonyms"].items() for w in (canonical, *variants)]
    # A dropped letter in every phrase.
    queries += [p[: len(p) // 2] + p[len(p) // 2 + 1:] for s in table.symptoms for p in s.phrases]
    synthetic, errors = symptoms.parse(yaml.safe_load(SYNTHETIC_SYMPTOMS))
    word = re.compile(r"\w")
    folds = []
    for c in range(0x80, 0x110000):
        if word.match(chr(c)):
            folded = re.sub("[^a-z0-9]+", " ", symptoms.fold(chr(c)).translate(symptoms._JOINERS))
            if folded != " ":
                folds.append([c, folded])
    return {
        "synonyms": table.synonyms, "weak": sorted(table.weak),
        "queries": _matches(table, dict.fromkeys(queries + SYMPTOM_QUERIES)),
        "synthetic": {"yaml": SYNTHETIC_SYMPTOMS, "errors": errors, "synonyms": synthetic.synonyms, "weak": sorted(synthetic.weak),
                      "queries": _matches(synthetic, SYNTHETIC_QUERIES)},
        "folds": folds,
        "word_chars": _ranges(word.match),
        "unassigned": _ranges(lambda ch: unicodedata.category(ch) == "Cn"),
    }


TEST_SEED = bytes(range(32))  # tests/signing_keys.py


def _module_yaml(module_id: str, action_id: str, command: str = "Write-Output x") -> str:
    return (f"module_id: {module_id}\ncategory: DIAGNOSTICS\nactions:\n  - id: {action_id}\n    label_sk: A\n"
            f"    label_en: A\n    risk: SAFE\n    command: {command}\n")


def elevated_catalog(tmp: Path) -> dict:
    """What the shipped app loads as administrator (S6, owner decision D13),
    from a folder a standard user can write and from Program Files."""
    shipped = {"Modules/m01_a/actions.yaml": _module_yaml("m01_a", "a"),
               "Modules/m02_b/actions.yaml": _module_yaml("m02_b", "b"), "Modules/symptoms.yaml": "symptoms: []\n"}
    own = "UserModules/shop/actions.yaml"
    user = {own: _module_yaml("shop", "shop_action")}
    edited = {"Modules/m02_b/actions.yaml": _module_yaml("m02_b", "b", "Write-Output evil")}

    def manifest(files: dict, seed: bytes = TEST_SEED) -> dict:
        lines = "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  {rel}\n" for rel, text in files.items())
        return {"Data/SHA256SUMS": signing.sign(lines.encode(), seed).decode()}

    signed = shipped | manifest(shipped)
    trees = {
        "signed": signed,
        "user modules": signed | user,
        "edited module": signed | user | edited,
        "edited shared file": signed | user | {"Modules/symptoms.yaml": "symptoms: [] # changed\n"},
        "extra file": signed | {"Modules/m01_a/planted.ps1": "evil"},
        "signed user module": shipped | user | manifest(shipped | user),
        "user module reuses an id": signed | {own: _module_yaml("shop", "a")},
        "user module reuses a module id": signed | {own: _module_yaml("m01_a", "shop_action")},
        "no manifest": shipped | user,
        "unsigned manifest": shipped | user | {"Data/SHA256SUMS": manifest(shipped)["Data/SHA256SUMS"].split("ed25519:")[0]},
        "another key": shipped | user | manifest(shipped, bytes(range(1, 33))),
    }
    public_key = bytes(SigningKey(TEST_SEED).verify_key)
    cases = []
    for n, (name, files) in enumerate(trees.items()):
        base = tmp / "elevated" / str(n)
        for rel, text in files.items():
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            (base / rel).write_bytes(text.encode())
        for protected in (False, True):
            for allow_modified in (False, True):
                with mock.patch.object(signing, "PUBLIC_KEYS", (public_key,)), \
                        mock.patch.object(sys, "frozen", True, create=True), \
                        mock.patch.object(elevation, "is_admin", lambda: True), \
                        mock.patch.object(paths, "is_protected_install", lambda d, p=protected: p):
                    modules, errors = load_catalog(base, allow_modified)
                cases.append({
                    "name": f"{name}, protected={protected}, allow_modified={allow_modified}", "files": files,
                    "protected": protected, "allow_modified": allow_modified,
                    "modules": [[m.module_id, m.custom] for m in modules], "errors": len(errors),
                })
    env = os.environ
    folders = [str(ROOT), str(tmp), "C:\\", str(Path(paths._windows_dir()) / "Temp"), env["ProgramData"] + "\\PortableFix",
               env["LOCALAPPDATA"] + "\\Programs\\PortableFix"]
    for root in paths._program_files_dirs():
        folders += [root, root + "\\", root.upper() + "\\PortableFix", root + "\\No Such\\App", root + "x",
                    root + "\\..\\PortableFix", root.replace("\\", "/") + "/PortableFix"]
    return {
        "public_key": list(public_key), "cases": cases,
        "protected_install": [[f, paths.is_protected_install(Path(f))] for f in folders],
    }


def elevated_environment() -> dict:
    """What an elevated child gets, and which inherited names it must not."""
    names = [prefix + "x" for prefix in paths._CODE_LOADING_PREFIXES] + list(paths._CODE_LOADING_NAMES)
    names += [name.lower() for name in names] + ["COR", "CORE", "MY_COR_X", "TEMP", "COR_PROF\u0131LER", "P\u017fX", "\u010cAS"]
    return {
        "system32": paths._system32_dir(), "windows": paths._windows_dir(),
        "program_files": next(iter(paths._program_files_dirs()), None),
        "dropped": [[name, paths.loads_code(name)] for name in names],
        "values": {name.upper(): value for name, value in paths.elevated_environment().items()},
    }


def oracle(state_dir: Path) -> dict:
    modules, errors = load_all_modules(ROOT / "Modules")
    actions = {a.id: a for m in modules for a in m.actions}
    table, symptom_errors = symptoms.load(ROOT / "Modules" / symptoms.SYMPTOMS_FILE, actions)
    synthetic = []
    for raw in SYNTHETIC_OPS:
        op_list = ops.parse_ops(raw)
        command, preview = ops.build("pf_synthetic", op_list, "Done - sign out.")
        synthetic.append({"ops": raw, "command": command, "preview": preview, "check": ops.check_script(op_list)})
    return {
        # prepare_plan finds the scanners library under the base dir of this checkout.
        "app_dir": str(paths.get_base_dir()),
        "state_dir": str(state_dir),
        "target_user": {
            "sid": TARGET_USER.target_sid, "profile": TARGET_USER.profile,
            "admin_protection": TARGET_USER.admin_protection,
        },
        "powershell_flags": paths.powershell_argv()[1:],
        "catalog": {
            "modules": [
                {"module_id": m.module_id, "category": m.category.value, "custom": m.custom,
                 "actions": [action_json(a) for a in m.actions]}
                for m in modules
            ],
            "errors": errors,
        },
        "symptoms": {
            "symptoms": [
                {"id": s.id, "title_sk": s.title_sk, "title_en": s.title_en, "why_sk": s.why_sk, "why_en": s.why_en,
                 "phrases": list(s.phrases), "diagnostics": list(s.diagnostics), "fixes": list(s.fixes)}
                for s in table.symptoms
            ],
            "errors": symptom_errors,
            "matching": symptom_matching(table),
        },
        "plans": plan_cases(modules, state_dir),
        "elevated_catalog": elevated_catalog(state_dir),
        "elevated_environment": elevated_environment(),
        "ops_synthetic": synthetic,
        "ps_str": [[s, ops.ps_str(s)] for s in PS_STR_SAMPLES],
        "helpers_for": [[s, ps_helpers.helpers_for(s)] for s in HELPER_SAMPLES],
        "phase2": phase2(state_dir, modules),
        "redaction": rust_redaction_oracle.cases(),
    }


# Live differential (Windows CI): read-only checks and previews, and SAFE
# actions that only read (plus net_flush_dns, which only empties the DNS
# cache), run by both executors. Nothing here touches %ProgramData%\PortableFix.
LIVE_CASES = [
    *[("check", a) for a in ("tune_visual_effects_performance", "tune_sticky_keys_disable", "tune_end_task_taskbar",
                             "tune_classic_context_menu", "tune_disable_game_dvr", "tune_foreground_priority",
                             "net_disable_multimedia_throttling", "hard_uac_restore_default", "hibernation_off")],
    *[("preview", a) for a in ("tune_visual_effects_performance", "tune_sticky_keys_disable", "tune_classic_context_menu",
                               "tune_disable_game_dvr")],
    # Not os_info: its "Uptime:" line differs between the two runs by design.
    # sec_lsa_runasppl_status needs the RunAsPPL value rust.yml sets first: Windows
    # writes it itself some minutes after boot, between the two runs.
    *[("run", a) for a in ("bios_info", "tune_power_plan_report", "sec_rdp_status", "sec_uac_status", "sec_lsa_runasppl_status",
                           "sec_wdigest_status", "tune_path_sanity_report", "net_flush_dns",
                           "disk_check_scheduled", "sec_autologon_check")],
    *[("script", s) for s in (
        "Write-Output 'one'; Write-Output 'PFJSON:{\"findings\": {\"id\": \"t.x\", \"severity\": \"ok\", "
        "\"area\": \"disk\", \"msg_en\": \"m\"}}'; Write-Output 'two'; exit 3",
        "cmd /u /c echo Pr\u00edpad \u010d. 5; [Console]::Out.Write(\"a`rb`r`nc\"); exit -1",
        "Write-Error 'to stderr'; Write-Output '\u017elu\u0165ou\u010dk\u00fd'",
        # Not `sfc /? | Select-Object`: PowerShell mis-decodes sfc's UTF-16 into a
        # few garbage bytes, and how those split into pipe reads (so whether a
        # chunk looks UTF-16) is timing, in Python as in Rust. cmd /u above
        # covers UTF-16 deterministically.
    )],
]


def live(state_dir: Path) -> dict:
    modules, _ = load_all_modules(ROOT / "Modules")
    actions = {a.id: a for m in modules for a in m.actions}
    return {
        "state_dir": str(state_dir), "app_dir": str(paths.get_base_dir()),
        "cases": run_live(actions, LIVE_CASES, state_dir), "phase2b": phase2b(actions),
    }


def run_live(actions: dict, cases: list, state_dir: Path) -> list[dict]:
    results = []
    for n, (kind, name) in enumerate(cases):
        run_id = f"L{n}"
        check = None
        if kind == "script":
            plan = executor.build_execution_plan(name, dry_run=False, harden_backups=False)
            timeouts = {}
        elif kind == "check":
            plan = action_service.check_plan(actions[name], dry_run=False, target_user=None)
            timeouts = {"inactivity_timeout_sec": executor.CHECK_INACTIVITY_SEC,
                        "hard_cap_sec": executor.CHECK_HARD_CAP_SEC}
        else:
            action = actions[name]
            assert kind == "preview" or action.risk.value == "SAFE", name
            plan = action_service.prepare_plan(
                action, dry_run=kind == "preview", state_dir=state_dir, run_id=run_id, target_user=None,
            ).plan
            check = action_service.check_plan(action, dry_run=kind == "preview", target_user=None)
            timeouts = {"inactivity_timeout_sec": action.inactivity_timeout_sec, "hard_cap_sec": action.hard_cap_sec}
        run = executor.PlanRun(plan, check_plan=check, **timeouts)
        shown: list[str] = []
        started = time.monotonic()
        code = run.run(shown.append)
        print(f"{kind} {name}: exit {code}, {time.monotonic() - started:.1f} s", flush=True)
        results.append({
            "kind": kind, "name": name, "run_id": run_id, "exit_code": code, "captured": run.captured_output,
            "shown": shown, "pfjson": json.dumps(run.pfjson), "check_state": run.check_state,
            "skipped": run.skipped_applied,
        })
    return results


def safe_live(state_dir: Path, only: list[str] | None = None) -> dict:
    """Every SAFE action (or `only` these) for real (P1.3). Only on a CI
    runner: some of them clean caches or write reports."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("safe-live runs every SAFE action for real - CI runners only")
    modules, _ = load_all_modules(ROOT / "Modules")
    actions = {a.id: a for m in modules for a in m.actions if a.risk.value == "SAFE" and (only is None or a.id in only)}
    return {"state_dir": str(state_dir), "cases": run_live(actions, [("run", a) for a in actions], state_dir)}


def _rust_safe_live(names: list[str]) -> dict:
    """The same actions with Rust, now (the test rust-safe-live.yml built)."""
    with tempfile.TemporaryDirectory(prefix="pf-oracle-") as folder:
        ask, results = Path(folder) / "ask.json", Path(folder) / "rust.json"
        ask.write_text(json.dumps({"only": True, "cases": [{"name": n} for n in names]}), encoding="utf-8")
        subprocess.run(
            ["cargo", "test", "-q", "--locked", "-p", "pfx-core", "--test", "safe_live", "every_safe_action"],
            cwd=ROOT / "rust", check=True, stdout=subprocess.DEVNULL,
            env={**os.environ, "PFX_SAFE_ORACLE": str(ask), "PFX_SAFE_RESULTS": str(results)},
        )
        return {c["name"]: c for c in json.loads(results.read_text(encoding="utf-8"))["cases"]}


# DISM prints its progress when it likes: two Python runs differ as much.
_PROGRESS = re.compile(r"\[[= ]*\d+\.\d%[= ]*\]")
# This action lists the running programs without a signature. While Rust runs
# these are also cargo and the test itself: a higher count and wider columns.
_LISTS_THE_TEST = "sec_process_signature_audit"
_COUNT = re.compile(r"Processes with a non-Valid Authenticode signature \(\d+ of \d+ checked\):")


def _safe_problems(name: str, before: dict, rust: dict, after: dict) -> tuple[list[str], list[str]]:
    """Rust against the Python runs before and after it: wrong exit code or
    state, wrong lines."""
    codes = [f"{key}: python {before[key]!r} / {after[key]!r}, rust {rust[key]!r}"
             for key in ("exit_code", "check_state", "skipped") if rust[key] not in (before[key], after[key])]
    own = name == _LISTS_THE_TEST

    def lines(case):
        kept = [line for line in case["captured"] if not _PROGRESS.fullmatch(line.strip())]
        return [" ".join(line.split()) for line in kept if not _COUNT.fullmatch(line)] if own else kept
    a, r, b = lines(before), lines(rust), lines(after)
    if a == b and not own:
        return codes, [] if r == a else [f"lines: python {a!r}, rust {r!r}"]
    missing = (collections.Counter(a) & collections.Counter(b)) - collections.Counter(r)
    return codes, [f"lines both Python runs have and Rust has not: {list(missing)!r}; rust {r!r}"] if missing else []


def compare_safe(before_path: Path, rust_path: Path) -> int:
    """Where Rust differs from the Python run before it, Python runs the
    action again: if both Python runs agree, Rust is wrong; if they differ
    (times, sizes, counters), Rust must give one of the two exit codes and
    states, and every line both Python runs have.

    The three runs are up to an hour apart, and a service or a cache changes
    meanwhile. So wrong lines (never a wrong exit code or state) are asked for
    again at once: Python, Rust, Python, up to three times. What the engine
    does wrong comes back every time; what the machine did does not.
    shortcut: a fault that shows only now and then passes as "gone when asked
    again", read those lines of the log if one is suspected."""
    before = {c["name"]: c for c in json.loads(before_path.read_text(encoding="utf-8"))["cases"]}
    rust = {c["name"]: c for c in json.loads(rust_path.read_text(encoding="utf-8"))["cases"]}
    if not before or before.keys() != rust.keys():
        print("MISMATCH: not the same actions")
        return 1

    def python(names):
        with tempfile.TemporaryDirectory(prefix="pf-oracle-") as state_dir:
            return {c["name"]: c for c in safe_live(Path(state_dir), names)["cases"]}

    keys = ("exit_code", "check_state", "skipped", "captured")
    differ = [n for n in before if any(before[n][k] != rust[n][k] for k in keys)]
    print(f"{len(before)} SAFE actions, {len(before) - len(differ)} the same; again with Python: {', '.join(differ)}", flush=True)
    after = python(differ) if differ else {}
    failed = again = 0
    for name in differ:
        codes, text = _safe_problems(name, before[name], rust[name], after[name])
        if text and not codes:
            again += 1
            print(f"AGAIN {name}: {text[0][:3000]}", flush=True)
            last = python([name])[name]
            for n in range(1, 4):
                first, ours, last = last, _rust_safe_live([name])[name], python([name])[name]
                codes, text = _safe_problems(name, first, ours, last)
                if codes or not text:
                    break
            if not codes and not text:
                print(f"gone when asked again ({n}): {name}")
        if codes or text:
            failed += 1
            print(f"MISMATCH {name}: " + "; ".join(codes + text)[:3000])
    print(f"compare-safe: {len(before)} SAFE actions, {failed} mismatch(es), {again} asked again")
    return 1 if failed else 0


_ME, _CLIENT, _OTHER = "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1002", "S-1-5-21-1-2-3-1003"
# (process_sid, session_id, explorer_sids, session_user_sid, admin_approval_type)
RESOLVE_CASES = [
    (_ME, 1, [_ME], None, None), (_ME, 1, [_CLIENT], None, None), (_ME, 1, [_CLIENT], None, 2),
    (_ME, 1, [_CLIENT], None, 1), (_ME, 1, [_CLIENT, _CLIENT], _ME, None), (_ME, 1, [_CLIENT, _OTHER], _OTHER, None),
    (_ME, 1, [_CLIENT, _OTHER], None, None), (_ME, 1, [_CLIENT, _OTHER], _ME, None), (_ME, 1, [], _CLIENT, None),
    (_ME, 1, [], None, None), (_ME, None, [], None, None), (_ME, 1, ["s-1-5-21-1-2-3-1001"], None, None),
    (_ME.lower(), 1, [_ME], None, None), (None, 1, [_ME], None, None), ("S-1-5", 1, [_ME], None, None),
    (_ME + "\n", 1, [_ME], None, None), (_ME, 1, ["garbage", _CLIENT + "\n", ""], "S-1-x", None),
    (_ME, 1, [_OTHER, _CLIENT], _CLIENT, 2), (_ME, 1, ["S-1-5-21-1-2-3-\u0663"], None, None),
]


def phase2b(actions) -> dict:
    """Phase 2b (live JSON, this machine): target-user resolution on a
    table, detect() itself, and the %TEMP% self-protection - the junction
    and case cases on real folders under %TEMP%."""
    names = {_CLIENT: "PC\\client", _OTHER: "PC\\other"}
    resolve = []
    for process_sid, session, explorers, session_user, approval in RESOLVE_CASES:
        got = target_user.resolve(
            process_sid, "PC\\tech", session, explorers, session_user, lambda s: names.get(s, ""), approval,
        )
        resolve.append({
            "process_sid": process_sid, "session_id": session, "explorer_sids": explorers,
            "session_user_sid": session_user, "admin_approval_type": approval, "result": dataclasses.asdict(got),
        })
    sessions = [[own, console, target_user.pick_session(own, console)]
                for own in (None, 0, 1, 5) for console in (None, 0, 1, 2, 0xFFFFFFFF)]

    base = Path(tempfile.gettempdir()) / "pfx-oracle-phase2b"
    junction = base / "Link"
    if junction.exists():
        os.rmdir(junction)  # the junction only, never its target
    shutil.rmtree(base, ignore_errors=True)
    root = base / "Root"
    app = root / "Stick" / "PortableFix"
    app.mkdir(parents=True)
    import _winapi
    _winapi.CreateJunction(str(root), str(junction))
    resolved = root.resolve()
    child_cases = [
        (app, root, resolved), (root, root, resolved), (app, junction, junction.resolve()),
        (junction / "Stick" / "PortableFix", junction, junction.resolve()), (base, root, resolved),
        (Path(str(app).upper()), root, resolved), (app, Path(str(root) + "\\"), resolved),
        (app, Path(str(root).replace("\\", "/")), resolved), (app, root, None), (root / "Stick", root, resolved),
        (root / "Missing" / "x", root, resolved),
    ]
    children = []
    for a, raw, res in child_cases:
        got = paths._compute_protected_child(a, raw, res)
        children.append({"app": str(a), "raw": str(raw), "resolved": None if res is None else str(res),
                         "result": None if got is None else str(got)})
    protection = []
    for action_id in ("user_temp", "system_temp"):
        for app_dir in (ROOT, app, Path(tempfile.gettempdir())):
            protect, refusal = action_service.temp_protection(actions[action_id], app_dir)
            protection.append({"action": action_id, "app_dir": str(app_dir),
                               "protect": None if protect is None else str(protect), "refusal": refusal})
    return {
        "resolve": resolve, "pick_session": sessions, "detect": dataclasses.asdict(target_user.detect()),
        "protected_child": children, "temp_protection": protection,
    }


def check_audit(path: Path) -> int:
    """Every line a Rust run appended reads into Python's AuditEntry and
    writes back byte for byte (the log is shared by both engines)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines:
        entry = audit_log.AuditEntry(**json.loads(line))
        again = json.dumps(dataclasses.asdict(entry))
        if again != line:
            print(f"audit line differs after a Python round trip:\n  rust:   {line}\n  python: {again}")
            return 1
    print(f"{path}: {len(lines)} audit line(s) read and rewritten identically by Python")
    return 0 if lines else 1


# (arguments, name of the mutex held meanwhile or None): each is run through main.py and pfx.
UPDATE_MUTEX, WINDOW_MUTEX = "Global\\PortableFix_UpdateInProgress", "Global\\PortableFix_SingleInstance_Mutex"
CLI_CASES = [
    *[([*args, *json_flag, "--language", language], None)
      for language in ("sk", "en") for json_flag in ([], ["--json"])
      for args in (["--list-actions"], ["--symptom", "nejde internet"], ["--symptom=0x80073712"], ["--symptom", "qwertzuiop"])],
    (["--json", "--symptom", "Outlook sa neotv\u00e1ra"], None),
    (["--symptom", ""], None), (["--symptom=", "--json"], None), (["--symptom", "-5", "--json"], None),
    (["--symptom", "- wifi nejde"], None), (["--symptom", "a", "--symptom", "wifi"], None),
    (["--symptom", "wifi", "--list-actions", "--language=en"], None),
    # Refused command lines.
    (["--symptom"], None), (["--symptom", "--json"], None), (["--symptom", "-x", "--json"], None),
    (["--symptom", "nejde", "internet", "--json"], None), (["--list-actions", "--bogus", "x"], None),
    (["--list-actions", "--language", "de", "--json"], None), (["--list-actions=1", "--json"], None),
    (["--list-actions", "--language"], None),
    # --preset, refused before anything runs (whole runs: rust_batch_oracle.py).
    (["--preset"], None), (["--preset=", "--json"], None), (["--preset", "nope", "--json"], None),
    (["--preset", "quick_clean", "--accept-risk", "SAFE", "--json"], None), (["--live", "--preset", "nope", "--accept-risk=DESTRUCTIVE"], None),
    (["--preset", "full_diagnostic", "--live", "--json"], WINDOW_MUTEX), (["--preset", "full_diagnostic"], UPDATE_MUTEX),
    # An open window: the two queries answer, a switch handled before them is refused.
    (["--list-actions", "--json"], WINDOW_MUTEX), (["--symptom", "nejde internet"], WINDOW_MUTEX),
    (["--list-actions", "--purge-client-data", "--json"], WINDOW_MUTEX),
    (["--symptom", "wifi", "--export-preset", "quick_clean", "never-written.json"], WINDOW_MUTEX),
    # An update: everything is refused; a bad command line is still reported first.
    (["--list-actions"], UPDATE_MUTEX), (["--list-actions", "--json"], UPDATE_MUTEX),
    (["--symptom", "nejde internet", "--json"], UPDATE_MUTEX), (["--symptom", "--json"], UPDATE_MUTEX),
]


# --visits and --purge-client-data: {state} is a new copy of a fixture state folder for each program, {pc} the
# computer name in it, made up for this run: --yes never goes without it, since the purge also covers the root of
# the drive the checkout is on.
STATE_CASES = [
    (["--visits", "--out", "{state}"], None), (["--visits", "--out={state}", "--language", "sk", "--json"], None),
    (["--visits", "--out", "{state}", "--since", "2026-12-07"], WINDOW_MUTEX), (["--visits", "--out", "{state}"], UPDATE_MUTEX),
    (["--visits", "--out", "{state}", "--csv", "{state}/a/../only.csv", "--since", ""], None),
    (["--visits", "--out", "{state}", "--csv", "{state}/v.csv", "--html", "{state}/no/such/folder.html", "--json"], None),
    (["--visits", "--out", "{state}", "--since", "2026-02-30"], None), (["--visits", "--out", "{state}", "--since", "24.9.2026", "--json"], None),
    (["--visits", "--list-actions", "--purge-client-data", "--yes", "--pc", "{pc}", "--out", "{state}"], None),
    (["--visits", "--csv"], None), (["--list-actions", "--language", "en", "--out", "{state}/new/folder"], None),
    (["--purge-client-data", "--out", "{state}"], None), (["--purge-client-data", "--out", "{state}", "--older-than", "0", "--json"], None),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}"], WINDOW_MUTEX),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--yes"], WINDOW_MUTEX),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--yes"], UPDATE_MUTEX),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--yes"], None),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--yes", "--older-than", "0", "--json"], None),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--yes", "--older-than", "99999"], None),
    (["--purge-client-data", "--older-than", "-1"], None), (["--purge-client-data", "--older-than", "x", "--json"], None),
    (["--purge-client-data", "--older-than", "1.5"], None), (["--purge-client-data", "--pc"], None),
]


def state_copy(state: Path, pc: str) -> None:
    """The fixture state folder with another computer name, so that no --yes case can match real data."""
    shutil.rmtree(state, ignore_errors=True)
    shutil.copytree(ROOT / "tests" / "fixtures" / "state_1x" / "current", state)
    for path in [p for p in state.rglob("*") if p.is_file()]:
        path.write_bytes(path.read_bytes().replace(b"DIELNA-PC01", pc.encode()))
        path.rename(path.with_name(path.name.replace("DIELNA-PC01", pc)))


def compare_state_cli(pfx: Path) -> int:
    """Same stdout, exit code, and files left behind (names and bytes)."""
    failed = 0
    pc = f"PF-TEST-{os.urandom(8).hex()}"
    with tempfile.TemporaryDirectory(prefix="pf-state-") as folder:
        state = Path(folder).resolve() / "state"
        for template, mutex in STATE_CASES:
            args = [a.replace("{state}", str(state)).replace("{pc}", pc) for a in template]
            assert "--yes" not in args or pc in args
            handle = update_swap.create_mutex(mutex)[0] if mutex else 0
            results = []
            for cmd in ([sys.executable, str(ROOT / "main.py")], [str(pfx.resolve()), "--root", str(ROOT), "--unverified"]):
                state_copy(state, pc)
                run = subprocess.run([*cmd, *args], stdout=subprocess.PIPE, cwd=ROOT, timeout=120)
                left = {str(p.relative_to(state)): p.read_bytes() if p.is_file() else None for p in state.rglob("*")}
                results.append((run.returncode, run.stdout, left))
            update_swap.close_handle(handle)
            python, rust = results
            if python != rust:
                failed += 1
                print(f"MISMATCH {template} ({mutex}): exit {python[0]} / {rust[0]}")
                print(f"  python: {python[1][:1500]!r}\n  rust:   {rust[1][:1500]!r}")
                print("  files:", sorted(k for k in python[2].keys() | rust[2].keys() if python[2].get(k, 0) != rust[2].get(k, 0)))
    print(f"compare-cli: {len(STATE_CASES)} command lines on a state folder, {failed} mismatch(es)")
    return failed


def compare_cli(pfx: Path) -> int:
    """Same stdout bytes and exit code from both programs. The checkout has
    no signed manifest, so pfx loads the catalog --unverified."""
    # The cases without --language use the saved one. A checkout has no
    # settings: English for the comparison (a developer's own file is kept).
    saved = ROOT / "Data" / "settings.json"
    if not saved.exists():
        saved.write_text('{"language": "en"}', encoding="utf-8")
        try:
            return compare_cli(pfx)
        finally:
            saved.unlink()
    failed = 0
    for args, mutex in CLI_CASES:
        handle = 0
        if mutex:
            handle, error = update_swap.create_mutex(mutex)
            if not handle:
                raise OSError(f"could not create {mutex}: {error}")
        try:
            python, rust = (
                subprocess.run([*cmd, *args], stdout=subprocess.PIPE, cwd=ROOT, timeout=120)
                for cmd in ([sys.executable, str(ROOT / "main.py")], [str(pfx.resolve()), "--root", str(ROOT), "--unverified"])
            )
        finally:
            update_swap.close_handle(handle)
        if (python.returncode, python.stdout) != (rust.returncode, rust.stdout):
            failed += 1
            print(f"MISMATCH {args} ({mutex}): exit {python.returncode} / {rust.returncode}")
            for name, run in (("python", python), ("rust", rust)):
                print(f"  {name}: {run.stdout[:600]!r}")
    print(f"compare-cli: {len(CLI_CASES)} command lines, {failed} mismatch(es)")
    failed += compare_state_cli(pfx)
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    # Commands and their output hold characters a cp1252 console cannot print.
    sys.stdout.reconfigure(errors="backslashreplace")
    if argv[1:] == ["resources"]:
        for name, text in resources().items():
            path = ROOT / "rust" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        return 0
    if len(argv) == 4 and argv[1] == "compare-safe":
        return compare_safe(Path(argv[2]), Path(argv[3]))
    if len(argv) != 3 or argv[1] not in ("oracle", "live", "safe-live", "check-audit", "compare-cli"):
        print(__doc__)
        return 2
    out = Path(argv[2])
    if argv[1] == "check-audit":
        return check_audit(out)
    if argv[1] == "compare-cli":
        return compare_cli(out)
    if sys.platform != "win32":
        print(f"rust_oracle.py {argv[1]}: Windows only (the plans hold Windows paths)")
        return 2
    # A fresh folder for the items files prepare_plan writes: a file left
    # from an earlier run would get the next one a "-2" name.
    with tempfile.TemporaryDirectory(prefix="pf-oracle-") as state_dir:
        data = {"oracle": oracle, "live": live, "safe-live": safe_live}[argv[1]](Path(state_dir))
    out.write_text(_json_text(data), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

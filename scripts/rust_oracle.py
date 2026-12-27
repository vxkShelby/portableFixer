"""The Python side of the Rust differential test (rust/README.md). Not shipped.

    rust_oracle.py resources              rewrites every generated file under rust/*/resources
    rust_oracle.py oracle <out.json>      catalog, symptoms, plans, phase 2a cases to compare
    rust_oracle.py live <out.json>        runs curated read-only/SAFE plans with Python's executor
    rust_oracle.py safe-live <out.json>   runs every SAFE action with Python's executor (CI only)
    rust_oracle.py compare-safe <python.json> <rust.json>
                                          compares, and runs those that differ once more with Python
    rust_oracle.py check-audit <log>      Python reads a Rust-written audit log line for line
    rust_oracle.py cli-args <out.json>    what argparse makes of random command lines
    rust_oracle.py compare-cli <pfx.exe>  a table of command lines through main.py and pfx: same bytes, exit code and files;
                                          then `pfx engine` (its JSON lines) against Python's executor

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
import contextlib
import dataclasses
import hashlib
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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
    action_service, audit_log, backup_acl, cli, disk_health, elevation, executor, ops, paths, pfjson, ps_helpers, report,
    signing, symptoms, undo, update_swap,
)
from portablefix import items as items_mod  # noqa: E402
from portablefix import target_user  # noqa: E402
from portablefix.i18n import _STRINGS  # noqa: E402
from portablefix.module_engine import load_all_modules, load_catalog  # noqa: E402
from portablefix.target_user import TargetUser  # noqa: E402
from portablefix.update_swap_script import SWAP_SCRIPT  # noqa: E402
from portablefix.version import APP_VERSION  # noqa: E402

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
        "pfx/resources/cli_help.txt": cli.__doc__.strip() + "\n",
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
    entries.append(dataclasses.replace(entries[0], engine_run="20260924T100001-ffff1111"))
    lines = [audit_log.entry_line(e) for e in entries]
    # An older line without the later fields: read with the defaults.
    lines.append(json.dumps({k: v for k, v in json.loads(lines[0]).items()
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
        "audit_lines": [[line, audit_log.entry_line(audit_log.AuditEntry(**json.loads(line)))]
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

    def manifest(files: dict, seed: bytes = TEST_SEED, version: str = f"#portablefix-version:{APP_VERSION}\n") -> dict:
        lines = "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  {rel}\n" for rel, text in files.items())
        return {"Data/SHA256SUMS": signing.sign(f"{version}{lines}".encode(), seed).decode()}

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
        "older release": shipped | user | manifest(shipped, version="#portablefix-version:1.0.0\n"),
        "no version": shipped | user | manifest(shipped, version=""),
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
    names += list(paths._KEPT_NAMES)
    names += [name.lower() for name in names] + ["COR", "CORE", "MY_COR_X", "TEMP", "COR_PROF\u0131LER", "P\u017fX", "\u010cAS"]
    return {
        "system32": paths._system32_dir(), "windows": paths._windows_dir(),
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
        again = audit_log.entry_line(entry)
        if again != line:
            print(f"audit line differs after a Python round trip:\n  rust:   {line}\n  python: {again}")
            return 1
    print(f"{path}: {len(lines)} audit line(s) read and rewritten identically by Python")
    return 0 if lines else 1


def cli_args() -> list[dict]:
    """Random command lines and what cli.build_parser reads in them, or why it refuses."""
    rng = random.Random(113)
    options = {s: {0: 0, None: 1}.get(a.nargs, a.nargs) for a in cli.build_parser()._actions for s in a.option_strings}
    fitting = {"--language": "sk", "--accept-risk": "MODERATE", "--older-than": "30"}
    values = ["sk", "en", "de", "MODERATE", "DESTRUCTIVE", "SAFE", "30", "-5", "+1_0", " 7 ", "1.5", "-1.5", "-.5", "x", "", "-", "--", "-x",
              "- a b", "-x y", "a b", "--no such", "--bogus", "--bogus=1", "it's", "\u017elt\u00fd", "a=b", "=", "--=", "-h=1", "quick_clean"]
    cases = []
    for _ in range(6000):
        line = []
        for _ in range(rng.randint(1, 4)):
            option = rng.choice(list(options))
            count, value = options[option], fitting.get(option, rng.choice(values)) if rng.random() < 0.8 else rng.choice(values)
            if rng.random() < 0.2:
                option = option[:rng.randint(2, len(option))]
            if count == 1 and rng.random() < 0.3 or rng.random() < 0.03:
                line.append(f"{option}={value}")
                continue
            line += [option, value, rng.choice(values)][:1 + (count if rng.random() < 0.9 else rng.randint(0, 2))]
        case = {"argv": line, "args": None, "error": None}
        try:
            # "" is the same as not given for every option but --symptom: cli.py tests them for truth.
            case["args"] = {k: None if v == "" and k != "symptom" else v for k, v in vars(cli.build_parser().parse_args(line)).items()}
        except cli.CliError as exc:
            case["error"] = str(exc)
        cases.append(case)
    return cases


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
    # The help, also where it stands beside something else.
    (["--help"], None), (["-h", "--json"], None), (["--preset", "quick_clean", "--live", "--help"], WINDOW_MUTEX), (["--help=1", "--json"], None),
    # Shortened options, "--", an option taken for a file name.
    (["--list-actions", "--lang", "sk"], None), (["--symptom", "wifi", "--l", "--json"], None), (["--list-actions", "--js"], None),
    (["--list-actions", "--", "x"], None), (["--symptom", "--", "wifi", "--json"], None),
    (["--export-preset", "quick_clean"], None), (["--export-preset=a", "b", "--json"], None), (["--export-preset", "nope", "--json"], None),
    (["--export-preset", "quick_clean", "never-written.json", "--json"], UPDATE_MUTEX),
    (["--preset", "no/such/file.json"], None), (["--preset", "nosuchfile.JSON", "--json"], None), (["--preset", "tests/", "--json"], None),
    (["--preset", "a?b.json"], None), (["--csv", "x.csv", "--preset="], None), (["--preset", "quick_clean"], WINDOW_MUTEX),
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
    (["--purge-client-data", "--out", "{state}", "--pc", ""], None), (["--purge-client-data", "--out", "{state}", "--pc= ", "--json"], None),
    (["--purge-client-data", "--out", "{state}", "--pc", "{pc}", "--y"], None),
    (["--export-preset", "quick_clean", "{state}/quick.json"], None), (["--export-preset", "full_diagnostic", "{state}/./full.json", "--json"], None),
    (["--export-preset", "quick_clean", "{state}/no/dir/x.json"], None), (["--export-preset", "quick_clean", "{state}/Reports", "--json"], None),
    (["--export-preset", "quick_clean", "{state}/x.json", "--visits", "--purge-client-data", "--yes", "--pc", "{pc}", "--out", "{state}"], None),
    (["--preset", "quick_clean", "--out", "{state}/Data/settings.json", "--json"], None),
]


# Whole --preset runs, elevated, on a copy of the app under Program Files with this catalog. A catalog from there is
# trusted by pfx; nothing in it changes the PC. {p}: the folder of RUN_PRESETS and of the state folder {state}.
RUN_CATALOG = {
    "m90_read": """module_id: m90_read
category: DIAGNOSTICS
actions:
  - {id: t_read, label_sk: "\u010c\u00edtaj", label_en: Read, risk: SAFE, command: "Write-Output 'read ok'; Write-Output ('caf' + [char]0xE9)"}
  - {id: t_preview, label_sk: N\u00e1h\u013ead, label_en: Preview, risk: SAFE, command: "Write-Output 'done'", preview_command: "Write-Output ('would do it as ' + $env:USERNAME)"}
  - {id: t_fail, label_sk: Zlyh\u00e1, label_en: Fails, risk: SAFE, command: "Write-Output 'nope'; exit 7"}
  - {id: t_root, label_sk: Kore\u0148, label_en: Root, risk: SAFE, command: "Write-Output $env:PORTABLEFIX_ROOT"}
  - {id: t_problem, label_sk: Probl\u00e9m, label_en: Problem, risk: SAFE, command: "Write-Output 'PFJSON:{\\"findings\\": [{\\"id\\": \\"disk.health\\", \\"severity\\": \\"attention\\", \\"area\\": \\"disk\\", \\"msg_sk\\": \\"Disk\\", \\"msg_en\\": \\"Disk warning\\", \\"fix\\": [\\"t_change\\"]}]}'"}
""",
    "m91_change": """module_id: m91_change
category: CLEANUP
actions:
  - {id: t_change, label_sk: Zme\u0148, label_en: Change, risk: MODERATE, changes_system: false, command: "Write-Output 'changed'", undo_command: "Write-Output 'undone'", check_command: "Write-Output 'NOT_APPLIED'"}
  - {id: t_applied, label_sk: Hotovo, label_en: Applied, risk: MODERATE, changes_system: false, command: "Write-Output 'never'", check_command: "Write-Output 'APPLIED'"}
  - {id: t_final, label_sk: Nevratn\u00e9, label_en: Final, risk: MODERATE, changes_system: false, command: "Write-Output 'final'"}
  - {id: t_pick, label_sk: Vyber, label_en: Pick, risk: MODERATE, changes_system: false, items_command: "Write-Output '{\\"id\\": \\"a1\\"}'; Write-Output '{\\"id\\": \\"b2\\"}'", command: "foreach ($i in $__pfItems) { Write-Output ('did ' + $i); Write-Output ('PFJSON:{\\"undo\\": {\\"id\\": \\"' + $i + '\\"}}') }", undo_command: "Write-Output ('undo ' + $__pfItem)"}
  - {id: t_restart, label_sk: Re\u0161tart, label_en: Restart, risk: REQUIRES_REBOOT, changes_system: false, restart_before_next: true, command: "Write-Output 'pending'"}
  - {id: t_offline, label_sk: Offline, label_en: Offline, risk: REQUIRES_REBOOT, restarts_pc: true, command: "Write-Output 'never run'"}
  - {id: t_wipe, label_sk: Zma\u017e, label_en: Wipe, risk: DESTRUCTIVE, command: "Write-Output 'never run'"}
""",
}
_BROKEN = "module_id: b\nactions:\n  - {id: b_one, label_sk: B, label_en: B, "
# What a module is refused for (YAML's own errors are worded by each parser).
BROKEN_MODULES = [
    "module_id: b\ncategory: NOPE\n", "category: CLEANUP\n", "module_id: 5\n", "[1]", "module_id: b\nactions: x\n", "module_id: m90_read\n",
    "module_id: b\nactions: [text]\n", "module_id: b\nactions:\n  - {id: b_one, label_sk: B}\n",
    *[_BROKEN + rest + "}\n" for rest in (
        "risk: BAD, command: x", "risk: 5, command: x", "risk: SAFE", "risk: SAFE, command: ' '", "risk: SAFE, command: x, hard_cap_sec: '5'",
        "risk: SAFE, command: x, stresses_disk: 'it''s'", "risk: SAFE, command: x, description_sk: 5", "risk: SAFE, command: x, restarts_pc: true",
        "risk: SAFE, command: x, problem_keywords: []", "risk: SAFE, command: x, check_command: y", "risk: SAFE, ops: []", "risk: MODERATE, ops: 5",
        "risk: MODERATE, ops: [{service: {name: 'a b', start_type: disabled}}]", "risk: MODERATE, ops: [{nope: 1}]",
    )],
    _BROKEN + "risk: SAFE, command: x}\n" + _BROKEN.split("\n")[2] + "risk: SAFE, command: x}\n",
    _BROKEN.replace("b_one", "t_read") + "risk: SAFE, command: x}\n",
]
RUN_SETTINGS = {"language": "en", "allow_modified_modules": True, "custom_presets": {"shop": ["t_read", "t_problem"], "old": ["t_read", "gone"]},
                "technician_name": "J\u00e1n Kov\u00e1\u010d", "redact_for_client": True, "branding_company": "Servis & syn"}
_ALL = ["t_read", "t_preview", "t_fail", "t_change", "t_applied", "t_final", "t_pick", "t_restart", "t_wipe"]
RUN_PRESETS = {
    "all": {"name": "V\u0161etko", "actions": _ALL, "items": {"t_pick": ["a1"]}}, "safe": {"actions": ["t_read", "t_preview", "t_read"]},
    "root": {"actions": ["t_root"]}, "fail": {"name": "f", "actions": ["t_fail", "t_read"]}, "nopick": {"actions": ["t_read", "t_pick"]},
    "change": {"name": "c", "actions": ["t_change", "t_applied", "t_final", "t_pick"], "items": {"t_pick": ["b2", "gone", "a1"]}},
    "restart": {"actions": ["t_restart", "t_read", "t_change"]}, "offline": {"actions": ["t_read", "t_offline"]}, "empty": {"actions": []},
    "wipe": {"actions": ["t_read", "t_wipe"]}, "list": [1], "noactions": {"name": "x"}, "badids": {"actions": ["t_read", 1]},
    "baditems": {"actions": ["t_read"], "items": ["a"]}, "baditem": {"actions": ["t_pick"], "items": {"t_pick": ["a;b"]}},
}
RUN_CASES = [
    ["--preset", "{p}/all.json", "--json"], ["--preset", "{p}/all.json", "--language", "sk", "--job-client", "Nov\u00e1k & syn, " + "x" * 130],
    ["--preset", "shop"], ["--preset=shop", "--live", "--json"], ["--preset", "old", "--json"], ["--preset", "{p}/empty.json", "--json"],
    ["--preset", "{p}/safe.json", "--live", "--json"], ["--preset", "{p}/fail.json", "--live"], ["--preset", "{p}/nopick.json", "--live", "--accept-risk", "MODERATE", "--json"],
    ["--preset", "{p}/nopick.json", "--json"], ["--preset", "{p}/root.json", "--live", "--json"],
    ["--preset", "{p}/change.json", "--live", "--json"], ["--preset", "{p}/change.json", "--live", "--accept-risk", "MODERATE"],
    ["--preset", "{p}/change.json", "--live", "--accept-risk=DESTRUCTIVE", "--json", "--language", "sk"],
    ["--preset", "{p}/restart.json", "--live", "--accept-risk", "MODERATE", "--json"], ["--preset", "{p}/restart.json", "--live"],
    ["--preset", "{p}/wipe.json", "--live", "--accept-risk", "MODERATE", "--json"], ["--preset", "{p}/offline.json", "--json"],
    ["--preset", "{p}/list.json", "--json"], ["--preset", "{p}/noactions.json"], ["--preset", "{p}/badids.json", "--json"],
    ["--preset", "{p}/baditems.json"], ["--preset", "{p}/baditem.json", "--json"], ["--preset", "quick_clean", "--json"],
    ["--export-preset", "shop", "{state}/shop.json"], ["--export-preset", "{p}/change.json", "{state}/copy.json", "--json"],
    ["--list-actions", "--json"], ["--list-actions", "--language", "sk"],
]
_RUN_ID = re.compile(r"\d{8}T\d{6}-[0-9a-f]{8}")


def _mask_report(value, key=""):
    """Without times and measurements: of a snapshot its keys and check states stay."""
    if key in ("snapshot_before", "snapshot_after", "work_time"):
        return [sorted(value), value.get("checks")]
    if key in ("timestamp", "generated_at", "duration_sec"):
        return value if value in (None, "") else ""  # 0.0 is a time too: a run of under 5 ms
    if isinstance(value, dict):
        return {k: _mask_report(v, k) for k, v in value.items()}
    return [_mask_report(v) for v in value] if isinstance(value, list) else value


def _run_file(path: Path):
    """What of a file a run left must be the same from both programs."""
    text = path.read_bytes().decode("utf-8")
    if path.suffix == ".jsonl":
        # pfx records every real action once more before it starts (rust/README.md, Deviations).
        entries = [e for e in map(json.loads, text.splitlines()) if e["action_id"] != "action_started"]
        for entry in entries:
            entry.pop("engine_run", None)  # compare_run_cli looks at it
            entry |= {"timestamp": "", "duration_sec": None, "output": "" if entry["action_id"] == "batch_duration" else entry["output"]}
        return json.dumps(entries)
    if path.parent.name == "Reports" and path.suffix == ".json":
        data = json.loads(text)
        # As Python writes it, and beside it the page Python makes of it.
        assert text == json.dumps(data, indent=2, ensure_ascii=False).replace("\n", "\r\n"), path
        assert path.with_suffix(".html").read_bytes().decode("utf-8") == report._render_html(data).replace("\n", "\r\n"), path
        return json.dumps(_mask_report(data))
    if path.suffix == ".html":
        return path.with_suffix(".json").exists()
    return "\n".join(line for line in text.split("\n") if not line.startswith("# generated: "))


def _on_elevated_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true" and elevation.is_admin()


# main.py as the shipped program with `rust_engine` on: it must hand each command line to App\\pfx.exe (P2.4).
# The manifest is signed with the test key, which only this Python trusts; exit code 99: Python did the work itself.
FORWARDER = """import sys
sys.path[:0] = [{app!r}, {tests!r}]
import signing_keys
from portablefix import cli, signing
signing.PUBLIC_KEYS = (signing_keys.TEST_PUBLIC_KEY,)
run = cli.run
cli.run = lambda argv, deps=None: run(argv, deps=deps) if deps is not None else sys.exit(99)
import main
sys.exit(main.main())
"""


def forwarding_app(app: Path, pfx: Path) -> list[str]:
    """Gives a copy of the app what it needs to forward; the command that starts it."""
    for name in ("App", "Data"):
        (app / name).mkdir(exist_ok=True)
    shutil.copy(pfx, app / "App" / "pfx.exe")
    line = f"#portablefix-version:{APP_VERSION}\n{hashlib.sha256(pfx.read_bytes()).hexdigest()}  App/pfx.exe\n"
    (app / "Data" / "SHA256SUMS").write_bytes(signing.sign(line.encode(), bytes(range(32))))
    starter = app / "forward.py"
    starter.write_text(FORWARDER.format(app=str(app), tests=str(ROOT / "tests")), encoding="utf-8")
    return [sys.executable, str(starter)]


@contextlib.contextmanager
def forwarding_checkout(pfx: Path):
    """[the command] of a copy of this checkout under Program Files, whose
    catalog pfx takes as 1.x does; [] where that cannot be."""
    if not _on_elevated_ci():
        print("compare-cli: not through main.py's forwarding (elevated CI runners only)")
        yield []
        return
    app = Path(os.environ["ProgramFiles"]) / f"PortableFix-test-{os.urandom(4).hex()}"
    try:
        app.mkdir()
        shutil.copy(ROOT / "main.py", app)
        for name in ("portablefix", "Modules"):
            shutil.copytree(ROOT / name, app / name, ignore=shutil.ignore_patterns("__pycache__"))
        command = forwarding_app(app, pfx)
        saved = json.loads((ROOT / "Data" / "settings.json").read_text(encoding="utf-8"))
        (app / "Data" / "settings.json").write_text(
            json.dumps({**saved, "allow_modified_modules": True, "rust_engine": True}), encoding="utf-8")
        yield [command]
    finally:
        shutil.rmtree(app, ignore_errors=True)


def compare_run_cli(pfx: Path) -> int:
    """RUN_CASES: same stdout, exit code, audit log, undo.ps1, report.json and page."""
    if not _on_elevated_ci():
        print("compare-cli: whole runs skipped (elevated CI runners only)")
        return 0
    failed, codes = 0, set()
    app = Path(os.environ["ProgramFiles"]) / f"PortableFix-test-{os.urandom(4).hex()}"
    try:
        app.mkdir()
        shutil.copy(ROOT / "main.py", app)
        shutil.copytree(ROOT / "portablefix", app / "portablefix", ignore=shutil.ignore_patterns("__pycache__"))
        for name, text in RUN_CATALOG.items():
            (app / "Modules" / name).mkdir(parents=True)
            (app / "Modules" / name / "actions.yaml").write_text(text, encoding="utf-8")
        forwarded = forwarding_app(app, pfx)
        presets = app / "presets"
        presets.mkdir()
        for name, preset in RUN_PRESETS.items():
            (presets / f"{name}.json").write_text(json.dumps(preset), encoding="utf-8")
        state = presets / "state"

        def reports_is_a_file():
            state.mkdir(exist_ok=True)
            (state / "Reports").write_text("x")

        def broken_modules():
            for n, text in enumerate(BROKEN_MODULES):
                path = app / "Modules" / f"m92_broken{n}" / "actions.yaml"
                path.parent.mkdir(exist_ok=True)
                path.write_text(text, encoding="utf-8")

        nothing = {"before": lambda: None, "env": {}}
        cases = [(args, nothing) for args in RUN_CASES]
        # The app folder in %TEMP%; a report that cannot be written; a module that does not load.
        cases += [(["--preset", "shop", "--json"], nothing | {"env": {"TEMP": str(app.parent)}}),
                  (["--list-actions"], nothing | {"env": {"TEMP": str(app)}}),
                  (["--preset", "shop", "--json"], nothing | {"before": reports_is_a_file}),
                  (["--list-actions", "--json"], nothing | {"before": broken_modules}), (["--preset", "{p}/safe.json"], nothing)]
        for template, extra in cases:
            args = [a.replace("{state}", str(state)).replace("{p}", str(presets)) for a in template]
            results = []
            for cmd in ([sys.executable, str(app / "main.py")], [str(pfx.resolve()), "--root", str(app)], forwarded):
                (app / "Data" / "settings.json").write_text(
                    json.dumps({**RUN_SETTINGS, "rust_engine": cmd is forwarded}), encoding="utf-8")
                shutil.rmtree(state, ignore_errors=True)
                state.mkdir()
                extra["before"]()
                run = subprocess.run([*cmd, *args, "--out", str(state)], stdout=subprocess.PIPE, cwd=presets, timeout=300,
                                     env={**os.environ, **extra["env"]})
                stdout = _RUN_ID.sub("<run>", run.stdout.decode("utf-8"))
                for log in state.glob("Logs/*.jsonl"):
                    marks = {e.get("engine_run") for e in map(json.loads, log.read_text(encoding="utf-8").splitlines())}
                    assert marks == {log.stem if results else None}, (cmd, log.stem, marks)  # Python's own run comes first
                files = {_RUN_ID.sub("<run>", str(p.relative_to(state))): _RUN_ID.sub("<run>", str(_run_file(p)))
                         for p in state.rglob("*") if p.is_file()}
                results.append((run.returncode, stdout, files))
            python = results[0]
            codes.add(python[0])
            print(f"run {template}: exit {' / '.join(str(r[0]) for r in results)}, {len(python[2])} files", flush=True)
            for name, rust in zip(("rust", "forwarded"), results[1:]):
                if python == rust:
                    continue
                failed += 1
                print(f"MISMATCH {template} ({name})\n  python: {python[1][:3000]!r}\n  rust:   {rust[1][:3000]!r}")
                for name in sorted(python[2].keys() | rust[2].keys()):
                    if python[2].get(name) != rust[2].get(name):
                        print(f"  {name}\n    python: {python[2].get(name, 'no file')[:6000]}\n    rust:   {rust[2].get(name, 'no file')[:6000]}")
        print(f"compare-cli: {len(cases)} preset command lines, {failed} mismatch(es), exit codes {sorted(codes)}")
        # 3 needs an older Windows.
        assert codes == {0, 1, 2, 4, 5}, codes
        failed += compare_engine(pfx, app)
    finally:
        shutil.rmtree(app, ignore_errors=True)
    return failed


# Runs until it is ended.
ENGINE_MODULE = """module_id: m93_engine
category: DIAGNOSTICS
actions:
  - {id: t_wait, label_sk: \u010cakaj, label_en: Wait, risk: SAFE, command: "Write-Output 'going'; Start-Sleep 600", cleanup_command: "Start-Sleep 4"}
  - {id: t_slow, label_sk: Pomaly, label_en: Slow, risk: SAFE, hard_cap_sec: 25, command: "Write-Output 'going'; Start-Sleep 600", cleanup_command: "Start-Sleep 4"}
  - {id: t_tick, label_sk: Tik, label_en: Tick, risk: SAFE, command: "Write-Output 'going'; while (1) { Start-Sleep 1; Write-Output 'tick' }"}
"""


class Engine:
    """`pfx engine` from App\\ without --root; its working folder is System32, as the app starts it."""

    def __init__(self, folder: Path, pfx: Path):
        (folder / "App").mkdir(exist_ok=True)
        exe = folder / "App" / "pfx.exe"
        shutil.copy(pfx, exe)
        self.state, self.seq = folder / "engine-state", 0
        self.process = subprocess.Popen([str(exe), "engine", "--state-dir", str(self.state)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        cwd=Path(os.environ["SystemRoot"]) / "System32")
        # A reply that never comes must not hang the job.
        self.guard = threading.Timer(300, self.process.kill)
        self.guard.start()
        self.hello = self.read()

    def read(self) -> dict:
        return json.loads(self.process.stdout.readline().decode("ascii"))

    def send(self, kind: str, **fields) -> int:
        self.seq += 1
        self.process.stdin.write(json.dumps({"type": kind, "seq": self.seq, **fields}).encode() + b"\n")
        self.process.stdin.flush()
        return self.seq

    def replies(self, seq: int) -> list[dict]:
        """Up to the last reply to `seq`."""
        found = []
        while not found or found[-1]["type"] not in ("result", "error"):
            reply = self.read()
            assert reply["seq"] == seq, reply
            found.append(reply)
        return found

    def ask(self, kind: str, **fields) -> list[dict]:
        return self.replies(self.send(kind, **fields))

    def log(self, run_id: str) -> list[dict]:
        path = self.state / "Logs" / f"{run_id}.jsonl"
        assert check_audit(path) == 0
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def close(self) -> list[dict]:
        self.process.stdin.close()
        rest = [json.loads(line) for line in self.process.stdout]
        code = self.process.wait(60)
        self.guard.cancel()
        assert code == 0, code
        return rest


def compare_engine(pfx: Path, app: Path) -> int:
    """Every made-up action through `pfx engine` and through Python's executor: same lines, records,
    exit code, state and undo steps. Then the refusals, Cancel and the end of its input."""
    for broken in (app / "Modules").glob("m92_broken*"):
        shutil.rmtree(broken)
    (app / "Modules" / "m93_engine").mkdir()
    (app / "Modules" / "m93_engine" / "actions.yaml").write_text(ENGINE_MODULE, encoding="utf-8")
    modules, errors = load_all_modules(app / "Modules")
    actions = {a.id: a for m in modules for a in m.actions}
    engine = Engine(app, pfx)
    assert not errors and engine.hello["errors"] == [], (errors, engine.hello)
    assert engine.hello["type"] == "hello" and engine.hello["protocol"] == 1, engine.hello
    failed, runs = 0, 0
    for action_id in [*_ALL, "t_problem"]:
        action = actions[action_id]
        item_ids = ["b2", "a1"] if action.items_command else None
        for kind in ("preview", "run"):
            dry_run = kind == "preview"
            prepared = action_service.prepare_plan(
                action, dry_run=dry_run, state_dir=app / "python-state", run_id="R", target_user=None, item_ids=item_ids)
            run, lines = executor.PlanRun(prepared.plan, check_plan=action_service.check_plan(action, dry_run=dry_run, target_user=None)), []
            code = run.run(lines.append)
            undone = action_service.UndoOutcome()
            if not dry_run and not run.skipped_applied:
                undone = action_service.undo_outcome(action, code, language="sk", item_ids=item_ids, payloads=run.pfjson)
            python = {
                "exit_code": code, "output": run.captured_output, "pfjson": run.pfjson, "check_state": run.check_state,
                "already_applied": run.skipped_applied, "undo_steps": undone.steps, "irreversible": undone.irreversible,
                "recorded": True, "lines": lines, "findings": pfjson.findings(run.pfjson),
            }
            fields = {"items": item_ids} if item_ids else {}
            accepted = {
                "SAFE": {}, "DESTRUCTIVE": {"accept_risk": "DESTRUCTIVE", "restore_point": "declined_confirmed", "hive_backup": "declined"},
            }.get(action.risk.value, {"accept_risk": "MODERATE", "restore_point": "declined", "hive_backup": "declined"})
            if not dry_run:
                fields |= {"language": "sk"} | accepted
            started, *told, result = engine.ask(kind, action=action_id, **fields)
            rust = {k: v for k, v in result.items() if k not in ("type", "seq", "run_id")}
            rust["lines"] = [r["text"] for r in told if r["type"] == "line"]
            rust["findings"] = [r["finding"] for r in told if r["type"] == "finding"]
            runs += 1
            if python != rust or started["type"] != "started" or started["run_id"] != result.get("run_id"):
                failed += 1
                print(f"MISMATCH engine {kind} {action_id}\n  python: {python}\n  rust:   {started} {rust}")
                continue
            log = engine.log(result["run_id"])
            assert [e["action_id"] for e in log] == ([] if dry_run else ["action_started"]) + [action_id], log
            assert {e["engine_run"] for e in log} == {result["run_id"]}, log
            assert dry_run or log[0]["warning_text"] == ", ".join(" ".join(field) for field in accepted.items()), log
            undo_file = engine.state / "Backups" / result["run_id"] / "undo.ps1"
            assert undo_file.exists() == bool(undone.steps or undone.irreversible), undo_file
    # The m18 backup actions find the stick by this, whatever the working folder is.
    assert "PORTABLEFIX_ROOT" not in os.environ, "pfx would only inherit it"
    root = engine.ask("run", action="t_root", language="en")[-1]
    assert [os.path.normcase(line) for line in root["output"]] == [os.path.normcase(app)], (root, app)
    checked = engine.ask("check", action="t_change")[-1]
    assert (checked["check_state"], checked["output"]) == ("NOT_APPLIED", ["NOT_APPLIED"]), checked
    listed = engine.ask("items", action="t_pick")[-1]
    assert listed["items"] == [i.id for i in items_mod.parse_items(listed["output"])] == ["a1", "b2"], listed

    # Refused: nothing runs and nothing is recorded.
    before = sorted(engine.state.rglob("*"))
    for code, kind, fields in [
        ("refused", "run", {"action": "t_change"}), ("refused", "run", {"action": "t_wipe", "accept_risk": "MODERATE"}),
        ("refused", "run", {"action": "t_offline", "accept_risk": "DESTRUCTIVE", "restore_point": "done"}), ("refused", "run", {"action": "t_read", "items": ["a1"]}),
        ("refused", "run", {"action": "t_pick", "accept_risk": "MODERATE", "restore_point": "done"}), ("refused", "check", {"action": "t_read"}),
        ("refused", "run", {"action": "t_pick", "accept_risk": "MODERATE", "restore_point": "done", "items": ["gone"]}),
        ("refused", "run", {"action": "t_pick", "accept_risk": "MODERATE", "items": ["a1'; calc"], "restore_point": "done"}),
        ("refused", "run", {"action": "t_change", "accept_risk": "MODERATE"}),
        ("refused", "run", {"action": "t_wipe", "accept_risk": "DESTRUCTIVE", "restore_point": "declined", "hive_backup": "done"}),
        ("refused", "run", {"action": "t_wipe", "accept_risk": "DESTRUCTIVE"}),
        ("refused", "run", {"action": "t_wipe", "accept_risk": "MODERATE", "restore_point": "declined_confirmed", "hive_backup": "declined"}),
        ("refused", "run", {"action": "t_offline", "accept_risk": "DESTRUCTIVE", "restore_point": "declined_confirmed", "hive_backup": "declined"}),
        ("unknown_action", "run", {"action": "no_such"}),
    ]:
        reply = engine.ask(kind, **fields)[-1]
        assert (reply["type"], reply.get("code")) == ("error", code), (kind, fields, reply)
    [bad] = engine.ask("run", action="t_read", command="calc")
    assert bad["code"] == "bad_request", bad
    assert sorted(engine.state.rglob("*")) == before, "a refused request left a file"

    def start_waiting(action_id="t_wait") -> tuple[int, str]:
        seq = engine.send("run", action=action_id)
        started, going = engine.read(), engine.read()
        assert going["text"] == "going", going
        return seq, started["run_id"]

    seq, run_id = start_waiting()
    assert engine.ask("check", action="t_change")[-1]["code"] == "busy"
    cancel = engine.send("cancel", run_id=run_id)
    last = {}
    while last.keys() != {seq, cancel}:
        reply = engine.read()
        if reply["type"] == "result":
            last[reply["seq"]] = reply
    assert last[seq]["exit_code"] == executor.CANCELLED_EXIT_CODE, last
    # The parent goes away: the run is ended, cleaned up and on record.
    _, run_id = start_waiting()
    rest = engine.close()
    assert [rest[0].get("text"), rest[-2].get("text")] == [
        "[PortableFix] Action cancelled by user.", "[PortableFix] Cleanup after termination finished (exit 0)."], rest
    assert rest[-1]["exit_code"] == executor.CANCELLED_EXIT_CODE, rest
    assert [(e["action_id"], e["exit_code"]) for e in engine.log(run_id)] == [("action_started", None), ("t_wait", -3)]
    # It goes away while the cleanup of a cancelled or timed-out run is at work: that one is finished.
    for action_id, code in (("t_wait", executor.CANCELLED_EXIT_CODE), ("t_slow", executor.TIMEOUT_EXIT_CODE)):
        engine = Engine(app, pfx)
        _, run_id = start_waiting(action_id)
        if action_id == "t_wait":
            engine.send("cancel", run_id=run_id)
        while not engine.read().get("text", "").startswith("[PortableFix] Cleaning up"):
            pass
        rest = [r for r in engine.close() if r["type"] != "result" or "exit_code" in r]
        assert rest[0]["text"] == "[PortableFix] Cleanup after termination finished (exit 0).", rest
        assert rest[-1]["exit_code"] == code, rest
    # Nobody reads the replies any more, stdin is still open: the run is ended. No window can open meanwhile.
    engine = Engine(app, pfx)
    _, run_id = start_waiting("t_tick")
    engine.process.stdout.close()
    until = time.monotonic() + 60
    while len(engine.log(run_id)) < 2 and time.monotonic() < until:
        time.sleep(1)
    assert [e["exit_code"] for e in engine.log(run_id)] == [None, executor.CANCELLED_EXIT_CODE]
    assert update_swap.mutex_present(WINDOW_MUTEX)
    engine.process.stdin.close()
    assert engine.process.wait(60) == 0
    engine.guard.cancel()
    assert not update_swap.mutex_present(WINDOW_MUTEX)
    # During an update it does not start; beside its parent's window it does.
    for mutex, code in ((UPDATE_MUTEX, 1), (WINDOW_MUTEX, 0)):
        handle, _ = update_swap.create_mutex(mutex)
        try:
            done = subprocess.run([str(app / "App" / "pfx.exe"), "engine"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60)
        finally:
            update_swap.close_handle(handle)
        assert (done.returncode, bool(done.stdout)) == (code, code == 0), (mutex, done)

    # The same catalog in a folder anyone can write, without a signed manifest: the folder above App\\ is
    # found, and nothing of it is trusted.
    with tempfile.TemporaryDirectory(prefix="pf-engine-") as folder:
        shutil.copytree(app / "Modules", Path(folder) / "Modules")
        engine = Engine(Path(folder), pfx)
        assert engine.hello["errors"], engine.hello
        assert engine.ask("preview", action="t_read")[-1]["code"] == "unknown_action"
        assert engine.close() == []
    refused = subprocess.run([str(pfx.resolve()), "engine", "--root", str(app), "--unverified"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    assert (refused.returncode, refused.stdout) == (1, b""), refused
    print(f"compare-cli: {runs} runs through pfx engine, {failed} mismatch(es)")
    return failed


def state_copy(state: Path, pc: str) -> None:
    """The fixture state folder with another computer name, so that no --yes case can match real data."""
    shutil.rmtree(state, ignore_errors=True)
    shutil.copytree(ROOT / "tests" / "fixtures" / "state_1x" / "current", state)
    for path in [p for p in state.rglob("*") if p.is_file()]:
        path.write_bytes(path.read_bytes().replace(b"DIELNA-PC01", pc.encode()))
        path.rename(path.with_name(path.name.replace("DIELNA-PC01", pc)))


def compare_state_cli(pfx: Path, forwarded: list[list[str]]) -> int:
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
            for cmd in ([sys.executable, str(ROOT / "main.py")], [str(pfx.resolve()), "--root", str(ROOT), "--unverified"], *forwarded):
                state_copy(state, pc)
                run = subprocess.run([*cmd, *args], stdout=subprocess.PIPE, cwd=ROOT, timeout=120)
                left = {str(p.relative_to(state)): p.read_bytes() if p.is_file() else None for p in state.rglob("*")}
                results.append((run.returncode, run.stdout, left))
            update_swap.close_handle(handle)
            python = results[0]
            for name, rust in zip(("rust", "forwarded"), results[1:]):
                if python == rust:
                    continue
                failed += 1
                print(f"MISMATCH {template} ({mutex}, {name}): exit {python[0]} / {rust[0]}")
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
    with forwarding_checkout(pfx) as forwarded:
        failed = compare_line_cli(pfx, forwarded) + compare_state_cli(pfx, forwarded)
    return 1 if failed + compare_run_cli(pfx) else 0


def compare_line_cli(pfx: Path, forwarded: list[list[str]]) -> int:
    failed = 0
    for args, mutex in CLI_CASES:
        handle = 0
        if mutex:
            handle, error = update_swap.create_mutex(mutex)
            if not handle:
                raise OSError(f"could not create {mutex}: {error}")
        try:
            python, *others = (
                subprocess.run([*cmd, *args], stdout=subprocess.PIPE, cwd=ROOT, timeout=120)
                for cmd in ([sys.executable, str(ROOT / "main.py")], [str(pfx.resolve()), "--root", str(ROOT), "--unverified"], *forwarded)
            )
        finally:
            update_swap.close_handle(handle)
        for name, rust in zip(("rust", "forwarded"), others):
            if (python.returncode, python.stdout) == (rust.returncode, rust.stdout):
                continue
            failed += 1
            print(f"MISMATCH {args} ({mutex}, {name}): exit {python.returncode} / {rust.returncode}")
            for who, run in (("python", python), (name, rust)):
                print(f"  {who}: {run.stdout[:600]!r}")
    print(f"compare-cli: {len(CLI_CASES)} command lines through {2 + len(forwarded)} programs, {failed} mismatch(es)")
    return failed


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
    if len(argv) != 3 or argv[1] not in ("oracle", "live", "safe-live", "check-audit", "cli-args", "compare-cli"):
        print(__doc__)
        return 2
    out = Path(argv[2])
    if argv[1] == "check-audit":
        return check_audit(out)
    if argv[1] == "compare-cli":
        return compare_cli(out)
    if argv[1] == "cli-args":
        out.write_text(json.dumps(cli_args()), encoding="utf-8")
        return 0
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

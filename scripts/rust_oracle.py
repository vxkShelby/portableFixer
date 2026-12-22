"""The Python side of the Rust differential test (rust/README.md). Not shipped.

    rust_oracle.py resources <out.json>   PowerShell texts the Rust crate embeds
    rust_oracle.py oracle <out.json>      catalog, symptoms and plans to compare

`resources` writes the constant PowerShell fragments (ps_helpers, backup_acl,
the ops engine) once, so the Rust side embeds the very same text instead of a
hand-typed copy; CI regenerates it and fails when the committed copy is stale.

`oracle` dumps what the Python engine builds - every module and action as
loaded, the symptom table, and the execution plan of every action in every
mode that applies - for `cargo test` (rust/pfx-core/tests/differential.rs) to
compare string by string. Windows only: the plans contain paths, which
pathlib joins with the OS separator.
"""
import json
import sys
import tempfile
import types
from pathlib import Path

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

from portablefix import action_service, backup_acl, executor, ops, paths, ps_helpers, symptoms  # noqa: E402
from portablefix.module_engine import load_all_modules  # noqa: E402
from portablefix.target_user import TargetUser  # noqa: E402

TARGET_USER = TargetUser(
    status="DIFFERENT", process_sid="S-1-5-21-1-2-3-500", target_sid="S-1-5-21-1111111111-2222222222-3333333333-1001",
    target_user="PC\\client", admin_protection=True, profile="C:\\Users\\D\u2019Arcy $x",
)
TEMP_PROTECT = r"C:\Users\tech\AppData\Local\Temp\PortableFix-stick"
ITEM_IDS = ["Item.One", "{GUID-2}", "Item.One"]


def resources() -> dict:
    return {
        "helpers": [[name, body] for name, body in ps_helpers.HELPERS.items()],
        "harden_ps": backup_acl.HARDEN_PS,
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
        },
        "plans": plan_cases(modules, state_dir),
        "ops_synthetic": synthetic,
        "ps_str": [[s, ops.ps_str(s)] for s in PS_STR_SAMPLES],
        "helpers_for": [[s, ps_helpers.helpers_for(s)] for s in HELPER_SAMPLES],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("resources", "oracle"):
        print(__doc__)
        return 2
    out = Path(argv[2])
    if argv[1] == "resources":
        data = resources()
    else:
        if sys.platform != "win32":
            print("rust_oracle.py oracle: Windows only (the plans hold Windows paths)")
            return 2
        # A fresh folder for the items files prepare_plan writes: a file left
        # from an earlier run would get the next one a "-2" name.
        with tempfile.TemporaryDirectory(prefix="pf-oracle-") as state_dir:
            data = oracle(Path(state_dir))
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

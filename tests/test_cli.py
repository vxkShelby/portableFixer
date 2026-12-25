"""Research G21: the headless run - presets, the risk gate, per-item ids,
restore point, the same audit/undo/report files as the window, exit codes.
The catalog is a tiny fake one; its commands run in the real powershell.exe."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from portablefix import cli, hive_backup, preflight
from portablefix.report import read_audit_entries
from portablefix.target_user import TargetUser

CATALOG = """module_id: m99_cli
category: REPAIR
actions:
  - id: cli_read
    label_sk: Čítaj
    label_en: Read
    risk: SAFE
    command: "Write-Output 'read ok'"
  - id: cli_change
    label_sk: Zmeň
    label_en: Change
    risk: MODERATE
    command: "Write-Output 'changed'"
    undo_command: "Write-Output 'undone'"
  - id: cli_wipe
    label_sk: Zmaž
    label_en: Wipe
    risk: DESTRUCTIVE
    command: "Write-Output 'wiped'"
  - id: cli_fail
    label_sk: Zlyhá
    label_en: Fails
    risk: SAFE
    command: "Write-Output 'nope'; exit 7"
  - id: cli_pick
    label_sk: Vyber
    label_en: Pick
    risk: MODERATE
    items_command: "Write-Output '{\\"id\\": \\"a1\\"}'; Write-Output '{\\"id\\": \\"b2\\"}'"
    command: "foreach ($i in $__pfItems) { Write-Output ('did ' + $i); Write-Output ('PFJSON:{\\"undo\\": {\\"id\\": \\"' + $i + '\\"}}') }"
    undo_command: "Write-Output ('undo ' + $__pfItem)"
  - id: cli_diag_problem
    label_sk: Diagnostika
    label_en: Diagnostic
    risk: SAFE
    command: "Write-Output 'PFJSON:{\\"findings\\": [{\\"id\\": \\"disk.health\\", \\"severity\\": \\"attention\\", \\"area\\": \\"disk\\", \\"msg_sk\\": \\"x\\", \\"msg_en\\": \\"Disk warning\\"}]}'"
  - id: cli_restart_first
    label_sk: Reštart potom
    label_en: Restart after
    risk: REQUIRES_REBOOT
    restart_before_next: true
    command: "Write-Output 'pending'"
"""


@pytest.fixture
def app(tmp_path):
    assets = tmp_path / "app"
    (assets / "Modules" / "m99_cli").mkdir(parents=True)
    (assets / "Modules" / "m99_cli" / "actions.yaml").write_text(CATALOG, encoding="utf-8")
    return assets


def _deps(lines, **overrides):
    rp_calls = []
    rp_result = overrides.pop("rp_result", (True, ""))

    def restore_point(description):
        rp_calls.append(description)
        return rp_result

    hive_calls = []
    hive_ok = overrides.pop("hive_ok", True)

    def save_hives(dest):
        # Never the real reg.exe in a test.
        hive_calls.append(Path(dest))
        return hive_backup.HiveBackupResult(hive_ok, "" if hive_ok else "access denied", Path(dest))

    deps = cli.Deps(
        unsupported_os=lambda: False, running_from_temp=lambda app_dir: False, is_admin=lambda: True,
        target_user=TargetUser, probes=lambda: preflight.Probes(),
        create_restore_point=restore_point, save_hives=save_hives,
        take_snapshot=lambda checks=None: {"checks": checks or {}}, out=lines.append,
    )
    for key, value in overrides.items():
        setattr(deps, key, value)
    deps.rp_calls = rp_calls
    deps.hive_calls = hive_calls
    return deps


def _preset(tmp_path, actions, items=None) -> str:
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"name": "t", "actions": actions, "items": items or {}}), encoding="utf-8")
    return str(path)


def _run(app, tmp_path, *args, deps=None):
    lines = []
    deps = deps or _deps(lines)
    lines = deps.out.__self__ if deps.out is not None else lines
    code = cli.run(["PortableFix.exe", *args, "--out", str(tmp_path / "out")], assets_dir=app, deps=deps)
    return code, lines, deps


def _run_id(lines) -> str:
    return next(line for line in lines if ", run " in line).rsplit(" ", 1)[1]


def test_wants_cli_only_for_the_headless_switches():
    assert cli.wants_cli(["x.exe", "--preset", "quick_clean"])
    assert cli.wants_cli(["x.exe", "--preset=a.json"])
    assert cli.wants_cli(["x.exe", "--export-preset", "a", "b.json"])
    assert cli.wants_cli(["x.exe", "--list-actions"]) and cli.wants_cli(["x.exe", "--symptom", "nejde internet"])
    assert not cli.wants_cli(["x.exe", "--post-update"])
    assert not cli.wants_cli(["x.exe"])
    # --help used to open the window.
    assert cli.wants_cli(["x.exe", "--help"]) and cli.wants_cli(["x.exe", "-h"])


def test_help_prints_the_usage_and_exits_0(monkeypatch):
    import io

    stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1250")
    monkeypatch.setattr(sys, "stdout", stdout)
    assert cli.run(["x.exe", "--help"]) == cli.EXIT_OK
    stdout.flush()
    text = stdout.buffer.getvalue().decode("utf-8")
    assert "--preset" in text and "--language" in text and "start /wait" in text
    # Redirected output is UTF-8 with replacement, never a dropped line.
    assert stdout.encoding == "utf-8" and stdout.errors == "replace"
    cli.say("→ ok")
    stdout.flush()
    assert "→ ok" in stdout.buffer.getvalue().decode("utf-8")


def test_dry_run_is_the_default_and_writes_audit_and_report(app, tmp_path):
    code, lines, deps = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_read", "cli_wipe"]), "--job-client", "Acme")
    assert code == cli.EXIT_OK, lines
    assert any("DRY-RUN" in line for line in lines)
    run_id = _run_id(lines)
    entries = [e for e in read_audit_entries(tmp_path / "out", run_id) if e["module_id"] != "_system"]
    assert [(e["action_id"], e["dry_run"]) for e in entries] == [("cli_read", True), ("cli_wipe", True)]
    assert deps.rp_calls == []
    report = json.loads(next((tmp_path / "out" / "Reports").glob("*.json")).read_text(encoding="utf-8"))
    assert report["job"]["client"] == "Acme"


def test_live_refuses_actions_above_the_accepted_risk_before_running_anything(app, tmp_path):
    preset = _preset(tmp_path, ["cli_read", "cli_change", "cli_wipe"])
    code, lines, _ = _run(app, tmp_path, "--preset", preset, "--live")
    assert code == cli.EXIT_ERROR
    assert any("cli_change [MODERATE]" in line and "cli_wipe [DESTRUCTIVE]" in line for line in lines)
    assert not (tmp_path / "out" / "Logs").exists()
    code, lines, _ = _run(app, tmp_path, "--preset", preset, "--live", "--accept-risk", "MODERATE")
    assert code == cli.EXIT_ERROR and any("cli_wipe [DESTRUCTIVE]" in line for line in lines)


def test_live_run_makes_a_restore_point_and_writes_undo(app, tmp_path):
    code, lines, deps = _run(
        app, tmp_path, "--preset", _preset(tmp_path, ["cli_read", "cli_change"]), "--live", "--accept-risk", "MODERATE",
    )
    assert code == cli.EXIT_OK, lines
    assert len(deps.rp_calls) == 1
    run_id = _run_id(lines)
    undo = (tmp_path / "out" / "Backups" / run_id / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "Write-Output 'undone'" in undo
    system = [e["action_id"] for e in read_audit_entries(tmp_path / "out", run_id) if e["module_id"] == "_system"]
    assert "preflight" in system and "restore_point" in system


def test_failed_restore_point_skips_the_guarded_actions_with_a_warning(app, tmp_path):
    lines = []
    deps = _deps(lines, rp_result=(False, "VSS off"))
    code, _, _ = _run(
        app, tmp_path, "--preset", _preset(tmp_path, ["cli_change", "cli_read"]), "--live", "--accept-risk", "MODERATE",
        deps=deps,
    )
    assert code == cli.EXIT_WARNING, lines
    ran = [e["action_id"] for e in read_audit_entries(tmp_path / "out", _run_id(lines)) if e["module_id"] != "_system"]
    assert ran == ["cli_read"]


def test_live_destructive_run_saves_the_hives_first_and_undo_names_them(app, tmp_path):
    # Research G24: what the window's review screen offers, taken unattended.
    code, lines, deps = _run(
        app, tmp_path, "--preset", _preset(tmp_path, ["cli_read", "cli_wipe", "cli_wipe"]), "--live",
        "--accept-risk", "DESTRUCTIVE",
    )
    assert code == cli.EXIT_OK, lines
    assert len(deps.hive_calls) == 1 and len(deps.rp_calls) == 1
    run_id = _run_id(lines)
    order = [e["action_id"] for e in read_audit_entries(tmp_path / "out", run_id)]
    assert order.index("restore_point") < order.index("hive_backup") < order.index("cli_wipe")
    assert order.index("cli_read") < order.index("hive_backup")
    undo = (tmp_path / "out" / "Backups" / run_id / "undo.ps1").read_text(encoding="utf-8-sig")
    assert str(deps.hive_calls[0]) in undo


def test_dry_run_and_non_destructive_runs_take_no_hive_backup(app, tmp_path):
    _, _, deps = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_wipe"]))
    assert deps.hive_calls == []
    _, _, deps = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_change"]), "--live", "--accept-risk", "MODERATE")
    assert deps.hive_calls == []


def test_failed_hive_backup_skips_only_the_destructive_actions(app, tmp_path):
    lines = []
    code, _, _ = _run(
        app, tmp_path, "--preset", _preset(tmp_path, ["cli_wipe", "cli_change"]), "--live",
        "--accept-risk", "DESTRUCTIVE", deps=_deps(lines, hive_ok=False),
    )
    assert code == cli.EXIT_WARNING, lines
    entries = read_audit_entries(tmp_path / "out", _run_id(lines))
    assert [e["action_id"] for e in entries if e["module_id"] != "_system"] == ["cli_change"]
    decision = next(e for e in entries if e["action_id"] == "hive_backup_decision")
    assert decision["decision"] == "skip"


def test_a_failed_action_is_exit_1_and_the_rest_still_runs(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_fail", "cli_read"]), "--live")
    assert code == cli.EXIT_ERROR
    assert any("cli_fail: FAILED (exit 7)" in line for line in lines)
    assert any("cli_read: OK" in line for line in lines)


def test_per_item_action_gets_only_the_preset_ids_still_listed(app, tmp_path):
    preset = _preset(tmp_path, ["cli_pick"], items={"cli_pick": ["b2", "zz9"]})
    code, lines, _ = _run(app, tmp_path, "--preset", preset, "--live", "--accept-risk", "MODERATE")
    assert code == cli.EXIT_WARNING, lines  # zz9 is not listed any more
    assert "did b2" in lines and "did a1" not in lines
    run_id = _run_id(lines)
    entry = next(e for e in read_audit_entries(tmp_path / "out", run_id) if e["action_id"] == "cli_pick")
    assert entry["items"] == ["b2"]
    undo = (tmp_path / "out" / "Backups" / run_id / "undo.ps1").read_text(encoding="utf-8-sig")
    assert "$__pfItem = 'b2'" in undo and "'a1'" not in undo


def test_a_problem_finding_is_a_warning_exit(app, tmp_path):
    # Research G02: an RMM that ran a diagnostic preset hears about problems.
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_diag_problem"]), "--live")
    assert code == cli.EXIT_WARNING, lines
    assert "[PortableFix] Finding disk.health: attention - Disk warning" in lines


def test_per_item_action_without_ids_in_the_preset_is_skipped(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_pick", "cli_read"]))
    assert code == cli.EXIT_WARNING
    assert any("picks no items" in line for line in lines)


def test_preset_file_refuses_injected_item_ids(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_pick"], items={"cli_pick": ["a;rm"]}))
    assert code == cli.EXIT_ERROR and any("invalid item id" in line for line in lines)


def test_restart_before_next_stops_the_run_with_exit_4(app, tmp_path):
    code, lines, _ = _run(
        app, tmp_path, "--preset", _preset(tmp_path, ["cli_restart_first", "cli_read"]), "--live",
        "--accept-risk", "MODERATE",
    )
    assert code == cli.EXIT_REBOOT_PENDING, lines
    assert not any("cli_read: OK" in line for line in lines)


@pytest.mark.parametrize("probes,expected", [
    # A non-SAFE REPAIR action is servicing: a half-applied update blocks it.
    (lambda: preflight.Probes(pending_reboot=lambda: [preflight.REBOOT_CBS]), cli.EXIT_REBOOT_PENDING),
    (lambda: preflight.Probes(is_admin=lambda: False), cli.EXIT_ERROR),
])
def test_preflight_blockers_refuse_the_live_run(app, tmp_path, probes, expected):
    lines = []
    code, _, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_change"]), "--live", "--accept-risk",
                      "MODERATE", deps=_deps(lines, probes=probes))
    assert code == expected and any("Pre-flight blocker" in line for line in lines), lines
    assert not any("changed" == line for line in lines)


def test_os_and_temp_guards(app, tmp_path):
    lines = []
    assert cli.run(["x", "--preset", "quick_clean"], assets_dir=app,
                   deps=_deps(lines, unsupported_os=lambda: True)) == cli.EXIT_UNSUPPORTED_OS
    assert cli.run(["x", "--preset", "quick_clean"], assets_dir=app,
                   deps=_deps(lines, running_from_temp=lambda d: True)) == cli.EXIT_FROM_TEMP


def test_bad_arguments_and_unknown_presets_are_exit_1(app, tmp_path):
    assert _run(app, tmp_path, "--preset", "no_such_preset")[0] == cli.EXIT_ERROR
    assert _run(app, tmp_path, "--preset", _preset(tmp_path, ["not_in_catalog"]))[0] == cli.EXIT_ERROR
    assert _run(app, tmp_path, "--preset", "x", "--accept-risk", "YOLO")[0] == cli.EXIT_ERROR


def test_export_then_import_a_builtin_preset(app, tmp_path):
    dest = tmp_path / "quick.json"
    code, lines, _ = _run(app, tmp_path, "--export-preset", "quick_clean", str(dest))
    assert code == cli.EXIT_OK, lines
    data = json.loads(dest.read_text(encoding="utf-8"))
    assert data["name"] == "quick_clean" and "user_temp" in data["actions"]
    preset = cli.load_preset(str(dest), cli.Settings())
    assert preset.action_ids == data["actions"]


def test_real_catalog_presets_resolve():
    # Every built-in preset names actions the shipped catalog has.
    from portablefix.module_engine import load_all_modules
    from portablefix.settings import PRESETS

    modules, _ = load_all_modules(Path(__file__).resolve().parent.parent / "Modules")
    known = {a.id for m in modules for a in m.actions}
    for name, ids in PRESETS.items():
        assert set(ids) <= known, name


def test_an_internal_error_is_exit_1_and_written_to_crash_log(app, tmp_path, monkeypatch):
    # cli.run caught only CliError/OSError: anything else reached the
    # windowed bootloader's error box, which an unattended run waits on.
    from portablefix.diagnostics import crash_log_path

    def broken(*args, **kwargs):
        raise TypeError("previous report is not a dict")

    monkeypatch.setattr(cli.report, "generate_report", broken)
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_read"]))
    assert code == cli.EXIT_ERROR
    assert any("internal error" in line and "TypeError" in line for line in lines), lines
    assert "TypeError: previous report is not a dict" in crash_log_path(tmp_path / "out").read_text(encoding="utf-8")


def test_load_preset_resolves_a_technician_preset_and_dedupes_ids(tmp_path):
    settings = cli.Settings(custom_presets={"mine": ["a", "b"]})
    assert cli.load_preset("mine", settings).action_ids == ["a", "b"]
    path = tmp_path / "dup.json"
    path.write_text(json.dumps({"actions": ["x", "y", "x"]}), encoding="utf-8")
    preset = cli.load_preset(str(path), settings)
    assert preset.action_ids == ["x", "y"] and preset.name == "dup"


@pytest.mark.parametrize("content", [
    "{not json",
    "[1, 2]",
    json.dumps({"actions": "user_temp"}),
    json.dumps({"actions": [1, 2]}),
    json.dumps({"actions": ["x"] * 2 + [str(i) for i in range(501)]}),
    json.dumps({"actions": ["x"], "items": ["a"]}),
])
def test_load_preset_refuses_a_malformed_preset_file(tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(cli.CliError):
        cli.load_preset(str(path), cli.Settings())


def test_load_preset_missing_json_file_and_unknown_name_list_the_known_ones(tmp_path):
    with pytest.raises(cli.CliError, match="cannot read preset file"):
        cli.load_preset(str(tmp_path / "nope.json"), cli.Settings())
    with pytest.raises(cli.CliError, match="quick_clean"):
        cli.load_preset("nope", cli.Settings())


def test_a_file_named_like_a_preset_does_not_replace_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("quick_clean", "mine", "other"):
        (tmp_path / name).write_text(json.dumps({"actions": ["planted"]}), encoding="utf-8")
    settings = cli.Settings(custom_presets={"mine": ["a"]})
    assert cli.load_preset("quick_clean", settings).action_ids == list(cli.PRESETS["quick_clean"])
    assert cli.load_preset("mine", settings).action_ids == ["a"]
    with pytest.raises(cli.CliError, match="unknown preset"):
        cli.load_preset("other", settings)
    assert cli.load_preset("./other", settings).action_ids == ["planted"]


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_nothing_more_changes_the_system_once_undo_cannot_be_written(app, tmp_path, monkeypatch, error):
    real, writes = cli.undo.create_undo_script, []

    def fails_from(number):
        def write(*args, **kwargs):
            writes.append(1)
            if len(writes) >= number:
                raise error("not written")
            return real(*args, **kwargs)
        return write

    # Before the first change; the undo step of the first change; the registry backup's note.
    for number, preset, expected in (
        (1, ["cli_change", "cli_read", "cli_wipe"], ["cli_read"]),
        (2, ["cli_change", "cli_wipe", "cli_read"], ["cli_change", "cli_read"]),
        (2, ["cli_wipe", "cli_change", "cli_read"], ["cli_read"]),
    ):
        writes.clear()
        monkeypatch.setattr(cli.undo, "create_undo_script", fails_from(number))
        code, lines, deps = _run(app, tmp_path, "--preset", _preset(tmp_path, preset), "--live", "--accept-risk", "DESTRUCTIVE")
        entries = read_audit_entries(tmp_path / "out", _run_id(lines))
        assert code == cli.EXIT_ERROR
        assert [e["action_id"] for e in entries if e["module_id"] != "_system"] == expected, lines
        assert [e["decision"] for e in entries if e["action_id"] == "undo_decision"] == ["skip"]
        assert len(deps.rp_calls) == (number > 1)


def test_a_live_run_without_an_audit_log_does_not_start(app, tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(cli, "append_entry", fail)
    monkeypatch.setattr(cli._Run, "run_action", lambda *args: pytest.fail("an action ran"))
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_read"]), "--live")
    assert code == cli.EXIT_ERROR
    assert "[PortableFix] Refused by the pre-flight check - nothing was run." in lines


def test_wants_cli_ignores_switches_that_do_not_start_a_headless_run():
    # --live and --out only modify a run; alone they leave the window to open. argv[0] is never a switch.
    assert not cli.wants_cli(["x.exe", "--live", "--out", "d"])
    assert not cli.wants_cli(["--preset"])
    assert not cli.wants_cli(["x.exe", "--presets"])


def test_the_parser_refuses_an_unknown_switch_as_a_cli_error():
    with pytest.raises(cli.CliError):
        cli.build_parser().parse_args(["--no-such-switch"])


def test_out_dir_does_not_replace_the_apps_own_settings(app, tmp_path):
    # K7: a saved preset (and redaction, branding) lives in the app's Data
    # folder; --out only moves Reports, Logs and Backups.
    from portablefix.settings import Settings, save_settings

    save_settings(app, Settings(custom_presets={"shop": ["cli_read"]}))
    code, lines, _ = _run(app, tmp_path, "--preset", "shop")
    assert code == cli.EXIT_OK, lines
    assert list((tmp_path / "out" / "Reports").glob("*.html"))


def test_an_already_applied_reboot_action_is_not_a_pending_restart(app, tmp_path, monkeypatch):
    # K11: skipped as already applied, nothing changed - no exit 4.
    def skipped(self, emit=lambda line: None):
        self.skipped_applied = True
        return 0

    monkeypatch.setattr(cli.PlanRun, "run", skipped)
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_restart_first", "cli_read"]), "--live",
                          "--accept-risk", "MODERATE")
    assert code == cli.EXIT_OK, lines


def test_ctrl_c_cancels_the_running_action(app, tmp_path, monkeypatch):
    # K11: an interrupted CLI must not leave its PowerShell child running.
    cancelled = []

    def interrupted(self, emit=lambda line: None):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.PlanRun, "run", interrupted)
    monkeypatch.setattr(cli.PlanRun, "cancel", lambda self: cancelled.append(self))
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_change"]), "--live",
                          "--accept-risk", "MODERATE")
    assert code == cli.EXIT_ERROR and len(cancelled) == 1 and lines[-1] == "[PortableFix] Interrupted."


# --- the script interface: --list-actions, --symptom, --json -------------------

REPO_MODULES = Path(__file__).resolve().parent.parent / "Modules"


@pytest.fixture
def real_app(tmp_path):
    shutil.copytree(REPO_MODULES, tmp_path / "real" / "Modules")
    return tmp_path / "real"


def test_list_actions_json_is_one_object_with_every_action_id(real_app, tmp_path):
    from portablefix.module_engine import load_all_modules

    code, lines, _ = _run(real_app, tmp_path, "--list-actions", "--json", "--language", "en")
    assert code == cli.EXIT_OK and len(lines) == 1
    assert lines[0].isascii()
    data = json.loads(lines[0])
    modules, _ = load_all_modules(REPO_MODULES)
    assert data["exit_code"] == 0
    assert [a["id"] for a in data["actions"]] == [a.id for m in modules for a in m.actions]
    assert next(a for a in data["actions"] if a["id"] == "user_temp")["module"] == "m02_cleanup"


def test_list_actions_text_names_id_risk_module_and_label(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--list-actions", "--language", "en")
    assert code == cli.EXIT_OK
    assert "cli_wipe [DESTRUCTIVE] m99_cli - Wipe" in lines


def test_symptom_prints_the_plan_and_runs_nothing(real_app, tmp_path, monkeypatch):
    monkeypatch.setattr(cli.PlanRun, "run", lambda *a, **k: pytest.fail("a query must not run an action"))
    code, lines, _ = _run(real_app, tmp_path, "--symptom", "0x80073712", "--language", "en")
    assert code == cli.EXIT_OK
    assert lines[0] == "Windows Update fails (windows_update_fails)"
    assert any(line.startswith("  diagnostic: wu_failure_code_triage [SAFE]") for line in lines)
    assert any(line.startswith("  fix: wu_full_reset [") for line in lines)
    code, lines, _ = _run(real_app, tmp_path, "--symptom", "0x80073712", "--json", "--language", "en")
    [found] = json.loads(lines[0])["symptoms"]
    assert code == cli.EXIT_OK
    assert (found["symptom"], found["matched"], found["needs_approval"]) == ("windows_update_fails", ["0x80073712"], True)


@pytest.mark.parametrize("text", ["qwertzuiop", ""])
def test_an_unknown_symptom_is_exit_2(real_app, tmp_path, text):
    code, lines, _ = _run(real_app, tmp_path, "--symptom", text, "--json")
    data = json.loads(lines[0])
    assert code == data["exit_code"] == cli.EXIT_WARNING and data["symptoms"] == []


def test_json_preset_run_reports_results_findings_and_the_report(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--preset", _preset(tmp_path, ["cli_diag_problem", "cli_fail"]), "--live", "--json")
    [line] = lines
    data = json.loads(line)
    assert code == data["exit_code"] == cli.EXIT_ERROR and data["dry_run"] is False
    assert [(r["id"], r["exit_code"]) for r in data["results"]] == [("cli_diag_problem", 0), ("cli_fail", 7)]
    assert [f["id"] for f in data["findings"]] == ["disk.health"]
    assert Path(data["report"]).is_file() and data["run_id"] in data["report"]


def test_json_is_printed_for_a_refused_command_line_too(app, tmp_path):
    code, lines, _ = _run(app, tmp_path, "--preset", "nope", "--json")
    data = json.loads(lines[0])
    assert code == data["exit_code"] == cli.EXIT_ERROR and "unknown preset" in data["messages"][0]


def test_queries_answer_beside_an_open_window_and_everything_else_is_refused(app, tmp_path):
    def beside_window(*args):
        return _run(app, tmp_path, *args,
                    deps=_deps([], refusal="PortableFix is already running.", queries_allowed=True))

    code, lines, _ = beside_window("--list-actions", "--json")
    assert code == cli.EXIT_OK and json.loads(lines[0])["actions"]
    assert beside_window("--symptom", "nejde internet")[0] != cli.EXIT_ERROR
    # A preset run, and a query combined with a switch that is handled first.
    for args in (["--preset", "quick_clean"], ["--list-actions", "--purge-client-data", "--yes"],
                 ["--list-actions", "--export-preset", "quick_clean", str(tmp_path / "q.json")]):
        code, lines, _ = beside_window(*args, "--json")
        data = json.loads(lines[0])
        assert code == data["exit_code"] == cli.EXIT_ERROR, args
        assert data["messages"] == ["[PortableFix] PortableFix is already running."], args
    assert not (tmp_path / "q.json").exists()


def test_an_update_refuses_the_queries_too_as_json_or_text(app, tmp_path):
    busy = "An update is being installed - try again in a minute."
    code, lines, _ = _run(app, tmp_path, "--list-actions", "--json", deps=_deps([], refusal=busy))
    assert code == cli.EXIT_ERROR and json.loads(lines[0]) == {"exit_code": 1, "messages": [f"[PortableFix] {busy}"]}
    code, lines, _ = _run(app, tmp_path, "--symptom", "x", deps=_deps([], refusal=busy))
    assert code == cli.EXIT_ERROR and lines == [f"[PortableFix] {busy}"]

//! `batch.rs` and `batch_resume.rs` against the real Python code:
//! `scripts/rust_batch_oracle.py` records what `cli._Run` and
//! `batch_resume.py` do with each case; every process, probe, restore point
//! and registry backup in them is a fake. Skipped without PFX_BATCH_ORACLE,
//! except where PFX_REQUIRE_ORACLE=1. Windows only: the cases hold Windows paths.
#![cfg(windows)]

use base64::engine::{general_purpose::STANDARD, Engine};
use pfx_app::batch::{load_preset, run_batch, BatchResult, Deps, Options, Preset, EXIT_ERROR};
use pfx_app::batch_resume::{
    discard_pending, hive_paths_on_load, load_pending, order_restarting_last, plan_restart_split, resume_path,
    save_pending, saved_hive_paths, sync_undo, PendingBatch,
};
use pfx_app::preflight::{PowerStatus, Probes};
use pfx_app::safety::{HiveBackupResult, RestorePoint, RestorePointResult};
use pfx_app::settings::Settings;
use pfx_core::audit::AuditEntry;
use pfx_core::catalog::load_module;
use pfx_core::exec::{CancelHandle, RunOutcome};
use pfx_core::model::{ModuleDef, RiskLevel};
use pfx_core::output::parse_verdicts;
use pfx_core::pyjson;
use pfx_core::target::Detected;
use pfx_core::value::Value;
use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

fn oracle() -> Option<Value> {
    let Some(path) = std::env::var_os("PFX_BATCH_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_BATCH_ORACLE is not set");
        eprintln!("skipped: PFX_BATCH_ORACLE is not set (scripts/rust_batch_oracle.py)");
        return None;
    };
    Some(pyjson::loads(&std::fs::read_to_string(path).unwrap()).unwrap())
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) => items,
        other => panic!("{key}: {other:?}"),
    }
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or_else(|| panic!("{key}: {value:?}"))
}

fn flag(value: &Value, key: &str) -> bool {
    value.get(key) == Some(&Value::Bool(true))
}

fn int(value: &Value, key: &str) -> i64 {
    value.get(key).and_then(Value::as_int).unwrap() as i64
}

fn strings(value: &Value, key: &str) -> Vec<String> {
    list(value, key).iter().map(|s| s.as_str().unwrap().to_owned()).collect()
}

fn entries<'a>(value: &'a Value, key: &str) -> Vec<(&'a str, &'a Value)> {
    match value.get(key) {
        Some(Value::Map(entries)) => entries.iter().map(|(k, v)| (k.as_str().unwrap(), v)).collect(),
        other => panic!("{key}: {other:?}"),
    }
}

fn seq(items: &[String]) -> Value {
    Value::Seq(items.iter().map(|s| Value::Str(s.clone())).collect())
}

fn folder(name: &str) -> PathBuf {
    // The tests run side by side.
    static COUNT: AtomicU32 = AtomicU32::new(0);
    let n = COUNT.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("pfx-batch-{name}-{}-{n}", std::process::id()));
    std::fs::create_dir_all(dir.join("Data")).unwrap();
    dir
}

fn time(case: &Value) -> SystemTime {
    UNIX_EPOCH + Duration::from_micros(int(case, "now_us") as u64)
}

fn pending(value: &Value) -> PendingBatch {
    PendingBatch {
        run_id: text(value, "run_id").into(),
        action_ids: strings(value, "action_ids"),
        dry_run: flag(value, "dry_run"),
        restart_after: text(value, "restart_after").into(),
        job: entries(value, "job").iter().map(|(k, v)| (k.to_string(), v.as_str().unwrap().into())).collect(),
        undo_steps: strings(value, "undo_steps"),
        irreversible: strings(value, "irreversible"),
        hive_backups: strings(value, "hive_backups"),
        items: match value.get("items") {
            Some(items @ Value::Map(map)) => {
                map.iter().map(|(k, _)| k.as_str().unwrap()).map(|k| (k.to_owned(), strings(items, k))).collect()
            }
            other => panic!("{other:?}"),
        },
        snapshot_before: value.get("snapshot_before").unwrap().clone(),
        computer: text(value, "computer").into(),
        created: text(value, "created").into(),
    }
}

#[test]
fn a_saved_batch_has_the_same_bytes() {
    let Some(oracle) = oracle() else { return };
    let dir = folder("save");
    for case in list(&oracle, "saves") {
        let mut batch = pending(case.get("pending").unwrap());
        let path = save_pending(&dir, &mut batch, time(case), text(case, "computer")).unwrap();
        assert_eq!(path, resume_path(&dir));
        let saved = std::fs::read(&path).unwrap();
        assert_eq!(
            String::from_utf8_lossy(&saved),
            String::from_utf8_lossy(&STANDARD.decode(text(case, "bytes")).unwrap())
        );
        assert_eq!(std::fs::read_dir(dir.join("Data")).unwrap().count(), 1, "a temporary file is left");
        // What Rust saved it also offers again.
        assert_eq!(load_pending(&dir, time(case), text(case, "computer")), Some(batch));
    }
    std::fs::remove_dir_all(&dir).unwrap();
}

/// Every 1.x fixture, damaged and edited files: the same batch is offered, or
/// none and the file is gone.
#[test]
fn a_saved_batch_is_offered_or_dropped_like_in_python() {
    let Some(oracle) = oracle() else { return };
    let dir = folder("load");
    let (mut offered, mut fixtures) = (0, 0);
    for case in list(&oracle, "loads") {
        let name = text(case, "name");
        std::fs::write(resume_path(&dir), STANDARD.decode(text(case, "file")).unwrap()).unwrap();
        let found = load_pending(&dir, time(case), text(case, "computer"));
        let expected = case.get("pending").filter(|p| **p != Value::Null).map(pending);
        if flag(case, "rust_drops") {
            assert!(expected.is_some() && found.is_none(), "{name}: only Rust drops it");
        } else {
            assert_eq!(found, expected, "{name}");
        }
        assert_eq!(resume_path(&dir).exists(), found.is_some(), "{name}: the file");
        offered += usize::from(found.is_some());
        if let Some(batch) = found.filter(|_| name.starts_with("fixture")) {
            fixtures += 1;
            assert_eq!(batch.action_ids, ["fx_check_later", "fx_items_later"], "{name}");
            assert!(!batch.items.is_empty() && !batch.undo_steps.is_empty() && !batch.irreversible.is_empty());
        }
    }
    assert!(offered > 5 && fixtures == 2, "{offered} offered, {fixtures} fixtures");
    discard_pending(&dir);
    assert_eq!(load_pending(&dir, SystemTime::now(), "PC"), None);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn the_undo_lists_of_a_saved_batch_are_brought_up_to_date() {
    let Some(oracle) = oracle() else { return };
    let dir = folder("sync");
    for case in list(&oracle, "syncs") {
        std::fs::write(resume_path(&dir), STANDARD.decode(text(case, "file")).unwrap()).unwrap();
        let (steps, lines, hives) = (strings(case, "undo"), strings(case, "irreversible"), strings(case, "hives"));
        let done = sync_undo(&dir, text(case, "run_id"), &steps, &lines, &hives).unwrap();
        assert_eq!(done, flag(case, "synced"), "{case:?}");
        let after = std::fs::read(resume_path(&dir)).unwrap();
        assert_eq!(STANDARD.encode(after), text(case, "after"));
    }
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn the_same_order_and_the_same_split_around_a_restart() {
    let Some(oracle) = oracle() else { return };
    for case in list(&oracle, "orders") {
        let (queue, restarts, before) = (strings(case, "queue"), strings(case, "restarts"), strings(case, "before"));
        let restarts_pc = |id: &str| restarts.iter().any(|r| r == id);
        let ordered = order_restarting_last(&queue, restarts_pc);
        assert_eq!(ordered, strings(case, "ordered"));
        let (at, waiting) =
            plan_restart_split(&ordered, restarts_pc, |id| before.iter().any(|b| b == id)).unwrap_or(("", &[]));
        assert_eq!((at, waiting), (text(case, "at"), strings(case, "waiting").as_slice()), "{case:?}");
    }
    let state = Path::new(text(&oracle, "hive_state"));
    for case in list(&oracle, "hives") {
        let paths: Vec<PathBuf> = strings(case, "paths").iter().map(PathBuf::from).collect();
        let saved = saved_hive_paths(state, &paths);
        assert_eq!(saved, strings(case, "saved"));
        let other = Path::new(text(&oracle, "hive_other"));
        let loaded: Vec<PathBuf> = strings(case, "loaded").iter().map(PathBuf::from).collect();
        assert_eq!(hive_paths_on_load(other, &saved), loaded);
    }
}

#[test]
fn presets_are_read_and_refused_the_same() {
    let Some(oracle) = oracle() else { return };
    let dir = folder("preset");
    let settings = Settings {
        custom_presets: vec![("shop".into(), vec!["a".into(), "b".into()]), ("\u{17e}".into(), vec!["c".into()])],
        ..Settings::default()
    };
    let file = dir.join("p1.json").display().to_string();
    // Files called like presets in the current folder; the other tests use absolute paths.
    for name in strings(&oracle, "preset_decoys") {
        std::fs::write(dir.join(name), text(&oracle, "decoy")).unwrap();
    }
    let before = std::env::current_dir().unwrap();
    std::env::set_current_dir(&dir).unwrap();
    for case in list(&oracle, "presets") {
        let value = match case.get("file") {
            Some(Value::Str(data)) => {
                std::fs::write(&file, STANDARD.decode(data).unwrap()).unwrap();
                file.as_str()
            }
            _ => text(case, "value"),
        };
        let found = load_preset(value, &settings).map(|p| {
            let items = p.items.iter().map(|(id, picks)| (Value::Str(id.clone()), seq(picks))).collect();
            Value::Seq(vec![Value::Str(p.name), seq(&p.action_ids), Value::Map(items)])
        });
        match (case.get("error").and_then(Value::as_str), found) {
            (None, found) => assert_eq!(found.as_ref(), Ok(case.get("preset").unwrap()), "{case:?}"),
            // The reason after "cannot read" is the JSON reader's own.
            (Some(error), Err(why)) if error.starts_with("cannot read") => {
                assert!(why.starts_with("cannot read preset file"), "{why}")
            }
            (Some(error), found) => assert_eq!(found, Err(error.replace("<file>", &file)), "{case:?}"),
        }
    }
    std::env::set_current_dir(before).unwrap();
    // A repeated action of a saved preset runs once (Python: twice).
    let twice = vec![("t".into(), ["a", "b", "a"].map(String::from).to_vec())];
    let settings = Settings { custom_presets: twice, ..Settings::default() };
    assert_eq!(load_preset("t", &settings).unwrap().action_ids, ["a", "b"]);
    std::fs::remove_dir_all(&dir).unwrap();
}

// --- Whole batches --------------------------------------------------------------

fn probe<T: Clone + 'static>(value: Option<T>) -> Box<dyn Fn() -> Option<T>> {
    Box::new(move || value.clone())
}

fn probes(values: &Value) -> Probes<'static> {
    let truth = |key| match values.get(key) {
        Some(Value::Bool(b)) => Some(*b),
        _ => None,
    };
    let texts = |key| matches!(values.get(key), Some(Value::Seq(_))).then(|| strings(values, key));
    Probes {
        power: probe(match values.get("power") {
            Some(Value::Seq(p)) => Some(PowerStatus {
                on_battery: Some(p[0] == Value::Bool(true)),
                percent: p[1].as_int().map(|n| n as u8),
            }),
            _ => None,
        }),
        pending_reboot: probe(texts("pending_reboot")),
        system_free_bytes: probe(values.get("system_free_bytes").and_then(Value::as_int).map(|n| n as u64)),
        is_admin: probe(truth("is_admin")),
        busy_tasks: probe(Some(vec![])),
        disk_health: probe(values.get("disk_health").and_then(Value::as_str).map(parse_verdicts)),
        internet: probe(truth("internet")),
        bitlocker_on: probe(truth("bitlocker_on")),
    }
}

/// The time in "hives-20261224-101112" and the run's own folder.
fn mask(text: &str, dir: &Path) -> String {
    let shown = dir.display().to_string();
    let text = text.replace(&shown.replace('\\', "\\\\"), "<state>").replace(&shown, "<state>");
    let mut parts = text.split("hives-2");
    let mut out = parts.next().unwrap().to_owned();
    for part in parts {
        out += "hives-<time>";
        out += &part[14..];
    }
    out
}

/// Every file under the state folder, by its path from there.
fn files(dir: &Path, rel: &str, found: &mut Vec<(String, String)>) {
    for entry in std::fs::read_dir(dir).unwrap() {
        let entry = entry.unwrap();
        let rel = format!("{rel}/{}", entry.file_name().to_str().unwrap());
        if entry.file_type().unwrap().is_dir() {
            files(&entry.path(), &rel, found);
        } else {
            found.push((rel, String::from_utf8(std::fs::read(entry.path()).unwrap()).unwrap()));
        }
    }
}

struct Ran {
    result: BatchResult,
    lines: Vec<String>,
    calls: Vec<Value>,
    audit: Vec<AuditEntry>,
    files: Vec<(String, String)>,
}

/// Runs a case of the oracle with the fakes Python had. `on_call` sees every
/// call before it is answered.
fn run_case(case: &Value, modules: &[ModuleDef], cancel: &CancelHandle, on_call: &dyn Fn(&str)) -> Ran {
    let dir = folder("run");
    std::fs::remove_dir(dir.join("Data")).unwrap();
    let calls = RefCell::new(Vec::new());
    let call = |parts: Vec<Value>| {
        on_call(parts[0].as_str().unwrap());
        if case.get("undo_breaks_at").and_then(Value::as_int) == Some(calls.borrow().len() as i128) {
            let undo = dir.join("Backups/R1/undo.ps1");
            let _ = std::fs::remove_file(&undo);
            std::fs::create_dir_all(undo).unwrap();
        }
        calls.borrow_mut().push(Value::Seq(parts));
    };
    let s = |text: &str| Value::Str(text.to_owned());
    let outcomes = case.get("outcomes").unwrap();
    let deps = Deps {
        elevated: flag(case, "is_admin"),
        target: Detected {
            status: text(case, "target_status").into(),
            target_user: text(case, "target_user").into(),
            target_sid: case.get("target_sid").and_then(Value::as_str).map(str::to_owned),
            ..Detected::default()
        },
        probes: probes(case.get("probes").unwrap()),
        create_restore_point: Box::new(|description| {
            call(vec![s("restore_point"), s(description)]);
            let made = case.get("restore_point").unwrap();
            RestorePointResult {
                success: flag(made, "success"),
                detail: text(made, "detail").into(),
                cancelled: false,
                point: made.get("sequence").and_then(Value::as_int).map(|n| RestorePoint {
                    sequence_number: n as i64,
                    creation_time: "20261224".into(),
                    description: description.into(),
                }),
            }
        }),
        save_hives: Box::new(|dest| {
            call(vec![s("save_hives"), s(&mask(&dest.display().to_string(), &dir))]);
            let detail = text(case, "hive_detail").to_owned();
            HiveBackupResult { success: flag(case, "hive_ok"), detail, dest_dir: dest.into(), files: vec![] }
        }),
        exec: Box::new(|plan, opts, _, emit| {
            let seconds = |time: Option<Duration>| time.map_or(Value::Null, |t| Value::Int(t.as_secs().into()));
            let shown = &plan.display_command;
            call(vec![
                s("run"),
                s(shown),
                seconds(opts.inactivity),
                seconds(opts.hard_cap),
                opts.check.as_ref().map_or(Value::Null, |check| s(&check.display_command)),
            ]);
            // What the real gate would say.
            assert_eq!(pfx_core::exec::refusal(plan, false), None, "{shown}");
            if plan.args().is_none() {
                return RunOutcome::default();
            }
            let marker = shown.split("pf:").nth(1).unwrap().split(' ').next().unwrap();
            let outcome = outcomes.get(marker).unwrap_or(&Value::Null);
            let captured: Vec<String> = match outcome.get("lines") {
                Some(_) => strings(outcome, "lines"),
                None => vec![],
            };
            captured.iter().for_each(|line| emit(line));
            RunOutcome {
                exit_code: outcome.get("code").and_then(Value::as_int).unwrap_or(0) as i64,
                captured_output: captured,
                pfjson: outcome.get("pfjson").map_or(vec![], |_| list(outcome, "pfjson").to_vec()),
                skipped_applied: flag(outcome, "skipped"),
                ..RunOutcome::default()
            }
        }),
        cancel: cancel.clone(),
        take_snapshot: Box::new(|_| Value::Map(vec![])),
        os: "Windows".into(),
    };
    let preset = Preset {
        name: "t".into(),
        action_ids: strings(case, "queue"),
        items: entries(case, "items")
            .iter()
            .map(|(id, _)| (id.to_string(), strings(case.get("items").unwrap(), id)))
            .collect(),
    };
    let app = dir.with_extension("app");
    let settings = Settings::default();
    let options = Options {
        preset: &preset,
        modules,
        app_dir: &app,
        state_dir: &dir,
        run_id: "R1",
        language: text(case, "language"),
        live: flag(case, "live"),
        accept_risk: case.get("accept_risk").and_then(Value::as_str).and_then(RiskLevel::parse),
        settings: &settings,
        job_client: "",
        storage_fallback: false,
    };
    let mut lines = Vec::new();
    let result = run_batch(&options, &deps, &mut |line| lines.push(mask(line, &dir)));
    drop(deps);
    let mut found = Vec::new();
    files(&dir, "", &mut found);
    found.sort();
    std::fs::remove_dir_all(&dir).unwrap();
    // A page and a report.json of every batch that ran to its end.
    let reports = found.iter().filter(|(name, _)| name.starts_with("/Reports/")).count();
    let ended = result.findings.is_some();
    assert_eq!((result.report.is_some(), reports), (ended, if ended { 2 } else { 0 }), "{lines:?}");
    let mut audit = Vec::new();
    found.retain(|(name, content)| {
        if name == "/Logs/R1.jsonl" {
            audit = content.lines().map(|line| AuditEntry::from_line(&mask(line, &dir)).unwrap()).collect();
        }
        // The report's own test is report_data_differential.rs.
        !name.starts_with("/Logs/") && !name.starts_with("/Reports/")
    });
    let files = found.into_iter().map(|(name, content)| (name, mask(&content, &dir))).collect();
    Ran { result, lines, calls: calls.into_inner(), audit, files }
}

/// Without the lines that hold a time.
fn undated(content: &str) -> String {
    content.lines().filter(|line| !line.starts_with("# generated: ")).collect::<Vec<_>>().join("\n")
}

/// Audit entries as Python's lines, without times, the engine's mark and Rust's `action_started`:
/// there must be exactly one right before each action of a real run.
fn audit_lines(audit: &[AuditEntry]) -> Vec<String> {
    let mut lines = Vec::new();
    let mut begun: Option<&AuditEntry> = None;
    for entry in audit {
        assert_eq!(entry.engine_run, "R1");
        if entry.action_id == "action_started" {
            assert!(begun.is_none() && !entry.dry_run);
            begun = Some(entry);
            continue;
        }
        let real_action = entry.module_id != "_system" && !entry.dry_run;
        assert_eq!(begun.is_some(), real_action, "{}", entry.action_id);
        if let Some(begun) = begun.take() {
            assert_eq!(begun.subject, format!("{}/{}", entry.module_id, entry.action_id));
            // Above SAFE the accepted risk is on record.
            assert_eq!(begun.warned, entry.risk != "SAFE");
            assert_eq!(begun.warning_text.starts_with("--accept-risk "), begun.warned);
        }
        let mut entry = entry.clone();
        entry.timestamp.clear();
        entry.hostname.clear();
        entry.engine_run.clear();
        entry.duration_sec = None;
        if entry.action_id == "batch_duration" {
            entry.output.clear();
        }
        lines.push(entry.to_line());
    }
    assert!(begun.is_none());
    lines
}

fn modules(oracle: &Value) -> Vec<ModuleDef> {
    entries(oracle, "catalog").iter().map(|(path, yaml)| load_module(path, yaml.as_str().unwrap()).unwrap()).collect()
}

#[test]
fn batches_take_the_same_steps() {
    let Some(oracle) = oracle() else { return };
    let modules = modules(&oracle);
    let (mut same, mut refused) = (0, 0);
    for (n, case) in list(&oracle, "batches").iter().enumerate() {
        let ran = run_case(case, &modules, &CancelHandle::default(), &|_| {});
        let lines: Vec<&String> = ran.lines.iter().filter(|line| !line.starts_with("[PortableFix] Report: ")).collect();
        if flag(case, "rust_refuses") {
            // The disks' health or a pending restart is not known: Python goes on, Rust starts nothing.
            // A restart that Windows waits for keeps its own exit code.
            let code = i64::from(ran.result.exit_code);
            assert!(code == 1 || (code == 4 && int(case, "exit_code") == 4), "case {n}: {case:?}");
            assert!(ran
                .calls
                .iter()
                .all(|call| matches!(call, Value::Seq(c) if c[1].as_str().unwrap().contains(":items"))));
            assert!(ran.audit.iter().all(|entry| entry.action_id == "preflight" && entry.exit_code == Some(1)));
            refused += 1;
            continue;
        }
        let expected = strings(case, "lines");
        assert_eq!(lines, expected.iter().collect::<Vec<_>>(), "case {n}: {case:?}");
        assert_eq!(i64::from(ran.result.exit_code), int(case, "exit_code"), "case {n}: {case:?}");
        assert_eq!(ran.calls, list(case, "calls"), "case {n}: {case:?}");
        assert_eq!(audit_lines(&ran.audit), strings(case, "audit"), "case {n}: {case:?}");
        assert_eq!(ran.result.results, list(case, "results"), "case {n}");
        assert_eq!(ran.result.findings.map_or(Value::Null, Value::Seq), *case.get("findings").unwrap(), "case {n}");
        let files: Vec<(String, String)> = ran.files.iter().map(|(name, c)| (name.clone(), undated(c))).collect();
        let python: Vec<(String, String)> =
            entries(case, "files").iter().map(|(name, c)| (name.to_string(), undated(c.as_str().unwrap()))).collect();
        assert_eq!(files, python, "case {n}: {case:?}");
        same += 1;
    }
    println!("batches: {same} the same, {refused} refused by Rust only (unknown disk health or pending restart)");
    assert!(same > 300 && refused > 5);
}

/// Ctrl+C at any call: nothing starts after it, and what was done is on record.
#[test]
fn an_interrupted_batch_starts_nothing_more() {
    let Some(oracle) = oracle() else { return };
    let modules = modules(&oracle);
    let mut stopped = 0;
    for case in list(&oracle, "batches").iter().filter(|case| !flag(case, "rust_refuses")) {
        for at in 0..list(case, "calls").len() {
            let (cancel, count) = (CancelHandle::default(), RefCell::new(0));
            let ran = run_case(case, &modules, &cancel, &|_| {
                if *count.borrow() == at {
                    cancel.cancel();
                }
                *count.borrow_mut() += 1;
            });
            assert_eq!(ran.calls.len(), at + 1, "{case:?}");
            assert_eq!(ran.result.exit_code, EXIT_ERROR);
            assert_eq!(ran.lines.last().unwrap(), "[PortableFix] Interrupted.");
            let actions = ran.audit.iter().filter(|e| e.module_id != "_system").count();
            assert_eq!(actions, ran.result.results.len());
            audit_lines(&ran.audit);
            stopped += 1;
        }
    }
    println!("interrupted batches: {stopped}");
    assert!(stopped > 500);
}

/// No audit log, no change.
#[test]
fn nothing_real_runs_without_an_audit_log() {
    let yaml = "module_id: m1\ncategory: CLEANUP\nactions:\n  - id: a\n    label_sk: A\n    label_en: A\n    risk: SAFE\n    command: Write-Output x\n";
    let modules = [load_module("Modules/m1/actions.yaml", yaml).unwrap()];
    let dir = folder("audit");
    std::fs::write(dir.join("Logs"), "a file where the folder should be").unwrap();
    let runs = RefCell::new(0);
    let deps = Deps {
        elevated: false,
        target: Detected::default(),
        probes: Probes::default(),
        create_restore_point: Box::new(|_| panic!("a SAFE action needs no restore point")),
        save_hives: Box::new(|_| panic!("a SAFE action needs no registry backup")),
        exec: Box::new(|_, _, _, _| {
            *runs.borrow_mut() += 1;
            RunOutcome::default()
        }),
        cancel: CancelHandle::default(),
        take_snapshot: Box::new(|_| Value::Map(vec![])),
        os: "Windows".into(),
    };
    let settings = Settings::default();
    let preset = Preset { name: "t".into(), action_ids: vec!["a".into()], items: vec![] };
    let mut options = Options {
        preset: &preset,
        modules: &modules,
        app_dir: &dir,
        state_dir: &dir,
        run_id: "R1",
        language: "en",
        live: true,
        accept_risk: None,
        settings: &settings,
        job_client: "",
        storage_fallback: false,
    };
    // The pre-flight entry cannot be written: the batch does not start.
    let refused = BatchResult { exit_code: EXIT_ERROR, results: vec![], findings: None, report: None };
    assert_eq!(run_batch(&options, &deps, &mut |_| {}), refused);
    assert_eq!(*runs.borrow(), 0);
    // A DRY-RUN changes nothing: it runs, and says that the log is missing.
    options.live = false;
    assert_eq!(run_batch(&options, &deps, &mut |_| {}).exit_code, EXIT_ERROR);
    assert_eq!(*runs.borrow(), 1);
    std::fs::remove_dir_all(&dir).unwrap();
}

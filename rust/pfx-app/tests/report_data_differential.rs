//! The report data against the real Python code: `scripts/rust_report_oracle.py`
//! writes made-up state folders and what Python makes of them. Skipped without
//! PFX_REPORT_ORACLE, except where PFX_REQUIRE_ORACLE=1.

use pfx_app::branding::load_logo_file;
use pfx_app::json;
use pfx_app::report::data::{
    build_report_data, form_to_output, format_duration, json_text, recent_runs, typical_durations, IntakeForm,
    OuttakeForm, ReportInput,
};
use pfx_core::catalog::load_catalog;
use pfx_core::value::Value;
use std::path::PathBuf;

fn oracle() -> Option<(Value, PathBuf)> {
    let Some(path) = std::env::var_os("PFX_REPORT_ORACLE").map(PathBuf::from) else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_REPORT_ORACLE is not set");
        eprintln!("skipped: PFX_REPORT_ORACLE is not set (scripts/rust_report_oracle.py)");
        return None;
    };
    let data = json::loads(&std::fs::read_to_string(&path).unwrap()).unwrap();
    Some((data, path.parent().unwrap().to_owned()))
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) if !items.is_empty() => items,
        other => panic!("{key}: {other:?}"),
    }
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or_else(|| panic!("{key}: {value:?}"))
}

fn string(text: impl Into<String>) -> Value {
    Value::Str(text.into())
}

#[test]
fn report_json_has_the_same_bytes() {
    let Some((oracle, dir)) = oracle() else { return };
    let (modules, errors) = load_catalog(&dir.join(text(&oracle, "modules")), false, &[]);
    assert!(errors.is_empty() && modules.len() == 3, "{errors:?}");
    let mut wrong = Vec::new();
    let mut compared = 0;
    for case in list(&oracle, "reports") {
        let input = ReportInput {
            base_dir: &dir.join(text(case, "base")),
            run_id: text(case, "run"),
            modules: &modules,
            language: text(case, "language"),
            snapshot_before: case.get("before").unwrap(),
            snapshot_after: case.get("after").unwrap(),
            job: case.get("job").unwrap(),
            storage_fallback: case.get("fallback") == Some(&Value::Bool(true)),
            branding: case.get("branding").unwrap(),
            app_version: text(&oracle, "app_version"),
            hostname: text(case, "host"),
            os: text(&oracle, "os"),
            now: case.get("now").and_then(Value::as_int).unwrap() as i64,
        };
        let rust = json_text(&build_report_data(&input).unwrap());
        // A damaged log that stops Python must still give a report.
        if case.get("error").is_some() {
            continue;
        }
        compared += 1;
        let python = text(case, "json");
        // The oracle comes from Windows.
        let python = if cfg!(windows) { python.to_owned() } else { python.replace("\r\n", "\n") };
        if rust != python {
            let line = rust.lines().zip(python.lines()).position(|(r, p)| r != p).unwrap_or(0);
            let around = |text: &str| text.lines().skip(line.saturating_sub(6)).take(10).collect::<Vec<_>>().join("\n");
            wrong.push(format!(
                "{} {} line {line}\nRust:\n{}\nPython:\n{}",
                text(case, "base"),
                text(case, "run"),
                around(&rust),
                around(&python)
            ));
        }
    }
    println!("reports: {compared} compared");
    assert!(
        wrong.is_empty(),
        "{} of {compared} differ; the first:\n{}",
        wrong.len(),
        wrong[..wrong.len().min(4)].join("\n\n")
    );
}

#[test]
fn earlier_runs_are_read_alike() {
    let Some((oracle, dir)) = oracle() else { return };
    for case in list(&oracle, "history") {
        let reports = dir.join(text(case, "base")).join("Reports");
        let host = text(case, "host");
        let name = |path: PathBuf| string(path.file_name().unwrap().to_string_lossy());
        let runs = recent_runs(&reports, host, 5, Some(text(case, "exclude"))).into_iter().map(|run| {
            // Local time is asked of Windows only.
            #[cfg(windows)]
            let date = Some(string(run.display_date()));
            #[cfg(not(windows))]
            let date = None;
            [
                ("run_id", Some(string(run.run_id))),
                ("date", date),
                ("actions", Some(Value::Int(run.action_count as i128))),
                ("failed", Some(Value::Int(run.failed_count as i128))),
                ("dry_run", Some(Value::Bool(run.dry_run))),
                ("html", Some(run.html_path.map_or(Value::Null, name))),
                ("json", Some(name(run.json_path))),
            ]
        });
        let Some(Value::Seq(python)) = case.get("runs") else { panic!("{case:?}") };
        assert_eq!(runs.len(), python.len(), "{case:?}");
        for (rust, python) in runs.zip(python) {
            for (key, value) in rust.iter().filter(|(_, value)| value.is_some()) {
                assert_eq!(value.as_ref(), python.get(key), "{key} of {python:?}");
            }
        }
        let durations = typical_durations(&reports, host, 10);
        let durations = durations.into_iter().map(|(id, seconds)| Value::Seq(vec![string(id), Value::Float(seconds)]));
        assert_eq!(Some(&Value::Seq(durations.collect())), case.get("durations"), "{reports:?}");
    }
}

#[test]
fn forms_and_durations_are_cleaned_and_written_alike() {
    let Some((oracle, _)) = oracle() else { return };
    for case in list(&oracle, "forms") {
        let raw = case.get("raw").unwrap();
        let (form, empty) = if text(case, "kind") == "intake" {
            let form = IntakeForm::from_value(raw);
            (form.to_value(), form.is_empty())
        } else {
            let form = OuttakeForm::from_value(raw);
            (form.to_value(), form.is_empty())
        };
        assert_eq!(Some(&form), case.get("form"), "{raw:?}");
        assert_eq!(Some(&Value::Bool(empty)), case.get("empty"), "{raw:?}");
        assert_eq!(form_to_output(&form), text(case, "output"));
    }
    for case in list(&oracle, "durations") {
        let Value::Seq(case) = case else { panic!("{case:?}") };
        assert_eq!(Some(format_duration(case[0].as_int().unwrap()).as_str()), case[1].as_str());
    }
}

#[test]
fn a_picked_logo_is_checked_alike() {
    let Some((oracle, dir)) = oracle() else { return };
    for case in list(&oracle, "logos") {
        let rust = load_logo_file(&dir.join(text(case, "file")));
        match case.get("error") {
            Some(code) => assert_eq!(rust.map_err(|e| e.code()), Err(code.as_str().unwrap())),
            None => assert!(rust.as_deref() == Ok(text(case, "logo")), "{}", text(case, "file")),
        }
    }
}

#[cfg(windows)]
#[test]
fn the_windows_version_reads_alike() {
    use pfx_app::sysinfo::{os_version, os_version_text};
    let Some((oracle, _)) = oracle() else { return };
    for case in list(&oracle, "os_versions") {
        let build = case.get("build").and_then(Value::as_int).unwrap() as u32;
        let workstation = case.get("workstation") == Some(&Value::Bool(true));
        assert_eq!(os_version(workstation, [10, 0, build]), text(case, "text"));
    }
    assert_eq!(os_version_text(), text(&oracle, "real_os"));
}

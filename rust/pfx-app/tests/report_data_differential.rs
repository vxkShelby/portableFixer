//! The reports against the real Python code: `scripts/rust_report_oracle.py`
//! writes made-up state folders and what Python makes of them. Skipped without
//! PFX_REPORT_ORACLE, except where PFX_REQUIRE_ORACLE=1.

use pfx_app::branding::load_logo_file;
use pfx_app::handoff::LocalNames;
use pfx_app::json;
use pfx_app::report::data::{
    client_report_paths, form_to_output, format_duration, recent_runs, run_report_paths, typical_durations, IntakeForm,
    OuttakeForm, ReportInput,
};
use pfx_app::report::html::{generate_report, render_report_html};
use pfx_core::catalog::load_catalog;
use pfx_core::value::Value;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

fn oracle() -> Option<&'static (Value, PathBuf)> {
    // Over 100 MB: read once for all tests.
    static ORACLE: OnceLock<Option<(Value, PathBuf)>> = OnceLock::new();
    ORACLE.get_or_init(read_oracle).as_ref()
}

fn read_oracle() -> Option<(Value, PathBuf)> {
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

/// Python's page, with the constant parts the oracle left out.
fn whole_page(page: &str, line_end: &str) -> String {
    let css = include_str!("../resources/report.css").replace('\n', line_end);
    let js = include_str!("../resources/report.js").replace('\n', line_end);
    page.replacen("{{css}}", &css, 1).replacen("{{js}}", &js, 1)
}

/// None when both are the same, else the lines around the first difference.
fn difference(rust: &str, python: &str) -> Option<String> {
    if rust == python {
        return None;
    }
    let line = rust.lines().zip(python.lines()).position(|(r, p)| r != p).unwrap_or(0);
    let from = |text: &str| {
        let (rust, python) = (rust.lines().nth(line).unwrap_or(""), python.lines().nth(line).unwrap_or(""));
        let same = rust.chars().zip(python.chars()).take_while(|(r, p)| r == p).count();
        let line = text.lines().nth(line).unwrap_or("");
        line.chars().skip(same.saturating_sub(120)).take(300).collect::<String>()
    };
    Some(format!("line {line}\nRust:   {}\nPython: {}", from(rust), from(python)))
}

fn assert_none_differ(wrong: &[String], compared: usize) {
    let first = wrong[..wrong.len().min(4)].join("\n\n");
    assert!(wrong.is_empty(), "{} of {compared} differ; the first:\n{first}", wrong.len());
}

fn copy_tree(from: &Path, to: &Path) {
    std::fs::create_dir_all(to).unwrap();
    for entry in std::fs::read_dir(from).unwrap().flatten() {
        let target = to.join(entry.file_name());
        if entry.file_type().unwrap().is_dir() {
            copy_tree(&entry.path(), &target);
        } else {
            std::fs::copy(entry.path(), target).unwrap();
        }
    }
}

#[test]
fn every_report_file_has_the_same_bytes() {
    let Some((oracle, dir)) = oracle() else { return };
    let (modules, errors) = load_catalog(&dir.join(text(oracle, "modules")), false, &[]);
    assert!(errors.is_empty() && modules.len() == 3, "{errors:?}");
    let strings = |key| {
        let names = list(oracle.get("names").unwrap(), key);
        names.iter().map(|name| name.as_str().unwrap().to_owned()).collect::<Vec<_>>()
    };
    let names = LocalNames { hosts: strings("hosts"), people: strings("people") };
    // Reports are written into a copy: the other tests read these folders.
    let copy = std::env::temp_dir().join(format!("pfx-reports-{}", std::process::id()));
    let mut wrong = Vec::new();
    let mut compared = 0;
    let mut copied = "";
    for case in list(oracle, "reports") {
        let base = text(case, "base");
        if copied != base {
            let _ = std::fs::remove_dir_all(&copy);
            copy_tree(&dir.join(base), &copy);
            copied = base;
        }
        let (host, run) = (text(case, "host"), text(case, "run"));
        let input = ReportInput {
            base_dir: &copy,
            run_id: run,
            modules: &modules,
            language: text(case, "language"),
            snapshot_before: case.get("before").unwrap(),
            snapshot_after: case.get("after").unwrap(),
            job: case.get("job").unwrap(),
            storage_fallback: case.get("fallback") == Some(&Value::Bool(true)),
            branding: case.get("branding").unwrap(),
            app_version: text(oracle, "app_version"),
            hostname: host,
            os: text(oracle, "os"),
            now: case.get("now").and_then(Value::as_int).unwrap() as i64,
        };
        let reports = copy.join("Reports");
        let (html, json) = run_report_paths(&reports, host, run);
        let (client_html, client_json) = client_report_paths(&reports, run);
        let files = [("html", html), ("json", json), ("client_html", client_html), ("client_json", client_json)];
        let before = files.each_ref().map(|(_, path)| std::fs::read(path).ok());
        // A damaged log that stops Python must still give a report.
        generate_report(&input, Some(&names)).unwrap();
        for ((key, path), before) in files.iter().zip(before) {
            let rust = std::fs::read_to_string(path).unwrap();
            match before {
                Some(before) => std::fs::write(path, before).unwrap(),
                None => std::fs::remove_file(path).unwrap(),
            }
            let Some(python) = case.get(key).and_then(Value::as_str) else { continue };
            compared += 1;
            // The oracle comes from Windows.
            let python = if key.ends_with("html") { whole_page(python, "\r\n") } else { python.to_owned() };
            let python = if cfg!(windows) { python } else { python.replace("\r\n", "\n") };
            wrong.extend(difference(&rust, &python).map(|d| format!("{base} {run} {key} {d}")));
        }
    }
    std::fs::remove_dir_all(&copy).unwrap();
    println!("report files: {compared} compared");
    assert_none_differ(&wrong, compared);
}

#[test]
fn a_saved_report_gives_the_same_page() {
    let Some((oracle, _)) = oracle() else { return };
    let mut wrong = Vec::new();
    let mut compared = 0;
    for (number, case) in list(oracle, "saved").iter().enumerate() {
        let rust = json::loads(text(case, "json")).ok().and_then(|data| render_report_html(&data));
        // Data that stops Python may still give a page here.
        let Some(python) = case.get("html").and_then(Value::as_str) else { continue };
        compared += 1;
        let difference = match rust {
            Some(rust) => difference(&rust, &whole_page(python, "\n")),
            None => Some("no page".to_owned()),
        };
        wrong.extend(difference.map(|d| format!("saved report {number}: {d}")));
    }
    println!("saved reports: {compared} compared");
    assert_none_differ(&wrong, compared);
}

#[test]
fn earlier_runs_are_read_alike() {
    let Some((oracle, dir)) = oracle() else { return };
    for case in list(oracle, "history") {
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
    for case in list(oracle, "forms") {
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
    for case in list(oracle, "durations") {
        let Value::Seq(case) = case else { panic!("{case:?}") };
        assert_eq!(Some(format_duration(case[0].as_int().unwrap()).as_str()), case[1].as_str());
    }
}

#[test]
fn a_picked_logo_is_checked_alike() {
    let Some((oracle, dir)) = oracle() else { return };
    for case in list(oracle, "logos") {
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
    for case in list(oracle, "os_versions") {
        let build = case.get("build").and_then(Value::as_int).unwrap() as u32;
        let workstation = case.get("workstation") == Some(&Value::Bool(true));
        assert_eq!(os_version(workstation, [10, 0, build]), text(case, "text"));
    }
    assert_eq!(os_version_text(), text(oracle, "real_os"));
}

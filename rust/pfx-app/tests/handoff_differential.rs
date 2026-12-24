//! The hand-over package against the real Python code:
//! `scripts/rust_handoff_oracle.py` packs each state folder, Rust packs it
//! again, and both must hold the same files with the same bytes. Skipped
//! without PFX_HANDOFF_ORACLE, except where PFX_REQUIRE_ORACLE=1.

use pfx_app::handoff::{
    build_handoff_zip, diagnostics_readme, package_sources, DiagnosticResult, DiagnosticSpec, HandoffError, LocalNames,
    Options, Redaction, Requires, Status, DIAGNOSTIC_REPORTS,
};
use pfx_app::json;
use pfx_core::exec::CancelHandle;
use pfx_core::value::Value;
use std::cell::Cell;
use std::fs::File;
use std::io::Read;
use std::path::Path;

fn cases(section: &str) -> Vec<Value> {
    let Some(path) = std::env::var_os("PFX_HANDOFF_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_HANDOFF_ORACLE is not set");
        eprintln!("skipped: PFX_HANDOFF_ORACLE is not set (scripts/rust_handoff_oracle.py)");
        return Vec::new();
    };
    let oracle = json::loads(&std::fs::read_to_string(path).unwrap()).unwrap();
    let cases = list(&oracle, section).to_vec();
    println!("{section}: {} cases", cases.len());
    assert!(!cases.is_empty() || !cfg!(windows));
    cases
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) => items,
        other => panic!("{key}: {other:?}"),
    }
}

fn strings(value: &Value, key: &str) -> Vec<String> {
    list(value, key).iter().map(|item| item.as_str().unwrap().to_owned()).collect()
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap()
}

fn flag(value: &Value, key: &str) -> bool {
    value.get(key) == Some(&Value::Bool(true))
}

/// Every file of a package, in order.
fn unpack(path: &Path) -> Vec<(String, Vec<u8>)> {
    let mut zip = zip::ZipArchive::new(File::open(path).unwrap()).unwrap();
    let files = zip.len();
    let unpack_one = |index| {
        let mut file = zip.by_index(index).unwrap();
        let mut data = Vec::new();
        file.read_to_end(&mut data).unwrap();
        (file.name().unwrap().into_owned(), data)
    };
    (0..files).map(unpack_one).collect()
}

/// Rust's package for a case; None when it is refused.
fn pack(case: &Value, names: &LocalNames, diagnostics: &[DiagnosticSpec]) -> Option<Vec<(String, Vec<u8>)>> {
    let dest = std::env::temp_dir().join(format!("pfx-handoff-{}-{}.zip", std::process::id(), diagnostics.len()));
    let rendered = Cell::new(false);
    // The page is P1.9's: Python's stands in for it, given for the same data only.
    let render = |data: &Value| {
        rendered.set(true);
        let call = case.get("rendered").filter(|c| **c != Value::Null).expect("Python did not render a page");
        assert_eq!(json::dumps(data), text(call, "data"));
        call.get("html").and_then(Value::as_str).map(str::to_owned)
    };
    let redact = flag(case, "redact").then_some(Redaction { names, render_report: &render });
    let options = Options { diagnostics, dry_run: !diagnostics.is_empty(), redact };
    let mut asked = Vec::new();
    let built = build_handoff_zip(
        Path::new(text(case, "state")),
        text(case, "host"),
        text(case, "run"),
        &dest,
        &options,
        &CancelHandle::default(),
        &mut |index, total, name| asked.push((index, total, name.to_owned())),
    );
    let expected: Vec<_> =
        diagnostics.iter().enumerate().map(|(i, s)| (i + 1, diagnostics.len(), s.arcname.to_owned())).collect();
    assert_eq!(asked, expected);
    match built {
        Ok(()) => {}
        Err(HandoffError::Refused(_)) => return None,
        Err(error) => panic!("{error:?}: {case:?}"),
    }
    assert_eq!(rendered.get(), case.get("rendered") != Some(&Value::Null));
    let files = unpack(&dest);
    std::fs::remove_file(dest).unwrap();
    Some(files)
}

fn assert_same_file(rust: &(String, Vec<u8>), python: &(String, Vec<u8>), case: &Value) {
    let shown = |data: &[u8]| String::from_utf8_lossy(data).into_owned();
    assert_eq!(rust.0, python.0, "{case:?}");
    assert!(
        rust.1 == python.1,
        "{} of {}\nRust:   {}\nPython: {}",
        rust.0,
        text(case, "state"),
        shown(&rust.1),
        shown(&python.1)
    );
}

#[test]
fn packages_hold_the_same_files() {
    for case in cases("packages") {
        let names = case.get("names").unwrap();
        let people = [strings(names, "profiles"), strings(names, "accounts")].concat();
        let files = pack(&case, &LocalNames { hosts: strings(names, "hosts"), people }, &[]);
        let Some(python) = case.get("zip").and_then(Value::as_str).map(|path| unpack(Path::new(path))) else {
            assert!(files.is_none(), "Python refuses {case:?}");
            continue;
        };
        let files = files.unwrap_or_else(|| panic!("refused {case:?}"));
        for (rust, python) in files.iter().zip(&python) {
            assert_same_file(rust, python, &case);
        }
        assert_eq!(files.len(), python.len(), "{case:?}");
    }
}

#[test]
fn unsafe_names_are_refused_alike() {
    for case in cases("names") {
        let found = package_sources(Path::new(text(&case, "state")), text(&case, "host"), text(&case, "run"));
        let found = found.ok().map(|found| {
            let pair = |(name, path): (String, std::path::PathBuf)| {
                Value::Seq(vec![Value::Str(name), Value::Str(path.to_str().unwrap().to_owned())])
            };
            Value::Seq(found.into_iter().map(pair).collect())
        });
        assert_eq!(&found.unwrap_or(Value::Null), case.get("sources").unwrap(), "{case:?}");
    }
}

#[test]
fn the_windows_reports_are_the_same_commands() {
    let python = cases("specs");
    if python.is_empty() {
        return;
    }
    assert_eq!(python.len(), DIAGNOSTIC_REPORTS.len());
    for (rust, python) in DIAGNOSTIC_REPORTS.iter().zip(&python) {
        assert_eq!(rust.arcname, text(python, "arcname"));
        assert_eq!(rust.argv, strings(python, "argv"));
        assert_eq!(Some(i128::from(rust.timeout_sec)), python.get("timeout_sec").and_then(Value::as_int));
        assert_eq!(rust.stdout_report, flag(python, "stdout_report"));
        assert_eq!((rust.sk, rust.en), (text(python, "sk"), text(python, "en")));
        let requires = rust.requires.map(|r| if r == Requires::Battery { "battery" } else { "winget" });
        assert_eq!(requires, python.get("requires").and_then(Value::as_str));
    }
}

#[test]
fn the_diagnostics_readme_is_the_same() {
    for case in cases("readmes") {
        let result = |row: &Value| {
            let Value::Seq(row) = row else { panic!("{row:?}") };
            let field = |n: usize| row[n].as_str().unwrap();
            let status = match field(1) {
                "ok" => Status::Ok,
                "skipped" => Status::Skipped,
                "failed" => Status::Failed,
                _ => Status::Timeout,
            };
            let arcname = DIAGNOSTIC_REPORTS.iter().find(|s| s.arcname == field(0)).unwrap().arcname;
            DiagnosticResult { arcname, status, detail: field(2).to_owned() }
        };
        let results: Vec<_> = list(&case, "results").iter().map(result).collect();
        let readme = diagnostics_readme(
            &results,
            text(&case, "host"),
            text(&case, "run"),
            text(&case, "created"),
            flag(&case, "dry_run"),
            flag(&case, "redacted"),
        );
        assert_eq!(readme, text(&case, "text"));
    }
}

/// This PC: its real names, and every Windows report but the two slow ones.
#[test]
fn this_pc_gives_the_same_package() {
    for case in cases("live") {
        let names = LocalNames::read().unwrap();
        println!("{names:?}");
        let lower = |names: Vec<String>| names.iter().map(|n| n.trim().to_lowercase()).collect::<Vec<_>>();
        let (people, hosts) = (lower(names.people.clone()), lower(names.hosts.clone()));
        for name in lower(strings(&case, "people")) {
            assert!(people.contains(&name), "{name} would not be masked");
        }
        for name in lower(strings(&case, "hosts")) {
            assert!(hosts.contains(&name), "{name} would not be masked");
        }

        let quick: Vec<_> =
            DIAGNOSTIC_REPORTS.into_iter().filter(|s| !["msinfo32", "dxdiag"].contains(&s.argv[0])).collect();
        let rust = pack(&case, &names, &quick).unwrap();
        let python = unpack(Path::new(text(&case, "zip")));
        let listed = |files: &[(String, Vec<u8>)]| {
            files.iter().map(|(name, data)| format!("{name}: {} bytes", data.len())).collect::<Vec<_>>()
        };
        println!("Rust:   {:?}\nPython: {:?}", listed(&rust), listed(&python));
        // What happened to each report: the same words, apart from the time.
        let readme = |files: &[(String, Vec<u8>)]| {
            let (_, data) = files.iter().find(|(name, _)| name == "diagnostics/README.txt").unwrap();
            let text = String::from_utf8(data.clone()).unwrap();
            text.lines().filter(|line| !line.contains("Created:")).collect::<Vec<_>>().join("\n")
        };
        assert_eq!(readme(&rust), readme(&python));
        assert_eq!(rust.len(), python.len());
        for (rust, python) in rust.iter().zip(&python) {
            if rust.0 == "diagnostics/ipconfig.txt" {
                // The lease moves with the clock.
                let lines = |data: &[u8]| {
                    let text = String::from_utf8_lossy(data).into_owned();
                    text.lines().filter(|l| !l.contains("Lease")).map(str::to_owned).collect::<Vec<_>>()
                };
                assert_eq!(lines(&rust.1), lines(&python.1));
            } else if rust.0.starts_with("diagnostics/") && !rust.0.ends_with("README.txt") {
                // Written at another moment (uptime, free memory, times): there in both, not empty.
                assert_eq!(rust.0, python.0);
                assert!(!rust.1.is_empty());
            } else if rust.0 != "diagnostics/README.txt" {
                assert_same_file(rust, python, &case);
            }
        }
    }
}

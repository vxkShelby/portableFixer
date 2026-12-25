//! The visits log and the client-data purge against the real Python code:
//! `scripts/rust_visits_oracle.py` writes what Python does with made-up state
//! folders and leaves an untouched copy of each for this test to purge.
//! Skipped without PFX_VISITS_ORACLE, except where PFX_REQUIRE_ORACLE=1.
//! Windows only: junctions, local time, CRLF.
#![cfg(windows)]

use pfx_app::json;
use pfx_app::retention::{describe, find_artefacts, purge, Artefact};
use pfx_app::visits::{collect_visits, csv_text, html_text, parse_since};
use pfx_core::value::Value;
use std::fs::{rename, File, OpenOptions};
use std::os::windows::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

fn cases(section: &str) -> Vec<Value> {
    let Some(path) = std::env::var_os("PFX_VISITS_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_VISITS_ORACLE is not set");
        eprintln!("skipped: PFX_VISITS_ORACLE is not set (scripts/rust_visits_oracle.py)");
        return Vec::new();
    };
    let oracle = json::loads(&std::fs::read_to_string(path).unwrap()).unwrap();
    let cases = list(&oracle, section).to_vec();
    assert!(!cases.is_empty());
    println!("{section}: {} cases", cases.len());
    cases
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) => items,
        other => panic!("{key}: {other:?}"),
    }
}

fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}

fn string(text: impl Into<String>) -> Value {
    Value::Str(text.into())
}

#[test]
fn the_visits_files_have_the_same_bytes() {
    for case in cases("visits") {
        let (reports, language) = (text(&case, "reports").unwrap(), text(&case, "language").unwrap());
        let redact = case.get("redact") == Some(&Value::Bool(true));
        let rows = collect_visits(Path::new(reports), text(&case, "since"), redact);
        let (csv, html) = (csv_text(&rows, language), html_text(&rows, language));
        // Row by row first: a difference in 3000 rows is unreadable as a whole.
        for (rust, python) in csv.split('\n').zip(text(&case, "csv").unwrap().split('\n')) {
            assert_eq!(rust, python, "{reports}");
        }
        assert!(Some(csv.as_str()) == text(&case, "csv"), "{reports}: CSV");
        assert!(Some(html.as_str()) == text(&case, "html"), "{reports}: HTML");
    }
}

#[test]
fn since_is_read_alike() {
    for case in cases("since") {
        let python = text(&case, "date").ok_or_else(|| text(&case, "error").unwrap());
        let rust = parse_since(text(&case, "text").unwrap());
        assert_eq!(rust.as_deref().map_err(String::as_str), python, "{case:?}");
    }
}

/// Every path under `top`, no link entered.
fn tree(top: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    for entry in std::fs::read_dir(top).unwrap() {
        let path = entry.unwrap().path();
        if path.symlink_metadata().unwrap().is_dir() {
            found.extend(tree(&path));
        }
        found.push(path);
    }
    found
}

#[test]
fn the_same_client_data_is_listed_and_deleted() {
    for case in cases("purge") {
        let top = text(&case, "top").unwrap();
        // Once more with repr()'s doubled backslashes, for the error texts.
        let shown = |t: String| string(t.replace(&top.replace('\\', r"\\"), "<top>").replace(top, "<top>"));
        let path_shown = |p: &PathBuf| shown(p.display().to_string());
        let top = Path::new(top);
        let option = case.get("option").unwrap();
        let stick = option.get("no_stick").is_none().then(|| top.join("stick"));
        let days = option.get("days").and_then(Value::as_int).map(|d| d as i64);
        let now = case.get("now").and_then(Value::as_int).unwrap() as i64 * 1_000_000;
        let found = find_artefacts(&top.join("state"), stick.as_deref(), days, text(option, "pc"), now);
        let listed: Vec<Value> = found
            .iter()
            .map(|a| {
                let when = Value::Int((a.when / 1000).into());
                let size = Value::Int(a.size.into());
                Value::Seq(vec![path_shown(&a.path), string(&a.hostname), size, when, shown(describe(a))])
            })
            .collect();
        assert_eq!(listed, list(&case, "listed"), "{option:?}");

        // As Python's open(): others may read and write it, not delete it.
        let held = text(option, "held")
            .map(|file| OpenOptions::new().read(true).share_mode(3).open(top.join(file.replace('/', "\\"))).unwrap());
        let (deleted, failed) = purge(&found);
        drop::<Option<File>>(held);
        assert_eq!(deleted.iter().map(path_shown).collect::<Vec<_>>(), list(&case, "deleted"), "{option:?}");
        let failed: Vec<Value> =
            failed.into_iter().map(|(p, why)| Value::Seq(vec![path_shown(&p), shown(why)])).collect();
        assert_eq!(failed, list(&case, "failed"), "{option:?}");
        let mut left: Vec<String> = tree(top).iter().map(|p| path_shown(p).as_str().unwrap().to_owned()).collect();
        left.sort();
        assert_eq!(left.into_iter().map(Value::Str).collect::<Vec<_>>(), list(&case, "left"), "{option:?}");
    }
}

/// A folder that became a junction after the listing: nothing is deleted
/// behind it, whether it is the data folder or one above it.
#[test]
fn a_folder_swapped_after_the_listing_is_left_alone() {
    for (number, case) in cases("swap").iter().enumerate() {
        let top = Path::new(case.as_str().unwrap());
        let above = number == 1;
        let state = top.join(if above { "link" } else { "state" });
        let found: Vec<Artefact> = find_artefacts(&state, None, None, None, 0);
        let reports = found.iter().filter(|a| a.root.ends_with("Reports")).count();
        assert!(reports > 3 && reports < found.len());
        let before = tree(&top.join("other")).len();
        if above {
            rename(&state, top.join("old-link")).unwrap();
            rename(top.join("other-link"), &state).unwrap();
        } else {
            rename(state.join("Reports"), top.join("old-reports")).unwrap();
            rename(top.join("reports-link"), state.join("Reports")).unwrap();
        }
        let (deleted, failed) = purge(&found);
        assert_eq!(failed.len(), if above { found.len() } else { reports });
        assert_eq!(deleted.len() + failed.len(), found.len());
        assert_eq!(tree(&top.join("other")).len(), before);
    }
}

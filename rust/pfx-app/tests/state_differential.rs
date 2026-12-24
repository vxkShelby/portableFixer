//! Settings, state-folder search and the Apps & Features version against the
//! real Python code: `scripts/rust_state_oracle.py` records what Python does
//! with each case. Skipped without PFX_STATE_ORACLE, except where
//! PFX_REQUIRE_ORACLE=1. Windows only: the cases hold Windows paths.
#![cfg(windows)]

use base64::engine::{general_purpose::STANDARD, Engine};
use pfx_app::install_registry::sync_with;
use pfx_app::settings::{load_settings, save_settings, settings_path, Settings, PRESETS};
use pfx_app::state::resolve_writable_base_dir;
use pfx_core::pyjson;
use pfx_core::value::Value;
use pfx_core::win::Hive;
use std::path::Path;

/// The cases of one section, None when there is no oracle.
fn cases(section: &str) -> Option<Vec<Value>> {
    let Some(path) = std::env::var_os("PFX_STATE_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_STATE_ORACLE is not set");
        eprintln!("skipped: PFX_STATE_ORACLE is not set (scripts/rust_state_oracle.py)");
        return None;
    };
    let oracle = pyjson::loads(&std::fs::read_to_string(path).unwrap()).unwrap();
    let cases = list(&oracle, section).to_vec();
    assert!(!cases.is_empty());
    println!("{section}: {} cases", cases.len());
    Some(cases)
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) => items,
        other => panic!("{key}: {other:?}"),
    }
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap()
}

fn flag(value: &Value, key: &str) -> bool {
    value.get(key) == Some(&Value::Bool(true))
}

/// Every field is in the saved file, so equal bytes mean equal values, and
/// Python reads back from Rust's file what it reads from its own.
#[test]
fn settings_are_read_and_saved_like_python() {
    let Some(cases) = cases("settings") else { return };
    let base = std::env::temp_dir().join(format!("pfx-settings-{}", std::process::id()));
    let path = settings_path(&base);
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    let mut different = Vec::new();
    for case in &cases {
        std::fs::write(&path, STANDARD.decode(text(case, "file")).unwrap()).unwrap();
        save_settings(&base, &load_settings(&base)).unwrap();
        let (rust, python) = (std::fs::read(&path).unwrap(), STANDARD.decode(text(case, "saved")).unwrap());
        if rust != python {
            let line = rust.split(|b| *b == b'\n').zip(python.split(|b| *b == b'\n')).find(|(r, p)| r != p);
            different.push(format!(
                "{}: {:?}",
                text(case, "name"),
                line.map(|(r, p)| (String::from_utf8_lossy(r), String::from_utf8_lossy(p)))
            ));
        }
    }
    let left: Vec<_> = std::fs::read_dir(path.parent().unwrap()).unwrap().map(|f| f.unwrap().file_name()).collect();
    std::fs::remove_dir_all(&base).unwrap();
    assert!(different.is_empty(), "{} differ (Rust, Python):\n{}", different.len(), different.join("\n"));
    assert_eq!(left, ["settings.json"]);
}

#[test]
fn the_built_in_presets_are_the_same() {
    let Some(cases) = cases("presets") else { return };
    let strings = |ids: &[&str]| Value::Seq(ids.iter().map(|id| Value::Str((*id).into())).collect());
    let rust: Vec<Value> =
        PRESETS.iter().map(|(name, ids)| Value::Seq(vec![Value::Str((*name).into()), strings(ids)])).collect();
    assert_eq!(rust, cases);
}

#[test]
fn another_pc_starts_in_dry_run() {
    let Some(cases) = cases("hosts") else { return };
    for case in cases {
        let mut settings =
            Settings { dry_run: flag(&case, "dry_run"), last_host: text(&case, "last").into(), ..Settings::default() };
        assert_eq!(settings.start_on_host(text(&case, "host")), flag(&case, "switched"), "{case:?}");
        let after = [Value::Bool(settings.dry_run), Value::Str(settings.last_host)];
        assert_eq!(after, list(&case, "after"), "{case:?}");
    }
}

#[test]
fn the_state_folder_is_the_same() {
    let Some(cases) = cases("state_dirs") else { return };
    for case in cases {
        let env = case.get("env").unwrap();
        let found = resolve_writable_base_dir(Path::new(text(&case, "base")), &|name| {
            env.get(name).and_then(Value::as_str).map(Into::into)
        });
        match found {
            Ok((dir, fallback)) => {
                assert_eq!(
                    (dir.to_str().unwrap(), fallback),
                    (text(&case, "dir"), flag(&case, "fallback")),
                    "{case:?}"
                );
                assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 0, "a probe file is left in {}", dir.display());
            }
            Err(error) => assert_eq!(error, text(&case, "error"), "{case:?}"),
        }
    }
}

#[test]
fn the_same_uninstall_entries_get_the_version() {
    let Some(cases) = cases("registry") else { return };
    let name = |hive| match hive {
        Hive::CurrentUser => "HKCU",
        Hive::LocalMachine => "HKLM",
        Hive::Users => "HKU",
    };
    for case in cases {
        let (entries, refused) = (case.get("entries").unwrap(), list(&case, "refused"));
        let mut writes = Vec::new();
        let changed = sync_with(
            Path::new(text(&case, "install")),
            "2.0",
            case.get("sid").and_then(Value::as_str),
            |hive, _| match entries.get(name(hive))? {
                Value::Seq(entry) => Some((entry[0].as_str().map(str::to_owned), entry[1].as_str().map(str::to_owned))),
                other => panic!("{other:?}"),
            },
            |hive, key| {
                let hive = Value::Str(name(hive).into());
                let allowed = !refused.contains(&hive);
                if allowed {
                    writes.push(Value::Seq(vec![hive, Value::Str(key.into())]));
                }
                allowed
            },
        );
        assert_eq!(case.get("changed"), Some(&Value::Int(changed as i128)), "{case:?}");
        assert_eq!(writes, list(&case, "writes"), "{case:?}");
    }
}

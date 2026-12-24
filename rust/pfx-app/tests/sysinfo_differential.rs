//! The snapshot and the static system information against the real Python
//! code: `scripts/rust_sysinfo_oracle.py` records what Python does with each
//! case and what it measures on this PC. Skipped without PFX_SYSINFO_ORACLE,
//! except where PFX_REQUIRE_ORACLE=1. Windows only.
#![cfg(windows)]

use base64::engine::{general_purpose::STANDARD, Engine};
use pfx_app::json;
use pfx_app::snapshot::{compare_snapshots, new_autostart_entries};
use pfx_app::sysinfo::{
    autostart_inventory, count_startup_entries, default_temp_dirs, os_name, parse_hardware, static_info, take_snapshot,
    walk_folder_size, Budgets,
};
use pfx_core::value::Value;
use pfx_core::win::{Hive, RegistryValue};
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::time::Duration;

const NO_LIMIT: Duration = Duration::from_secs(60);

/// What changes between the Python and the Rust measurement; every other
/// field of the snapshot must be equal.
const CHANGING: [&str; 10] = [
    "taken_at",
    "free_gb",
    "temp_user_mb",
    "temp_user_files",
    "temp_user_complete",
    "temp_windows_mb",
    "temp_windows_files",
    "temp_windows_complete",
    "mem_available_mb",
    "snapshot_ms",
];

fn cases(section: &str) -> Vec<Value> {
    let Some(path) = std::env::var_os("PFX_SYSINFO_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_SYSINFO_ORACLE is not set");
        eprintln!("skipped: PFX_SYSINFO_ORACLE is not set (scripts/rust_sysinfo_oracle.py)");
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

fn or_null<T>(value: Option<T>, to: impl Fn(T) -> Value) -> Value {
    value.map_or(Value::Null, to)
}

fn strings(items: Vec<String>) -> Value {
    Value::Seq(items.into_iter().map(Value::Str).collect())
}

fn lookup(env: &Value, name: &str) -> Option<OsString> {
    text(env, name).map(Into::into)
}

#[test]
fn snapshots_are_compared_alike() {
    for case in cases("compare") {
        let (before, after) = (case.get("before").unwrap(), case.get("after").unwrap());
        let rows = compare_snapshots(before, after).into_iter().map(|row| {
            let fields = [
                ("key", string(row.key)),
                ("label_key", string(row.label_key)),
                ("before", Value::Str(row.before)),
                ("after", Value::Str(row.after)),
                ("delta", or_null(row.delta, Value::Str)),
                ("delta_value", or_null(row.delta_value, |value| value)),
                ("trend", or_null(row.trend, string)),
                ("lower_bound", Value::Bool(row.lower_bound)),
            ];
            Value::Map(fields.into_iter().map(|(key, value)| (string(key), value)).collect())
        });
        assert_eq!(Some(&Value::Seq(rows.collect())), case.get("rows"), "{before:?} {after:?}");
        let new = or_null(new_autostart_entries(before, after), strings);
        assert_eq!(Some(&new), case.get("new_autostart"), "{before:?} {after:?}");
    }
}

#[test]
fn startup_entries_are_counted_alike() {
    for case in cases("startup") {
        let keys = case.get("keys").unwrap();
        let count = count_startup_entries(|hive, key| {
            let hive = if hive == Hive::CurrentUser { "HKCU" } else { "HKLM" };
            let values = match keys.get(&format!(r"{hive}\{key}")).unwrap() {
                Value::Null => return None,
                Value::Seq(values) => values.as_slice(),
                _ => &[], // "missing"
            };
            let value = |pair: &Value| {
                let Value::Seq(pair) = pair else { panic!("{pair:?}") };
                let (kind, data) = match &pair[1] {
                    Value::Str(text) => (1, text.encode_utf16().flat_map(u16::to_le_bytes).collect()),
                    Value::Int(number) => (4, (*number as u32).to_le_bytes().to_vec()),
                    bytes => (3, STANDARD.decode(text(bytes, "b64").unwrap()).unwrap()),
                };
                RegistryValue { name: pair[0].as_str().unwrap().to_owned(), kind, data }
            };
            Some(values.iter().map(value).collect())
        });
        assert_eq!(Some(&or_null(count, |n| Value::Int(n as i128))), case.get("count"), "{case:?}");
    }
}

#[test]
fn powershell_answers_are_read_alike() {
    for case in cases("hardware") {
        let (speed, disks) = parse_hardware(text(&case, "speed").unwrap(), text(&case, "health").unwrap());
        let result = [or_null(speed, |n| Value::Int(n.into())), or_null(disks, Value::Str)];
        assert_eq!(result, list(&case, "result"), "{case:?}");
    }
}

#[test]
fn windows_gets_the_same_name() {
    for case in cases("os_names") {
        let [product, build, display] = ["ProductName", "CurrentBuildNumber", "DisplayVersion"].map(|k| text(&case, k));
        assert_eq!(Some(os_name(product, build, display).as_str()), text(&case, "os_name"), "{case:?}");
    }
}

#[test]
fn the_temp_folders_are_the_same() {
    for case in cases("temp_dirs") {
        let (user, windows) = default_temp_dirs(&|name| lookup(case.get("env").unwrap(), name));
        let shown = |dir: Option<PathBuf>| or_null(dir, |dir| string(dir.to_str().unwrap()));
        assert_eq!([shown(user), shown(windows)], list(&case, "dirs"), "{case:?}");
    }
}

#[test]
fn folders_are_walked_alike() {
    for case in cases("walks") {
        let limit = case.get("limit").and_then(Value::as_int).unwrap() as usize;
        let found = walk_folder_size(Path::new(text(&case, "path").unwrap()), NO_LIMIT, limit);
        let result = or_null(found, |found| {
            Value::Seq(vec![
                Value::Int(found.size_bytes.into()),
                Value::Int(found.files.into()),
                Value::Bool(found.complete),
            ])
        });
        assert_eq!(Some(&result), case.get("result"), "{case:?}");
    }
}

#[test]
fn autostart_is_listed_alike() {
    for case in cases("inventory") {
        let env = case.get("env").unwrap();
        let names = autostart_inventory(&|name| lookup(env, name), NO_LIMIT).unwrap();
        assert_eq!(Some(&strings(names)), case.get("names"));
        assert_eq!(autostart_inventory(&|name| lookup(env, name), Duration::ZERO), None, "a partial list is no list");
    }
}

/// The real probes of both engines on this PC.
#[test]
fn this_pc_measures_the_same() {
    for case in cases("live") {
        let python = case.get("snapshot").unwrap();
        let budgets = Budgets { recycle_bin: NO_LIMIT, inventory: NO_LIMIT, ..Budgets::default() };
        let rust = take_snapshot(&|name| std::env::var_os(name), python.get("checks"), &budgets);
        println!("Python: {python:?}\nRust:   {rust:?}");
        let (Value::Map(python), Value::Map(rust)) = (python, &rust) else { panic!() };
        assert_eq!(rust.len(), python.len());
        for ((key, rust), (python_key, python)) in rust.iter().zip(python) {
            assert_eq!(key, python_key);
            if CHANGING.contains(&key.as_str().unwrap()) {
                // The same kind of answer: a number stays a number, unknown stays unknown.
                assert_eq!(std::mem::discriminant(rust), std::mem::discriminant(python), "{key:?}");
            } else {
                assert_eq!(rust, python, "{key:?}");
            }
        }

        // Hosted runners are elevated: the test-only opt-out.
        pfx_core::exec::allow_elevated_for_tests();
        let info = static_info();
        println!("{info:?}");
        let fields = [
            ("os_name", Value::Str(info.os_name)),
            ("cpu_name", Value::Str(info.cpu_name)),
            ("cpu_cores", Value::Int(info.cpu_cores.into())),
            ("local_ip", Value::Str(info.local_ip)),
            ("ram_speed_mhz", or_null(info.ram_speed_mhz, |n| Value::Int(n.into()))),
            ("disk_health_summary", or_null(info.disk_health_summary, Value::Str)),
        ];
        let rust = Value::Map(fields.into_iter().map(|(key, value)| (string(key), value)).collect());
        assert_eq!(Some(&rust), case.get("static"));
    }
}

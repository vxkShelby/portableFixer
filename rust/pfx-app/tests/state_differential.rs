//! Settings, state-folder search, the Apps & Features version, the restore
//! point and the registry backup against the real Python code: `scripts/rust_state_oracle.py` records what Python does
//! with each case. Skipped without PFX_STATE_ORACLE, except where
//! PFX_REQUIRE_ORACLE=1. Windows only: the cases hold Windows paths.
#![cfg(windows)]

use base64::engine::{general_purpose::STANDARD, Engine};
use pfx_app::install_registry::sync_with;
use pfx_app::safety::{
    backup_dir, command_text, create_restore_point_with, hive_bytes, parse_restore_point_output, restore_point_command,
    save_hives, Finished, RestorePoint, RunError, RunResult, Throttle,
};
use pfx_app::settings::{load_settings, save_settings, settings_path, Settings, PRESETS};
use pfx_app::state::resolve_writable_base_dir;
use pfx_core::pyjson;
use pfx_core::value::Value;
use pfx_core::win::Hive;
use std::path::Path;
use std::time::{Duration, UNIX_EPOCH};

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

/// Every field is in the saved file (no `rust_engine`: on), so equal bytes mean equal values, and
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
                let entries = Value::Int(std::fs::read_dir(&dir).unwrap().count() as i128);
                assert_eq!(Some(&entries), case.get("entries"), "a probe file is left in {}", dir.display());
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

fn number(value: &Value, key: &str) -> i64 {
    value.get(key).and_then(Value::as_int).unwrap() as i64
}

fn bytes(value: &Value, key: &str) -> Vec<u8> {
    STANDARD.decode(text(value, key)).unwrap()
}

fn strings(items: &[Value]) -> Vec<&str> {
    items.iter().map(|item| item.as_str().unwrap()).collect()
}

/// How a fake process ended: an exit code, "timeout" or why it did not start.
fn ended(end: &Value, finished: Finished) -> RunResult {
    match end {
        Value::Int(code) => Ok(Finished { exit_code: *code as i64, ..finished }),
        Value::Str(why) if why == "timeout" => Err(RunError::TimedOut(Vec::new())),
        Value::Str(why) => Err(RunError::NotStarted(why.clone())),
        other => panic!("{other:?}"),
    }
}

/// `parse_restore_point_output`'s dict; {} = None.
fn point(value: &Value) -> Option<RestorePoint> {
    value.get("sequence_number")?;
    Some(RestorePoint {
        sequence_number: number(value, "sequence_number"),
        creation_time: text(value, "creation_time").into(),
        description: text(value, "description").into(),
    })
}

#[test]
fn the_restore_point_command_is_the_same() {
    let Some(cases) = cases("restore_commands") else { return };
    for case in cases {
        assert_eq!(restore_point_command(text(&case, "description")), text(&case, "command"));
    }
}

#[test]
fn the_created_restore_point_is_read_alike() {
    let Some(cases) = cases("restore_outputs") else { return };
    for case in cases {
        assert_eq!(parse_restore_point_output(text(&case, "stdout")), point(case.get("point").unwrap()), "{case:?}");
    }
}

#[test]
fn a_restore_point_run_ends_alike_and_the_limit_is_put_back() {
    let Some(cases) = cases("restore_runs") else { return };
    // null = refused, [] = not set, [[type, bytes]].
    let throttle = |value: &Value| -> Option<Throttle> {
        let Value::Seq(items) = value else { return None };
        Some(items.first().map(|item| {
            let Value::Seq(item) = item else { panic!("{item:?}") };
            (item[0].as_int().unwrap() as u32, STANDARD.decode(item[1].as_str().unwrap()).unwrap())
        }))
    };
    for case in cases {
        let state = std::cell::RefCell::new(throttle(case.get("before").unwrap()));
        let mut writes = Vec::new();
        let result = create_restore_point_with(
            "d",
            |argv, timeout| {
                assert!(argv[0].ends_with(r"\powershell.exe"), "{argv:?}");
                assert_eq!(argv[1..], strings(list(&case, "args")));
                assert_eq!(timeout.as_secs() as i64, number(&case, "timeout"));
                *state.borrow_mut() = throttle(case.get("after").unwrap());
                let (stdout, stderr) = (bytes(&case, "stdout"), bytes(&case, "stderr"));
                ended(
                    case.get("end").unwrap(),
                    Finished { exit_code: 0, stdout, stderr, cancelled: flag(&case, "cancel") },
                )
            },
            || state.borrow().clone(),
            |value| writes.push(Some(value.clone())),
        );
        assert_eq!(
            (result.success, result.detail.as_str(), result.cancelled, result.point),
            (
                flag(&case, "success"),
                text(&case, "detail"),
                flag(&case, "cancelled"),
                point(case.get("point").unwrap())
            ),
            "{case:?}"
        );
        assert_eq!(writes, list(&case, "writes").iter().map(throttle).collect::<Vec<_>>(), "{case:?}");
    }
}

#[test]
fn a_registry_backup_gets_the_same_new_folder() {
    let Some(cases) = cases("hive_dirs") else { return };
    for case in cases {
        let now = UNIX_EPOCH + Duration::from_secs(number(&case, "seconds") as u64);
        let dir = backup_dir(Path::new(text(&case, "base")), text(&case, "run_id"), now);
        assert_eq!((dir.to_str().unwrap(), command_text(&dir).as_str()), (text(&case, "dir"), text(&case, "text")));
    }
}

#[test]
fn the_registry_backup_size_is_the_same() {
    let Some(cases) = cases("hive_sizes") else { return };
    let config = std::env::temp_dir().join(format!("pfx-config-{}", std::process::id()));
    for case in cases {
        std::fs::create_dir_all(&config).unwrap();
        let Some(Value::Map(sizes)) = case.get("sizes") else { panic!("{case:?}") };
        for (hive, size) in sizes {
            std::fs::write(config.join(hive.as_str().unwrap()), vec![0u8; size.as_int().unwrap() as usize]).unwrap();
        }
        let total = hive_bytes(&config).map_or(Value::Null, |total| Value::Int(total.into()));
        std::fs::remove_dir_all(&config).unwrap();
        assert_eq!(Some(&total), case.get("total"), "{case:?}");
    }
}

#[test]
fn a_registry_backup_ends_alike_and_leaves_no_half_backup() {
    let Some(cases) = cases("hive_runs") else { return };
    for case in cases {
        let dest = Path::new(text(&case, "dest"));
        let parent = dest.parent().unwrap();
        let (blocked, before) = (flag(&case, "blocked"), strings(list(&case, "before")));
        if blocked {
            std::fs::write(parent, "x").unwrap();
        } else if !before.is_empty() {
            std::fs::create_dir_all(dest).unwrap();
        }
        for name in before {
            std::fs::write(dest.join(name), "x").unwrap();
        }
        let (mut calls, mut ends) = (Vec::new(), list(&case, "ends").iter());
        let result = save_hives(dest, |argv, timeout| {
            let args = Value::Seq(argv.iter().map(|arg| Value::Str(arg.clone())).collect());
            calls.push(Value::Seq(vec![args, Value::Int(timeout.as_secs().into())]));
            let Some(Value::Seq(end)) = ends.next() else { panic!("a third call: {argv:?}") };
            if end[1] == Value::Bool(true) {
                std::fs::write(&argv[3], "regf").unwrap();
            }
            ended(&end[0], Finished::default())
        });
        let after = std::fs::read_dir(dest).ok().map(|files| {
            let mut names: Vec<_> = files.map(|file| file.unwrap().file_name().into_string().unwrap()).collect();
            names.sort();
            Value::Seq(names.into_iter().map(Value::Str).collect())
        });
        if blocked {
            std::fs::remove_file(parent).unwrap();
        } else {
            let _ = std::fs::remove_dir_all(parent);
        }
        // Windows' own message is worded differently after the folder's name.
        let detail = |text: &str| if blocked { text.split(": ").next().unwrap().to_owned() } else { text.to_owned() };
        assert_eq!(
            (result.success, detail(&result.detail), result.dest_dir.as_path()),
            (flag(&case, "success"), detail(text(&case, "detail")), dest),
            "{case:?}"
        );
        let files: Vec<_> = result.files.iter().map(|file| file.to_str().unwrap()).collect();
        assert_eq!(files, strings(list(&case, "files")), "{case:?}");
        assert_eq!(calls, list(&case, "calls"), "{case:?}");
        assert_eq!(Some(&after.unwrap_or(Value::Null)), case.get("after"), "{case:?}");
    }
}

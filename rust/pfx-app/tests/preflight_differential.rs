//! The pre-flight check and the panel safety rules against the real Python
//! code: `scripts/rust_preflight_oracle.py` records what Python decides for
//! each generated case. Skipped without PFX_PREFLIGHT_ORACLE, except where
//! PFX_REQUIRE_ORACLE=1.

use pfx_app::preflight::*;
use pfx_core::catalog::load_module;
use pfx_core::model::{ActionDef, ModuleDef};
use pfx_core::output::parse_verdicts;
use pfx_core::pyjson;
use pfx_core::value::Value;
use std::cell::RefCell;
use std::collections::HashMap;
use std::path::Path;

/// One section of the oracle, None when there is none.
fn section(name: &str) -> Option<Value> {
    let Some(path) = std::env::var_os("PFX_PREFLIGHT_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_PREFLIGHT_ORACLE is not set");
        eprintln!("skipped: PFX_PREFLIGHT_ORACLE is not set (scripts/rust_preflight_oracle.py)");
        return None;
    };
    let oracle = pyjson::loads(&std::fs::read_to_string(path).unwrap()).unwrap();
    Some(oracle.get(name).unwrap().clone())
}

fn items(value: &Value) -> &[Value] {
    match value {
        Value::Seq(items) => items,
        other => panic!("not a list: {other:?}"),
    }
}

fn list<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    items(value.get(key).unwrap())
}

/// "" for null or a missing key.
fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or_default()
}

fn flag(value: &Value) -> Option<bool> {
    match value {
        Value::Bool(b) => Some(*b),
        Value::Null => None,
        other => panic!("not a bool: {other:?}"),
    }
}

fn number(value: &Value) -> usize {
    value.as_int().unwrap() as usize
}

fn byte(value: &Value) -> Option<u8> {
    value.as_int().map(|n| n as u8)
}

fn strings(value: &Value) -> Option<Vec<String>> {
    (*value != Value::Null).then(|| items(value).iter().map(|v| v.as_str().unwrap().to_owned()).collect())
}

fn seq<'a>(texts: impl IntoIterator<Item = &'a str>) -> Value {
    Value::Seq(texts.into_iter().map(|t| Value::Str(t.into())).collect())
}

fn profile(value: &Value) -> BatchProfile {
    let fields = items(value);
    let on = |i: usize| flag(&fields[i]).unwrap();
    BatchProfile {
        changes_system: on(0),
        needs_admin: on(1),
        long_or_reboot: on(2),
        servicing: on(3),
        stresses_disk: on(4),
        needs_internet: number(&fields[5]),
        bitlocker_sensitive: number(&fields[6]),
    }
}

#[test]
fn the_same_batch_and_probes_give_the_same_issues() {
    let Some(decisions) = section("decisions") else { return };
    let Some(Value::Map(values)) = decisions.get("values") else { panic!("no values") };
    let issues = list(&decisions, "issues");
    let same_issue = |rust: &Issue, python: &Value| {
        let severity = if rust.severity == Severity::Blocker { "blocker" } else { "warning" };
        let params = rust.params.iter().map(|(k, v)| (Value::Str((*k).into()), v.clone())).collect();
        rust.code == text(python, "code")
            && severity == text(python, "severity")
            && Some(&Value::Bool(rust.overridable)) == python.get("overridable")
            && Some(&Value::Map(params)) == python.get("params")
            && ["sk", "en", "xx"].iter().all(|lang| rust.text(lang) == text(python.get("text").unwrap(), lang))
    };
    let cases = list(&decisions, "cases");
    let mut different = Vec::new();
    for case in cases {
        let picks: HashMap<&str, &Value> = values
            .iter()
            .zip(list(case, "values"))
            .map(|((name, values), pick)| (name.as_str().unwrap(), &items(values)[number(pick)]))
            .collect();
        let asked = RefCell::new(Vec::new());
        let ask = |name: &'static str| {
            asked.borrow_mut().push(name);
            picks[name]
        };
        let probes = Probes {
            disk_health: Box::new(|| ask("disk_health").as_str().map(parse_verdicts)),
            internet: Box::new(|| flag(ask("internet"))),
            bitlocker_on: Box::new(|| flag(ask("bitlocker_on"))),
            busy_tasks: Box::new(|| strings(ask("busy_tasks"))),
            is_admin: Box::new(|| flag(ask("is_admin"))),
            pending_reboot: Box::new(|| strings(ask("pending_reboot"))),
            system_free_bytes: Box::new(|| ask("system_free_bytes").as_int().map(|n| n as u64)),
            power: Box::new(|| match ask("power") {
                Value::Null => None,
                status => Some(PowerStatus { on_battery: flag(&items(status)[0]), percent: byte(&items(status)[1]) }),
            }),
        };
        let result = run_preflight(&profile(case.get("profile").unwrap()), &probes);
        let expected = list(case, "issues");
        let same = result.issues.len() == expected.len()
            && result.issues.iter().zip(expected).all(|(rust, python)| same_issue(rust, &issues[number(python)]))
            && Some(&seq(result.unknown.iter().copied())) == case.get("unknown")
            && Some(&seq(asked.borrow().iter().copied())) == case.get("asked")
            && result.summary() == text(case, "summary")
            && Some(&Value::Bool(result.hard_blocked())) == case.get("hard_blocked");
        if !same {
            different.push(format!("{case:?}\n  {picks:?}\n  Rust: {result:?}"));
        }
    }
    println!("decisions: {} cases, {} different issues", cases.len(), issues.len());
    assert!(different.is_empty(), "{} differ:\n{}", different.len(), different[..different.len().min(5)].join("\n"));
}

#[test]
fn a_batch_gets_the_same_profile() {
    let Some(oracle) = section("profiles") else { return };
    let modules_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../Modules");
    let (mut modules, errors) = pfx_core::catalog::load_all_modules(&modules_dir, None, &Default::default());
    assert!(errors.is_empty(), "{errors:?}");
    modules.extend(list(&oracle, "made_up").iter().map(|yaml| load_module("m.yaml", yaml.as_str().unwrap()).unwrap()));
    let actions: HashMap<&str, (&ModuleDef, &ActionDef)> =
        modules.iter().flat_map(|m| m.actions.iter().map(move |a| (a.id.as_str(), (m, a)))).collect();
    let cases = list(&oracle, "cases");
    for case in cases {
        let batch: Vec<_> = list(case, "batch").iter().map(|id| actions[id.as_str().unwrap()]).collect();
        assert_eq!(profile_for(batch.iter().copied()), profile(case.get("profile").unwrap()), "{case:?}");
        let changes: Vec<Value> = batch.iter().map(|(_, a)| Value::Bool(changes_system(a))).collect();
        assert_eq!(changes, list(case, "changes"), "{case:?}");
    }
    println!("profiles: {} cases", cases.len());
}

#[test]
fn the_power_status_is_read_the_same() {
    let Some(cases) = section("power") else { return };
    for case in items(&cases) {
        let raw: Vec<u8> = list(case, "raw").iter().filter_map(byte).collect();
        let expected = PowerStatus {
            on_battery: flag(case.get("on_battery").unwrap()),
            percent: byte(case.get("percent").unwrap()),
        };
        assert_eq!(power_from(raw[0], raw[1], raw[2]), expected, "{case:?}");
    }
}

#[test]
fn the_panels_protect_and_match_the_same_programs() {
    let Some(oracle) = section("panels") else { return };
    let env = oracle.get("env").unwrap();
    let env = |name: &str| env.get(name).and_then(Value::as_str).map(Into::into);
    let cases = list(&oracle, "cases");
    let mut different = Vec::new();
    for case in cases {
        let field = |name| text(case, name).to_owned();
        let program = Program {
            name: field("name"),
            publisher: field("publisher"),
            install_location: field("install_location"),
            display_icon: field("display_icon"),
            registry_path: field("registry_path"),
        };
        let images = case.get("images").map(items).unwrap_or_default();
        let processes: Vec<RunningProcess> = (0..)
            .zip(images)
            .map(|(pid, image)| RunningProcess { pid, image: image.as_str().unwrap().into() })
            .collect();
        let reason = protected_reason(&program, text(case, "app_dir"), &env);
        let (location, exe) = program_paths(&program, &env);
        let running: Vec<Value> =
            running_matches(&program, &processes, &env, 1).iter().map(|p| Value::Int(p.pid.into())).collect();
        let same = reason == case.get("reason").and_then(Value::as_str)
            && Some(&seq([location.as_str(), exe.as_str()])) == case.get("paths")
            && running == list(case, "running")
            && Some(&seq(processes.iter().map(RunningProcess::exe_name))) == case.get("exe_names");
        if !same {
            different.push(format!("{case:?}\n  Rust: {reason:?} {location:?} {exe:?} {running:?}"));
        }
    }
    println!("panels: {} cases", cases.len());
    assert!(different.is_empty(), "{} differ:\n{}", different.len(), different[..different.len().min(5)].join("\n"));
}

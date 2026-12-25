//! Differential test against the Python engine (the source of truth).
//!
//! `python scripts/rust_oracle.py oracle <file>` (Windows) dumps what Python
//! builds; this test builds the same from the same inputs and compares
//! every string byte for byte. PFX_ORACLE names the file. Without it the
//! test is skipped, except where PFX_REQUIRE_ORACLE=1 (the Windows CI job),
//! so it cannot be skipped by accident there.

use pfx_core::catalog::{load_all_modules, LoadPolicy};
use pfx_core::exec::{child_environment, machine_folders};
use pfx_core::fold_table::FOLDS;
use pfx_core::model::ActionDef;
use pfx_core::ops::{self, ps_str};
use pfx_core::plan::{self, ExecutionPlan, RunContext, TargetUser, POWERSHELL_FLAGS};
use pfx_core::ps_helpers::helpers_for;
use pfx_core::symptoms;
use pfx_core::value::{parse_yaml, Value};
use serde_json::{json, Value as Json};
use std::collections::HashMap;
use std::path::PathBuf;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn to_value(j: &Json) -> Value {
    match j {
        Json::Null => Value::Null,
        Json::Bool(b) => Value::Bool(*b),
        Json::Number(n) => {
            n.as_i64().map(i128::from).or_else(|| n.as_u64().map(i128::from)).map_or(Value::Null, Value::Int)
        }
        Json::String(s) => Value::Str(s.clone()),
        Json::Array(a) => Value::Seq(a.iter().map(to_value).collect()),
        Json::Object(o) => Value::Map(o.iter().map(|(k, v)| (Value::Str(k.clone()), to_value(v))).collect()),
    }
}

/// Where two JSON values first differ, with context, or None when equal.
fn diff(path: &str, want: &Json, got: &Json) -> Option<String> {
    match (want, got) {
        (Json::Object(w), Json::Object(g)) => {
            let mut keys: Vec<&String> = w.keys().chain(g.keys()).collect();
            keys.sort();
            keys.dedup();
            keys.into_iter().find_map(|k| match (w.get(k), g.get(k)) {
                (Some(a), Some(b)) => diff(&format!("{path}.{k}"), a, b),
                (a, _) => Some(format!("{path}.{k}: only in {}", if a.is_some() { "python" } else { "rust" })),
            })
        }
        (Json::Array(w), Json::Array(g)) if w.len() == g.len() => {
            w.iter().zip(g).enumerate().find_map(|(i, (a, b))| diff(&format!("{path}[{i}]"), a, b))
        }
        (Json::String(w), Json::String(g)) if w != g => {
            let at = w.chars().zip(g.chars()).take_while(|(a, b)| a == b).count();
            let ctx = |s: &str| s.chars().skip(at.saturating_sub(40)).take(100).collect::<String>();
            Some(format!("{path}: strings differ at char {at}\n  python: {:?}\n  rust:   {:?}", ctx(w), ctx(g)))
        }
        _ if want != got => Some(format!("{path}: python {want} != rust {got}")),
        _ => None,
    }
}

fn check(mismatches: &mut Vec<String>, what: &str, want: &Json, got: &Json) {
    mismatches.extend(diff(what, want, got));
}

fn plan_json(plan: &ExecutionPlan) -> Json {
    // What CreateProcess gets, without the program (this machine's path).
    let command_line = plan.args().map(|args| pfx_core::exec::command_line("p", args).split_off("\"p\" ".len()));
    json!({
        "mode": plan.mode,
        "display": plan.display_command,
        "argv": plan.args(),
        "cleanup_argv": plan.cleanup_args(),
        "command_line": command_line,
    })
}

/// `suggest` on every query of the oracle: ids, scores and matched words.
fn check_queries(mismatches: &mut Vec<String>, table: &symptoms::SymptomTable, want: &Json) -> usize {
    check(mismatches, "symptoms.synonyms", &want["synonyms"], &json!(table.synonyms));
    check(mismatches, "symptoms.weak", &want["weak"], &json!(table.weak));
    let queries = want["queries"].as_array().expect("queries");
    for entry in queries {
        let query = entry["query"].as_str().unwrap();
        let got: Vec<Json> =
            symptoms::suggest(table, query).iter().map(|m| json!([m.symptom.id, m.score, m.matched_words])).collect();
        check(mismatches, &format!("suggest({query:?})"), &entry["matches"], &json!(got));
    }
    queries.len()
}

/// `fold_table` and the `\w` of the word pattern, for every code point
/// Python's Unicode version knows (Rust's is newer).
fn check_characters(mismatches: &mut Vec<String>, want: &Json) {
    let mut folds: Vec<(u32, &str)> =
        FOLDS.iter().flat_map(|&(to, from)| from.chars().map(move |c| (c as u32, to))).collect();
    folds.sort();
    check(mismatches, "fold_table", &want["folds"], &json!(folds));
    let ranges = |key: &str| -> Vec<(u32, u32)> { serde_json::from_value(want[key].clone()).expect("ranges") };
    let (word_chars, unassigned) = (ranges("word_chars"), ranges("unassigned"));
    let within = |ranges: &[(u32, u32)], c: u32| {
        let i = ranges.partition_point(|&(_, last)| last < c);
        ranges.get(i).is_some_and(|&(first, _)| first <= c)
    };
    let word = fancy_regex::Regex::new(symptoms::WORD_CHARS).unwrap();
    for c in ('\0'..=char::MAX).filter(|&c| !within(&unassigned, c as u32)) {
        let python = within(&word_chars, c as u32) || symptoms::JOINERS.contains(&c);
        if word.is_match(c.encode_utf8(&mut [0; 4])).unwrap() != python {
            mismatches.push(format!("U+{:04X}: a word character in python: {python}", c as u32));
        }
    }
}

#[test]
fn rust_matches_python_engine() {
    let Ok(path) = std::env::var("PFX_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_REQUIRE_ORACLE is set but PFX_ORACLE is not");
        eprintln!("SKIPPED: set PFX_ORACLE to the output of `python scripts/rust_oracle.py oracle <file>`");
        return;
    };
    let oracle: Json =
        serde_json::from_str(&std::fs::read_to_string(&path).expect("oracle file")).expect("oracle JSON");
    let mut mismatches: Vec<String> = Vec::new();

    // Catalog: every module and action, field by field.
    let (modules, errors) = load_all_modules(&repo_root().join("Modules"), None, &LoadPolicy::default());
    let want_modules = oracle["catalog"]["modules"].as_array().expect("modules");
    check(&mut mismatches, "catalog.errors", &oracle["catalog"]["errors"], &json!(errors));
    check(&mut mismatches, "catalog.module_count", &json!(want_modules.len()), &json!(modules.len()));
    let mut action_count = 0;
    for (want, got) in want_modules.iter().zip(&modules) {
        action_count += got.actions.len();
        check(&mut mismatches, &format!("module {}", got.module_id), want, &serde_json::to_value(got).unwrap());
    }
    let actions: HashMap<&str, &ActionDef> =
        modules.iter().flat_map(|m| &m.actions).map(|a| (a.id.as_str(), a)).collect();

    // Symptoms (error lines carry the file path, so only their number is compared).
    let (table, symptom_errors) =
        symptoms::load(&repo_root().join("Modules").join(symptoms::SYMPTOMS_FILE), Some(&actions));
    check(
        &mut mismatches,
        "symptoms",
        &oracle["symptoms"]["symptoms"],
        &serde_json::to_value(&table.symptoms).unwrap(),
    );
    check(
        &mut mismatches,
        "symptoms.error_count",
        &json!(oracle["symptoms"]["errors"].as_array().unwrap().len()),
        &json!(symptom_errors.len()),
    );

    let matching = &oracle["symptoms"]["matching"];
    let mut queries = check_queries(&mut mismatches, &table, matching);
    check_characters(&mut mismatches, matching);
    let synthetic = &matching["synthetic"];
    let (table, errors) = symptoms::parse(&parse_yaml(synthetic["yaml"].as_str().unwrap()).unwrap()).unwrap();
    check(&mut mismatches, "synthetic symptoms errors", &synthetic["errors"], &json!(errors));
    queries += check_queries(&mut mismatches, &table, synthetic);

    // Plans: every action in every mode the oracle built.
    check(&mut mismatches, "powershell_flags", &oracle["powershell_flags"], &json!(POWERSHELL_FLAGS));
    let tu_json = &oracle["target_user"];
    let tu = TargetUser {
        sid: tu_json["sid"].as_str().unwrap().into(),
        profile: tu_json["profile"].as_str().unwrap().into(),
        admin_protection: tu_json["admin_protection"].as_bool().unwrap(),
    };
    let app_dir = oracle["app_dir"].as_str().unwrap();
    let state_dir = oracle["state_dir"].as_str().unwrap();
    let cases = oracle["plans"].as_array().expect("plans");
    for entry in cases {
        let case = &entry["case"];
        let id = case["action"].as_str().unwrap();
        let mode = case["mode"].as_str().unwrap();
        let what = format!("plan {id} {mode} user={}", case["user"]);
        let Some(action) = actions.get(id) else {
            mismatches.push(format!("{what}: action missing in Rust catalog"));
            continue;
        };
        let user = case["user"].as_bool().unwrap().then_some(&tu);
        let built = match mode {
            "run" | "dry_run" => {
                let item_ids: Vec<String> = case["item_ids"]
                    .as_array()
                    .map(|a| a.iter().map(|v| v.as_str().unwrap().to_owned()).collect())
                    .unwrap_or_default();
                let ctx = RunContext {
                    app_dir,
                    state_dir,
                    run_id: case["run_id"].as_str().unwrap(),
                    target_user: user,
                    temp_protect: case["temp_protect"].as_str(),
                    item_ids: &item_ids,
                    scanners_lib: None,
                };
                plan::prepare_plan(action, mode == "dry_run", &ctx)
            }
            "check" => plan::check_plan(action, user).expect("a check_command"),
            "items" => plan::items_plan(action, user).expect("an items_command"),
            "undo" => {
                let step = plan::undo_step(action.undo_command.as_deref().unwrap_or_default(), user);
                check(&mut mismatches, &what, &entry["undo"], &json!([step]));
                continue;
            }
            other => panic!("unknown oracle mode {other}"),
        };
        match built {
            Ok(p) => check(&mut mismatches, &what, &entry["plan"], &plan_json(&p)),
            Err(e) => mismatches.push(format!("{what}: Rust refused: {e}")),
        }
    }

    // Generators on synthetic input the real catalog does not cover.
    for (i, s) in oracle["ops_synthetic"].as_array().unwrap().iter().enumerate() {
        let op_list = ops::parse_ops(&to_value(&s["ops"])).expect("synthetic ops parse");
        let (command, preview) = ops::build("pf_synthetic", &op_list, "Done - sign out.").expect("build");
        let got =
            json!({ "ops": s["ops"], "command": command, "preview": preview, "check": ops::check_script(&op_list) });
        check(&mut mismatches, &format!("ops_synthetic[{i}]"), s, &got);
    }
    for pair in oracle["ps_str"].as_array().unwrap() {
        let input = pair[0].as_str().unwrap();
        check(&mut mismatches, &format!("ps_str({input:?})"), &pair[1], &json!(ps_str(input)));
    }
    for pair in oracle["helpers_for"].as_array().unwrap() {
        let input = pair[0].as_str().unwrap();
        check(&mut mismatches, &format!("helpers_for({input:?})"), &pair[1], &json!(helpers_for(input)));
    }

    // What a child of an elevated process gets, made from an environment of the oracle's names.
    if cfg!(windows) {
        let want = &oracle["elevated_environment"];
        let names = want["dropped"].as_array().unwrap();
        let current = names.iter().map(|pair| (pair[0].as_str().unwrap().into(), "x".into()));
        let (system32, windows) = (want["system32"].as_str().unwrap(), want["windows"].as_str().unwrap());
        let env = child_environment(current, system32, windows, &machine_folders(windows), true);
        let mut got: HashMap<String, String> =
            env.into_iter().map(|(k, v)| (k.into_string().unwrap(), v.into_string().unwrap())).collect();
        for pair in names {
            let name = pair[0].as_str().unwrap();
            check(&mut mismatches, &format!("dropped {name}"), &pair[1], &json!(got.remove(name).is_none()));
        }
        // Windows ignores the case of a name.
        let got: HashMap<String, String> = got.into_iter().map(|(k, v)| (k.to_uppercase(), v)).collect();
        check(&mut mismatches, "elevated environment", &want["values"], &json!(got));
    }

    println!(
        "differential: {} modules, {action_count} actions, {} plan cases, {} synthetic ops sets, {queries} symptom queries - {} mismatch(es)",
        modules.len(),
        cases.len(),
        oracle["ops_synthetic"].as_array().unwrap().len(),
        mismatches.len()
    );
    for m in mismatches.iter().take(40) {
        println!("MISMATCH {m}");
    }
    assert!(mismatches.is_empty(), "{} mismatch(es) between the Python and Rust engines", mismatches.len());
}

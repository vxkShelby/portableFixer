//! Live differential (Windows): the same plans run by Python's executor
//! (`python scripts/rust_oracle.py live <file>`, PFX_LIVE_ORACLE) and by
//! [`pfx_core::exec`] must give the same exit code, kept lines, shown
//! lines, PFJSON records and state-check answer. Only read-only checks and
//! previews and SAFE actions that read (plus `ipconfig /flushdns`) are in
//! the list; the plans are built by Rust from the same catalog.
//! Skipped without PFX_LIVE_ORACLE, except under PFX_REQUIRE_ORACLE=1.

use pfx_core::catalog::{load_all_modules, LoadPolicy};
use pfx_core::exec::{self, CancelHandle, RunOptions};
use pfx_core::model::ActionDef;
use pfx_core::plan::{self, PlanInputs, RunContext};
use pfx_core::pyjson;
use serde_json::Value as Json;
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::Duration;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn strings(j: &Json) -> Vec<String> {
    j.as_array().expect("array").iter().map(|v| v.as_str().expect("string").to_owned()).collect()
}

#[test]
fn rust_executor_matches_python_live() {
    let Ok(path) = std::env::var("PFX_LIVE_ORACLE") else {
        assert!(
            !(cfg!(windows) && std::env::var_os("PFX_REQUIRE_ORACLE").is_some()),
            "PFX_REQUIRE_ORACLE is set but PFX_LIVE_ORACLE is not"
        );
        eprintln!("SKIPPED: set PFX_LIVE_ORACLE to the output of `python scripts/rust_oracle.py live <file>`");
        return;
    };
    // Hosted runners are elevated: the explicit, test-only opt-out (feature elevated-tests).
    exec::allow_elevated_for_tests();
    let oracle: Json = serde_json::from_str(&std::fs::read_to_string(path).expect("live oracle")).expect("JSON");
    let (modules, _) = load_all_modules(&repo_root().join("Modules"), None, &LoadPolicy::default());
    let actions: HashMap<&str, &ActionDef> =
        modules.iter().flat_map(|m| &m.actions).map(|a| (a.id.as_str(), a)).collect();
    let (state_dir, app_dir) = (oracle["state_dir"].as_str().unwrap(), oracle["app_dir"].as_str().unwrap());
    let mut mismatches = Vec::new();
    let cases = oracle["cases"].as_array().unwrap();
    for case in cases {
        let (kind, name) = (case["kind"].as_str().unwrap(), case["name"].as_str().unwrap());
        let run_id = case["run_id"].as_str().unwrap();
        let mut opts = RunOptions::default();
        let built = match kind {
            "script" => plan::build_execution_plan(name, false, &PlanInputs::default()),
            "check" => {
                opts.inactivity = Some(exec::CHECK_INACTIVITY);
                opts.hard_cap = Some(exec::CHECK_HARD_CAP);
                plan::read_only_plan(actions[name].check_command.as_deref().unwrap(), None)
            }
            _ => {
                let action = actions[name];
                let dry_run = kind == "preview";
                opts.inactivity = action.inactivity_timeout_sec.map(Duration::from_secs);
                opts.hard_cap = action.hard_cap_sec.map(Duration::from_secs);
                if !dry_run {
                    opts.check = action.check_command.as_deref().map(|c| plan::read_only_plan(c, None).unwrap());
                }
                let ctx = RunContext {
                    app_dir,
                    state_dir,
                    run_id,
                    target_user: None,
                    temp_protect: None,
                    item_ids: &[],
                    scanners_lib: None,
                };
                plan::prepare_plan(action, dry_run, &ctx)
            }
        };
        let built = built.expect("plan builds");
        let mut shown = Vec::new();
        let out = exec::run(&built, &opts, &CancelHandle::default(), &mut |l| shown.push(l.to_owned()));
        let pfjson = pyjson::dumps(&pfx_core::value::Value::Seq(out.pfjson.clone()), true);
        let what = format!("{kind} {name}");
        let pairs: [(&str, String, String); 6] = [
            ("exit code", case["exit_code"].to_string(), out.exit_code.to_string()),
            ("captured", format!("{:?}", strings(&case["captured"])), format!("{:?}", out.captured_output)),
            ("shown", format!("{:?}", strings(&case["shown"])), format!("{shown:?}")),
            ("pfjson", case["pfjson"].as_str().unwrap().to_owned(), pfjson),
            (
                "check_state",
                case["check_state"].as_str().unwrap_or("None").to_owned(),
                out.check_state.unwrap_or("None").to_owned(),
            ),
            ("skipped", case["skipped"].to_string(), out.skipped_applied.to_string()),
        ];
        for (field, python, rust) in pairs {
            if python != rust {
                mismatches.push(format!("{what}: {field}\n  python: {python}\n  rust:   {rust}"));
            }
        }
    }
    println!("live differential: {} cases - {} mismatch(es)", cases.len(), mismatches.len());
    for m in &mismatches {
        println!("MISMATCH {m}");
    }
    assert!(mismatches.is_empty(), "{} live mismatch(es)", mismatches.len());
}

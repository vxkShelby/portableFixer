//! Every SAFE action for real, through the elevated gate (P1.3). CI only:
//! `PFX_SAFE_ORACLE` is the output of `rust_oracle.py safe-live` (Python's
//! run), the results go to `PFX_SAFE_RESULTS`, and `rust_oracle.py
//! compare-safe` compares and runs once more what differs. The catalog is a copy of
//! Modules/ signed with a test key and loaded as an elevated process loads it:
//! this test does not use `allow_elevated_for_tests`.
#![cfg(windows)]

use base64::Engine;
use ed25519_dalek::{Signer, SigningKey};
use pfx_core::catalog::{load_all_modules, load_catalog_elevated, LoadPolicy};
use pfx_core::exec::{self, CancelHandle, RunOptions};
use pfx_core::integrity::{sha256_hex, MANIFEST};
use pfx_core::model::{ActionDef, RiskLevel};
use pfx_core::plan::{self, RunContext};
use serde_json::{json, Value as Json};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Copies `from` to `to` and adds a manifest line for each file.
fn copy(from: &Path, to: &Path, rel: &str, manifest: &mut String) {
    std::fs::create_dir_all(to).unwrap();
    for entry in std::fs::read_dir(from).unwrap() {
        let entry = entry.unwrap();
        let name = entry.file_name().into_string().unwrap();
        let (path, rel) = (to.join(&name), format!("{rel}/{name}"));
        if entry.file_type().unwrap().is_dir() {
            copy(&entry.path(), &path, &rel, manifest);
        } else {
            let data = std::fs::read(entry.path()).unwrap();
            manifest.push_str(&format!("{}  {rel}\n", sha256_hex(&data)));
            std::fs::write(path, data).unwrap();
        }
    }
}

/// A folder with a signed copy of Modules/, and the key that verifies it.
fn signed_tree(name: &str) -> (PathBuf, [u8; 32]) {
    // On CI beside the checkout, where Python's copy is: in %TEMP% these 1.2 MB count
    // as C:\Users in disk_space_by_folder_report, and only while Rust runs.
    let base = std::env::var_os("RUNNER_TEMP").map_or_else(std::env::temp_dir, PathBuf::from);
    let root = base.join(format!("pfx-{name}-{}", std::process::id()));
    let mut manifest = format!("#portablefix-version:{}\n", pfx_core::app_version());
    let modules = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../Modules");
    copy(&modules, &root.join("Modules"), "Modules", &mut manifest);
    let key = SigningKey::from_bytes(&[7; 32]);
    let signature = base64::engine::general_purpose::STANDARD.encode(key.sign(manifest.as_bytes()).to_bytes());
    std::fs::create_dir_all(root.join("Data")).unwrap();
    std::fs::write(root.join(MANIFEST), format!("{manifest}ed25519:{signature}\n")).unwrap();
    (root, key.verifying_key().to_bytes())
}

fn context<'a>(app_dir: &'a str, state_dir: &'a str) -> RunContext<'a> {
    RunContext {
        app_dir,
        state_dir,
        run_id: "safe",
        target_user: None,
        temp_protect: None,
        item_ids: &[],
        scanners_lib: None,
    }
}

/// The real gate on this machine's real token: an elevated process runs a
/// SAFE action of a signed catalog and refuses the same action of the same
/// files when nobody verified them. (Not elevated, both run.)
#[test]
fn an_elevated_run_needs_the_signed_catalog() {
    let (root, key) = signed_tree("gate");
    let find = |modules: Vec<pfx_core::model::ModuleDef>| -> ActionDef {
        modules.into_iter().flat_map(|m| m.actions).find(|a| a.id == "tune_power_plan_report").unwrap()
    };
    let signed = find(load_catalog_elevated(&root, true, &[key]).0);
    let unverified = find(load_all_modules(&root.join("Modules"), None, &LoadPolicy::default()).0);
    let dir = root.display().to_string();
    let run = |action: &ActionDef, program: Option<String>| {
        let built = plan::prepare_plan(action, false, &context(&dir, &dir)).unwrap();
        let opts = RunOptions { program, ..Default::default() };
        exec::run(&built, &opts, &CancelHandle::default(), &mut |_| {})
    };
    let out = run(&signed, None);
    assert_eq!(out.exit_code, 0, "{out:?}");
    assert!(!out.captured_output.is_empty());
    let refused = if pfx_core::win::is_elevated() { exec::REFUSED_EXIT_CODE } else { 0 };
    assert_eq!(run(&unverified, None).exit_code, refused);
    assert_eq!(run(&signed, exec::powershell_executable()).exit_code, refused, "another program");
    std::fs::remove_dir_all(&root).unwrap();
}

#[test]
fn every_safe_action_runs_elevated() {
    let Ok(oracle) = std::env::var("PFX_SAFE_ORACLE") else {
        eprintln!("SKIPPED: set PFX_SAFE_ORACLE and PFX_SAFE_RESULTS (rust-safe-live.yml)");
        return;
    };
    let results = std::env::var("PFX_SAFE_RESULTS").expect("PFX_SAFE_RESULTS");
    assert!(pfx_core::win::is_elevated(), "this comparison is about elevated runs");
    let oracle: Json = serde_json::from_str(&std::fs::read_to_string(oracle).unwrap()).unwrap();
    let (root, key) = signed_tree("safe");
    let (modules, errors) = load_catalog_elevated(&root, false, &[key]);
    assert!(errors.is_empty(), "{errors:?}");
    let actions: HashMap<&str, &ActionDef> = modules
        .iter()
        .flat_map(|m| &m.actions)
        .filter(|a| a.risk == RiskLevel::Safe)
        .map(|a| (a.id.as_str(), a))
        .collect();
    let (app_dir, state_dir) = (root.display().to_string(), root.join("state").display().to_string());
    let ctx = context(&app_dir, &state_dir);
    let mut cases = Vec::new();
    for case in oracle["cases"].as_array().unwrap() {
        let action = actions[case["name"].as_str().unwrap()];
        if action.items_command.is_some() {
            let items = PathBuf::from(plan::items_file_path(&state_dir, ctx.run_id, &action.id));
            std::fs::create_dir_all(items.parent().unwrap()).unwrap();
            std::fs::write(items, "").unwrap();
        }
        let built = plan::prepare_plan(action, false, &ctx).unwrap();
        let opts = RunOptions {
            inactivity: action.inactivity_timeout_sec.map(Duration::from_secs),
            hard_cap: action.hard_cap_sec.map(Duration::from_secs),
            check: plan::check_plan(action, None).map(Result::unwrap),
            ..Default::default()
        };
        let started = std::time::Instant::now();
        let out = exec::run(&built, &opts, &CancelHandle::default(), &mut |_| {});
        println!("run {}: exit {}, {:.1} s", action.id, out.exit_code, started.elapsed().as_secs_f32());
        cases.push(json!({
            "name": action.id,
            "exit_code": out.exit_code,
            "captured": out.captured_output,
            "check_state": out.check_state,
            "skipped": out.skipped_applied,
        }));
    }
    // compare-safe asks again for single actions.
    if oracle["only"] != json!(true) {
        assert_eq!(cases.len(), actions.len(), "a SAFE action is missing");
    }
    std::fs::write(results, json!({ "cases": cases }).to_string()).unwrap();
    std::fs::remove_dir_all(&root).unwrap();
}

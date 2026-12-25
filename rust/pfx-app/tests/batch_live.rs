//! `full_diagnostic --live` through the batch runner and the real gate, on a
//! copy of Modules/ signed with a test key. CI only: `scripts/rust_batch_oracle.py
//! live` prepares the folder, runs Python before and after, and compares.
#![cfg(windows)]

use pfx_app::batch::{load_preset, run_batch, Deps, Options};
use pfx_app::settings::Settings;
use pfx_core::catalog::load_catalog_elevated;
use pfx_core::exec::CancelHandle;
use pfx_core::pyjson;
use pfx_core::value::Value;
use std::path::PathBuf;

#[test]
fn full_diagnostic_runs_live() {
    let Some(folder) = std::env::var_os("PFX_BATCH_LIVE").map(PathBuf::from) else {
        eprintln!("skipped: PFX_BATCH_LIVE is not set (scripts/rust_batch_oracle.py live)");
        return;
    };
    assert!(pfx_core::win::is_elevated(), "this run is about the gate of an elevated process");
    let hex = std::env::var("PFX_BATCH_KEY").unwrap();
    let key: [u8; 32] = std::array::from_fn(|n| u8::from_str_radix(&hex[2 * n..2 * n + 2], 16).unwrap());
    let (app, state) = (folder.join("app"), folder.join("rust"));
    let (modules, errors) = load_catalog_elevated(&app, false, &[key]);
    assert!(errors.is_empty(), "{errors:?}");
    let settings = Settings::default();
    let preset = load_preset("full_diagnostic", &settings).unwrap();
    let options = Options {
        preset: &preset,
        modules: &modules,
        app_dir: &app,
        state_dir: &state,
        run_id: "R1",
        language: "en",
        live: true,
        accept_risk: None,
        settings: &settings,
        job_client: "",
        storage_fallback: false,
    };
    let result = run_batch(&options, &Deps::system(&app, CancelHandle::default()), &mut |line| {
        if line.starts_with("[PortableFix]") {
            println!("{line}");
        }
    });
    assert!(result.report.is_some(), "no report");
    let told = Value::Map(vec![
        (Value::Str("exit_code".into()), Value::Int(result.exit_code.into())),
        (Value::Str("dry_run".into()), Value::Bool(false)),
        (Value::Str("results".into()), Value::Seq(result.results)),
    ]);
    std::fs::write(folder.join("rust.json"), pyjson::dumps_indented(&told)).unwrap();
}

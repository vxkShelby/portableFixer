//! The verified-undo record and this PC's own names against Python
//! (scripts/rust_undo_oracle.py, PFX_UNDO_ORACLE), elevated on the CI runner:
//! both engines use the real HKLM\SOFTWARE\PortableFix\UndoScripts. The
//! scripts this test writes are then checked by `rust_undo_oracle.py verify`.

use pfx_core::integrity::sha256_hex;
use pfx_core::{redaction, undo};
use serde_json::{json, Value as Json};
use std::path::Path;

fn s(j: &Json) -> &str {
    j.as_str().unwrap_or_else(|| panic!("not a string: {j}"))
}

fn strings(j: &Json) -> Vec<String> {
    j.as_array().expect("array").iter().map(|v| s(v).to_owned()).collect()
}

#[test]
fn the_undo_record_and_the_local_names_match_python() {
    let Ok(path) = std::env::var("PFX_UNDO_ORACLE") else {
        let required = cfg!(windows) && std::env::var_os("PFX_REQUIRE_ORACLE").is_some();
        assert!(!required, "PFX_REQUIRE_ORACLE is set but PFX_UNDO_ORACLE is not");
        eprintln!("SKIPPED: PFX_UNDO_ORACLE is not set");
        return;
    };
    let oracle: Json = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let state = Path::new(s(&oracle["state_dir"]));
    let mut bad = Vec::new();
    let mut eq = |what: String, python: &Json, rust: Json| {
        if *python != rust {
            bad.push(format!("{what}\n  python: {python}\n  rust:   {rust}"));
        }
    };

    for run in oracle["runs"].as_array().unwrap() {
        let got = undo::read_run_script(state, s(&run[0])).map(|(text, sha)| json!([sha256_hex(text.as_bytes()), sha]));
        eq(format!("read_run_script {}", run[0]), &run[1], got.into());
    }
    for case in oracle["saved_steps"].as_array().unwrap() {
        let got = undo::saved_steps_verified(state, s(&case[0]), &strings(&case[1]));
        eq(format!("saved_steps_verified {} {}", case[0], case[1]), &case[2], got.into());
    }
    for case in oracle["run_command"].as_array().unwrap() {
        eq(format!("run_command {}", case[0]), &case[2], undo::run_command(Path::new(s(&case[0])), s(&case[1])).into());
    }
    for case in oracle["host_names"].as_array().unwrap() {
        eq(format!("host_names {case}"), &case[2], redaction::host_names(&[s(&case[0]), s(&case[1])]).into());
    }
    eq("local_hostnames".into(), &oracle["local_hostnames"], redaction::local_hostnames().into());
    eq("local_account_names".into(), &oracle["local_account_names"], redaction::local_account_names().into());

    let steps = strings(&oracle["steps"]);
    let write = |id: &str, verified| undo::write_undo_script(state, id, &steps, &[], &[], verified).unwrap();
    undo::create_undo_script(state, "p112-rust", &steps, &[], &[]).unwrap();
    let changed = write("p112-rust-changed", true);
    let mut data = std::fs::read(&changed).unwrap();
    data.extend(b"# edited");
    std::fs::write(&changed, data).unwrap();
    write("p112-rust-unverified", false);
    for (id, verified) in [("p112-rust", true), ("p112-rust-changed", false), ("p112-rust-unverified", false)] {
        let script = undo::read_run_script(state, id).unwrap_or_else(|| panic!("{id}"));
        assert_eq!(script.1.is_some(), verified, "{id}");
        assert_eq!(undo::saved_steps_verified(state, id, &steps), verified, "{id}");
    }
    assert!(bad.is_empty(), "{} mismatch(es):\n{}", bad.len(), bad.join("\n"));
}

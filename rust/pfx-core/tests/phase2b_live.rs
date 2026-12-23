//! Phase 2b against Python on this machine (PFX_LIVE_ORACLE, written by
//! `scripts/rust_oracle.py live`, Windows): target-user resolution on a
//! table, `detect()` itself, and the %TEMP% self-protection on real folders
//! (a junction, other letter case, a trailing separator) and with this
//! process's real %TEMP%. Skipped without the file, except where
//! PFX_REQUIRE_ORACLE=1.
#![cfg(windows)]

use pfx_core::target;
use pfx_core::temp;
use serde_json::Value as Json;
use std::path::{Path, PathBuf};

fn opt_str(j: &Json) -> Option<&str> {
    j.as_str()
}

fn opt_u32(j: &Json) -> Option<u32> {
    j.as_u64().map(|n| u32::try_from(n).expect("u32"))
}

fn same_detected(got: &target::Detected, want: &Json) -> bool {
    got.status == want["status"].as_str().unwrap()
        && got.process_sid.as_deref() == opt_str(&want["process_sid"])
        && got.process_user == want["process_user"].as_str().unwrap()
        && got.target_sid.as_deref() == opt_str(&want["target_sid"])
        && got.target_user == want["target_user"].as_str().unwrap()
        && got.session_id == opt_u32(&want["session_id"])
        && got.admin_protection == want["admin_protection"].as_bool().unwrap()
        && got.profile == want["profile"].as_str().unwrap()
}

#[test]
fn phase2b_matches_python_on_this_machine() {
    let Ok(path) = std::env::var("PFX_LIVE_ORACLE") else {
        assert!(
            std::env::var_os("PFX_REQUIRE_ORACLE").is_none(),
            "PFX_REQUIRE_ORACLE is set but PFX_LIVE_ORACLE is not"
        );
        eprintln!("SKIPPED: set PFX_LIVE_ORACLE to the output of `python scripts/rust_oracle.py live <file>`");
        return;
    };
    let oracle: Json = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let p2b = &oracle["phase2b"];
    let mut mismatches = Vec::new();
    let mut agreed = 0;

    let names = |sid: &str| match sid {
        "S-1-5-21-1-2-3-1002" => "PC\\client".to_owned(),
        "S-1-5-21-1-2-3-1003" => "PC\\other".to_owned(),
        _ => String::new(),
    };
    for case in p2b["resolve"].as_array().unwrap() {
        let explorers: Vec<String> =
            case["explorer_sids"].as_array().unwrap().iter().map(|s| s.as_str().unwrap().to_owned()).collect();
        let got = target::resolve(
            opt_str(&case["process_sid"]),
            "PC\\tech",
            opt_u32(&case["session_id"]),
            &explorers,
            opt_str(&case["session_user_sid"]),
            &names,
            opt_u32(&case["admin_approval_type"]),
        );
        if same_detected(&got, &case["result"]) {
            agreed += 1;
        } else {
            mismatches.push(format!("resolve {case}: Rust {got:?}"));
        }
    }
    for case in p2b["pick_session"].as_array().unwrap() {
        let got = target::pick_session(opt_u32(&case[0]), opt_u32(&case[1]));
        if got == opt_u32(&case[2]) {
            agreed += 1;
        } else {
            mismatches.push(format!("pick_session {case}: Rust {got:?}"));
        }
    }
    let detected = target::detect(&pfx_core::win::Win32Api);
    if same_detected(&detected, &p2b["detect"]) {
        agreed += 1;
    } else {
        mismatches.push(format!("detect: Rust {detected:?}, Python {}", p2b["detect"]));
    }
    for case in p2b["protected_child"].as_array().unwrap() {
        let resolved = opt_str(&case["resolved"]).map(PathBuf::from);
        let got = temp::compute_protected_child(
            Path::new(case["app"].as_str().unwrap()),
            Path::new(case["raw"].as_str().unwrap()),
            resolved.as_deref(),
        );
        if got.as_ref().map(|p| p.display().to_string()).as_deref() == opt_str(&case["result"]) {
            agreed += 1;
        } else {
            mismatches.push(format!("protected_child {case}: Rust {got:?}"));
        }
    }
    for case in p2b["temp_protection"].as_array().unwrap() {
        let got = temp::temp_protection(case["action"].as_str().unwrap(), Path::new(case["app_dir"].as_str().unwrap()));
        let same = match &got {
            Ok(p) => {
                case["refusal"].is_null()
                    && p.as_ref().map(|p| p.display().to_string()).as_deref() == opt_str(&case["protect"])
            }
            Err(_) => !case["refusal"].is_null(),
        };
        if same {
            agreed += 1;
        } else {
            mismatches.push(format!("temp_protection {case}: Rust {got:?}"));
        }
    }
    eprintln!("phase 2b live: {agreed} cases agree, {} mismatches", mismatches.len());
    assert!(mismatches.is_empty(), "mismatches:\n{}", mismatches.join("\n"));
}

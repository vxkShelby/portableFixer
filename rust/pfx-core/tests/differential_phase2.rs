//! Phase 2a differential against the Python engine: output decoding,
//! PFJSON / findings / metrics, the state-check answer, disk verdicts, the
//! ops: and per-item undo steps, `undo_outcome` for every action, undo.ps1
//! and audit log lines. Same oracle file and rules as `differential.rs`
//! (`PFX_ORACLE`, `PFX_REQUIRE_ORACLE`); the cases are under "phase2".

use pfx_core::audit::AuditEntry;
use pfx_core::catalog::{load_all_modules, LoadPolicy};
use pfx_core::model::ActionDef;
use pfx_core::output;
use pfx_core::plan::TargetUser;
use pfx_core::pyjson;
use pfx_core::undo;
use pfx_core::value::Value;
use serde_json::{json, Value as Json};
use std::collections::HashMap;
use std::path::{Path, PathBuf};

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn oracle() -> Option<Json> {
    let Ok(path) = std::env::var("PFX_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_REQUIRE_ORACLE is set but PFX_ORACLE is not");
        eprintln!("SKIPPED: set PFX_ORACLE to the output of `python scripts/rust_oracle.py oracle <file>`");
        return None;
    };
    Some(serde_json::from_str(&std::fs::read_to_string(path).expect("oracle file")).expect("oracle JSON"))
}

/// A Value as serde_json sees it (key order does not matter there).
fn to_json(v: &Value) -> Json {
    serde_json::from_str(&pyjson::dumps(v, false)).expect("valid JSON")
}

fn s(j: &Json) -> &str {
    j.as_str().unwrap_or_else(|| panic!("not a string: {j}"))
}

fn strings(j: &Json) -> Vec<String> {
    j.as_array().expect("array").iter().map(|v| s(v).to_owned()).collect()
}

fn hex(text: &str) -> Vec<u8> {
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap()).collect()
}

struct Mismatches(Vec<String>);

impl Mismatches {
    fn eq<T: PartialEq + std::fmt::Debug>(&mut self, what: impl Into<String>, python: T, rust: T) {
        if python != rust {
            self.0.push(format!("{}\n  python: {python:?}\n  rust:   {rust:?}", what.into()));
        }
    }
}

#[test]
fn phase2_matches_python() {
    let Some(oracle) = oracle() else { return };
    let p2 = &oracle["phase2"];
    let mut m = Mismatches(Vec::new());
    let (modules, _) = load_all_modules(&repo_root().join("Modules"), None, &LoadPolicy::default());
    let actions: HashMap<&str, &ActionDef> =
        modules.iter().flat_map(|m| &m.actions).map(|a| (a.id.as_str(), a)).collect();

    for (i, case) in p2["decode"].as_array().unwrap().iter().enumerate() {
        let got = output::segments_of(&hex(s(&case["hex"])));
        let want: Vec<(String, bool)> = case["segments"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| (s(&p[0]).to_owned(), p[1].as_bool().unwrap()))
            .collect();
        m.eq(format!("decode[{i}]"), &want, &got);
        let clean: Vec<String> = got.iter().map(|(t, _)| output::clean_line(t)).collect();
        m.eq(format!("clean[{i}]"), strings(&case["clean"]), clean);
    }

    let mut payloads = Vec::new();
    for case in p2["pfjson"].as_array().unwrap() {
        let line = s(&case["line"]);
        m.eq(format!("is_pfjson {line:?}"), case["is_pfjson"].as_bool().unwrap(), output::is_pfjson(line));
        let parsed = output::parse_pfjson(line);
        m.eq(format!("parse_line {line:?}"), case["parsed"].clone(), parsed.as_ref().map_or(Json::Null, to_json));
        payloads.extend(parsed);
    }
    let dumps: Vec<String> = payloads.iter().map(|p| pyjson::dumps(p, true)).collect();
    m.eq("pfjson dumps", strings(&p2["pfjson_dumps"]), dumps);
    m.eq("findings", p2["findings"].clone(), Json::Array(output::findings(&payloads).iter().map(to_json).collect()));
    m.eq("metrics", p2["metrics"].clone(), Json::Array(output::metrics(&payloads).iter().map(to_json).collect()));

    for pair in p2["check_state"].as_array().unwrap() {
        let lines = strings(&pair[0]);
        m.eq(format!("check_state {lines:?}"), s(&pair[1]), output::parse_check_state(&lines));
    }
    let verdict_sample = "noise\nVERDICT: disk=0 system=yes status=WARNING reasons=smart.wear,temp name=Samsung SSD \n  VERDICT: disk=? system=no status=OK reasons=- name=-\nVERDICT: disk=1 system=maybe status=OK reasons=- name=-\nVERDICT: disk=2 system=no status=BAD reasons=- name=x\nVERDICT: disk=3 system=no status=FAILING reasons=a name=\n";
    let verdicts: Vec<Json> = output::parse_verdicts(verdict_sample)
        .into_iter()
        .map(|v| json!({"disk": v.disk, "status": v.status, "reasons": v.reasons, "name": v.name, "system": v.system}))
        .collect();
    m.eq("verdicts", p2["verdicts"].clone(), Json::Array(verdicts));

    let synthetic_parse = |raw: &Json| {
        let v = pyjson::loads(&raw.to_string()).unwrap();
        pfx_core::ops::parse_ops(&v).expect("synthetic ops parse")
    };
    for case in p2["ops_undo"].as_array().unwrap() {
        let id = s(&case["action"]);
        let op_list = if case["ops"].is_null() { actions[id].ops.clone() } else { synthetic_parse(&case["ops"]) };
        let state = pyjson::loads(s(&case["state"])).expect("state JSON");
        let got = undo::ops_undo_script(id, &op_list, &state, case["path"].as_str());
        let want = match (&case["result"], &case["error"]) {
            (Json::String(r), _) => Ok(r.clone()),
            (_, e) => Err(s(e).to_owned()),
        };
        m.eq(format!("ops_undo {id} {}", s(&case["state"])), want, got.map_err(|e| e.0));
    }

    let tu = TargetUser {
        sid: s(&oracle["target_user"]["sid"]).into(),
        profile: s(&oracle["target_user"]["profile"]).into(),
        admin_protection: oracle["target_user"]["admin_protection"].as_bool().unwrap(),
    };
    let item_ids = ["Item.One".to_owned(), "{GUID-2}".to_owned()];
    let outcomes = p2["undo_outcome"].as_array().unwrap();
    for case in outcomes {
        let id = s(&case["action"]);
        let Value::Seq(payloads) = pyjson::loads(s(&case["payloads"])).unwrap() else { panic!("payload list") };
        let run = undo::RunResult {
            exit_code: case["exit_code"].as_i64().unwrap(),
            target_user: case["user"].as_bool().unwrap().then_some(&tu),
            ops_state: None,
            item_ids: &item_ids,
            payloads: &payloads,
        };
        let got = undo::undo_outcome(actions[id], &run, s(&case["language"]));
        let what =
            format!("undo_outcome {id} exit={} user={} payloads={}", case["exit_code"], case["user"], case["payloads"]);
        m.eq(what.clone(), strings(&case["steps"]), got.steps);
        m.eq(what, s(&case["irreversible"]).to_owned(), got.irreversible);
    }

    let hostname = s(&p2["hostname"]);
    // The paths in undo.ps1's header are joined with the OS separator: Windows only.
    for case in p2["undo_script"].as_array().unwrap().iter().filter(|_| cfg!(windows)) {
        let text = s(&case["text"]);
        let generated = text.lines().find_map(|l| l.strip_prefix("# generated: ")).expect("generated line");
        let hives: Vec<PathBuf> = strings(&case["hive_backups"]).into_iter().map(PathBuf::from).collect();
        let got = undo::undo_script_text(
            Path::new(s(&case["state_dir"])),
            s(&case["run_id"]),
            hostname,
            generated,
            &strings(&case["steps"]),
            &strings(&case["irreversible"]),
            &hives,
        );
        // Python's file bytes (BOM stripped, CRLF on Windows) against what Rust writes.
        let got = String::from_utf8(undo::undo_script_bytes(&got)[3..].to_vec()).unwrap();
        m.eq(format!("undo.ps1 {}", case["run_id"]), text.to_owned(), got);
        m.eq("undo.ps1 BOM", true, case["bom"].as_bool().unwrap());
    }

    for pair in p2["audit_lines"].as_array().unwrap() {
        let line = s(&pair[0]);
        let got = AuditEntry::from_line(line).map(|e| e.to_line());
        m.eq(format!("audit line {line}"), Ok(s(&pair[1]).to_owned()), got);
    }

    m.eq("parse_items", strings(&p2["item_ids_parsed"]), pfx_core::plan::parse_item_ids(&strings(&p2["item_lines"])));

    if cfg!(windows) {
        m.eq("hostname", hostname.to_owned(), pfx_core::audit::hostname());
        m.eq(
            "powershell_executable",
            s(&p2["powershell_executable"]).to_owned(),
            pfx_core::exec::powershell_executable().unwrap_or_default(),
        );
    }

    println!(
        "phase 2a differential: {} decode, {} pfjson, {} ops undo, {} undo_outcome, {} undo.ps1, {} audit cases - {} mismatch(es)",
        p2["decode"].as_array().unwrap().len(),
        p2["pfjson"].as_array().unwrap().len(),
        p2["ops_undo"].as_array().unwrap().len(),
        outcomes.len(),
        p2["undo_script"].as_array().unwrap().len(),
        p2["audit_lines"].as_array().unwrap().len(),
        m.0.len()
    );
    for x in m.0.iter().take(30) {
        println!("MISMATCH {x}");
    }
    assert!(m.0.is_empty(), "{} mismatch(es) between the Python and Rust engines", m.0.len());
}

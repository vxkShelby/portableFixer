//! Differential test of the redaction port against `portablefix/redaction.py`.
//!
//! The oracle file (PFX_ORACLE, written by scripts/rust_oracle.py) holds
//! under "redaction" the cases of scripts/rust_redaction_oracle.py with the
//! Python output. Skipped without PFX_ORACLE, except where
//! PFX_REQUIRE_ORACLE=1 (CI), so it cannot be skipped by accident there.

use pfx_core::redaction::{redact_data, redact_text};
use pfx_core::value::Value;
use serde_json::{Map, Value as Json};

fn to_value(j: &Json) -> Value {
    match j {
        Json::Null => Value::Null,
        Json::Bool(b) => Value::Bool(*b),
        Json::Number(n) => {
            n.as_i64().map_or_else(|| Value::Float(n.as_f64().unwrap_or(f64::NAN)), |i| Value::Int(i.into()))
        }
        Json::String(s) => Value::Str(s.clone()),
        Json::Array(a) => Value::Seq(a.iter().map(to_value).collect()),
        Json::Object(o) => Value::Map(o.iter().map(|(k, v)| (Value::Str(k.clone()), to_value(v))).collect()),
    }
}

fn to_json(v: &Value) -> Json {
    match v {
        Value::Null => Json::Null,
        Value::Bool(b) => Json::Bool(*b),
        Value::Int(i) => Json::from(i64::try_from(*i).expect("oracle integers fit in i64")),
        Value::Float(f) => Json::from(*f),
        Value::Str(s) => Json::String(s.clone()),
        Value::Seq(items) => Json::Array(items.iter().map(to_json).collect()),
        Value::Map(entries) => Json::Object(
            entries
                .iter()
                .map(|(k, v)| (k.as_str().expect("string keys").to_owned(), to_json(v)))
                .collect::<Map<_, _>>(),
        ),
    }
}

fn strings<'j>(case: &'j Json, key: &str) -> Vec<&'j str> {
    case[key].as_array().expect(key).iter().map(|s| s.as_str().expect("a string")).collect()
}

#[test]
fn rust_redaction_matches_python() {
    let Ok(path) = std::env::var("PFX_ORACLE") else {
        assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_REQUIRE_ORACLE is set but PFX_ORACLE is not");
        eprintln!("SKIPPED: set PFX_ORACLE to the output of `python scripts/rust_oracle.py oracle <file>`");
        return;
    };
    let oracle: Json =
        serde_json::from_str(&std::fs::read_to_string(&path).expect("oracle file")).expect("oracle JSON");
    let cases = oracle["redaction"].as_array().expect("the oracle has no \"redaction\" cases");
    assert!(!cases.is_empty());
    let mut mismatches = Vec::new();
    for (n, case) in cases.iter().enumerate() {
        let (keep, mask, hosts) = (strings(case, "keep"), strings(case, "mask"), strings(case, "hosts"));
        let (input, got) = match case.get("text") {
            Some(text) => {
                let text = text.as_str().expect("text");
                (Json::from(text), Json::from(redact_text(text, &keep, &mask, &hosts)))
            }
            None => (case["data"].clone(), to_json(&redact_data(&to_value(&case["data"]), &keep, &mask, &hosts))),
        };
        if got != case["out"] {
            mismatches.push(format!(
                "case {n} (keep {keep:?}, mask {mask:?}, hosts {hosts:?})\n  input:  {input}\n  python: {}\n  rust:   {got}",
                case["out"]
            ));
        }
    }
    assert!(mismatches.is_empty(), "{} of {} cases differ:\n{}", mismatches.len(), cases.len(), mismatches.join("\n"));
}

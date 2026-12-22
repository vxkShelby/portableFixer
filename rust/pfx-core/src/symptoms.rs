//! `Modules/symptoms.yaml` (`portablefix/symptoms.py`, research G27):
//! loading and the catalog check. The complaint matcher (folding,
//! stemming, synonyms) is not ported yet; `synonyms` and `weak` are only
//! shape-checked here.

use crate::model::{ActionDef, RiskLevel};
use crate::pystr::{collapse_whitespace, strip};
use crate::value::{parse_yaml, Value};
use serde::Serialize;
use std::collections::HashMap;
use std::path::Path;

pub const SYMPTOMS_FILE: &str = "symptoms.yaml";

#[derive(Debug, Clone, Serialize)]
pub struct Symptom {
    pub id: String,
    pub title_sk: String,
    pub title_en: String,
    pub why_sk: String,
    pub why_en: String,
    pub phrases: Vec<String>,
    /// SAFE actions a suggestion may select to run first.
    pub diagnostics: Vec<String>,
    pub fixes: Vec<String>,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct SymptomTable {
    pub symptoms: Vec<Symptom>,
}

/// `_ID_RE`: lower_snake_case, at most 64 characters.
fn is_symptom_id(id: &str) -> bool {
    let b = id.as_bytes();
    (1..=64).contains(&b.len())
        && (b[0].is_ascii_lowercase() || b[0].is_ascii_digit())
        && b.iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'_')
}

fn text(raw: &Value, key: &str, at: &str) -> Result<String, String> {
    match raw.get(key) {
        Some(Value::Str(s)) if !strip(s).is_empty() => Ok(collapse_whitespace(s)),
        _ => Err(format!("{at}: '{key}' must be a non-empty string")),
    }
}

fn id_list(raw: &Value, key: &str, at: &str, required: bool) -> Result<Vec<String>, String> {
    let items = match raw.get(key).filter(|v| v.is_truthy()) {
        None => vec![],
        Some(Value::Seq(items)) => items.clone(),
        Some(_) => return Err(format!("{at}: '{key}' must be a list of action ids")),
    };
    let mut ids: Vec<String> = Vec::new();
    for item in &items {
        match item {
            Value::Str(s) if !s.is_empty() => {
                if !ids.contains(s) {
                    ids.push(s.clone());
                }
            }
            _ => return Err(format!("{at}: '{key}' must be a list of action ids")),
        }
    }
    if required && ids.is_empty() {
        return Err(format!("{at}: '{key}' must name at least one action"));
    }
    Ok(ids)
}

fn symptom(raw: &Value, index: usize, seen: &[String]) -> Result<Symptom, String> {
    let at = format!("symptoms[{index}]");
    if !matches!(raw, Value::Map(_)) {
        return Err(format!("{at}: must be a mapping"));
    }
    let id = match raw.get("id") {
        Some(Value::Str(s)) if is_symptom_id(s) => s.clone(),
        _ => return Err(format!("{at}: 'id' must be lower_snake_case")),
    };
    let at = format!("symptom '{id}'");
    if seen.contains(&id) {
        return Err(format!("{at}: duplicate id"));
    }
    let mut phrases = Vec::new();
    for key in ["phrases_sk", "phrases_en"] {
        match raw.get(key).filter(|v| v.is_truthy()) {
            None => {}
            Some(Value::Seq(items)) => {
                for p in items {
                    match p {
                        Value::Str(s) if !strip(s).is_empty() => phrases.push(s.clone()),
                        _ => return Err(format!("{at}: '{key}' must be a list of phrases")),
                    }
                }
            }
            Some(_) => return Err(format!("{at}: '{key}' must be a list of phrases")),
        }
    }
    if phrases.is_empty() {
        return Err(format!("{at}: needs at least one phrase"));
    }
    Ok(Symptom {
        title_sk: text(raw, "title_sk", &at)?,
        title_en: text(raw, "title_en", &at)?,
        why_sk: text(raw, "why_sk", &at)?,
        why_en: text(raw, "why_en", &at)?,
        phrases,
        diagnostics: id_list(raw, "diagnostics", &at, true)?,
        fixes: id_list(raw, "fixes", &at, false)?,
        id,
    })
}

/// `symptoms.parse`: a malformed symptom is skipped with an error line; a
/// malformed top level is an error.
pub fn parse(data: &Value) -> Result<(SymptomTable, Vec<String>), String> {
    if !matches!(data, Value::Map(_)) {
        return Err("the file must be a mapping with 'symptoms'".into());
    }
    if data.get("synonyms").is_some_and(|v| v.is_truthy() && !matches!(v, Value::Map(_))) {
        return Err("'synonyms' must map a term to a list of variants".into());
    }
    let mut errors = Vec::new();
    match data.get("weak").filter(|v| v.is_truthy()) {
        None => {}
        Some(Value::Seq(words)) => {
            for w in words.iter().filter(|w| !matches!(w, Value::Str(_))) {
                errors.push(format!("weak: {} is not a word (quote it)", w.describe()));
            }
        }
        Some(_) => return Err("'weak' must be a list of words".into()),
    }
    let Some(Value::Seq(raw_symptoms)) = data.get("symptoms") else {
        return Err("'symptoms' must be a list".into());
    };
    let mut table = SymptomTable::default();
    let mut seen = Vec::new();
    for (index, raw) in raw_symptoms.iter().enumerate() {
        match symptom(raw, index, &seen) {
            Ok(s) => {
                seen.push(s.id.clone());
                table.symptoms.push(s);
            }
            Err(e) => errors.push(e),
        }
    }
    Ok((table, errors))
}

/// `check_catalog`: drops unknown action ids and non-SAFE diagnostics; a
/// symptom left without a diagnostic is dropped.
pub fn check_catalog(table: &mut SymptomTable, actions: &HashMap<&str, &ActionDef>) -> Vec<String> {
    let mut errors = Vec::new();
    let mut kept = Vec::new();
    for s in table.symptoms.drain(..) {
        let mut diagnostics = Vec::new();
        for aid in &s.diagnostics {
            match actions.get(aid.as_str()) {
                None => errors.push(format!("symptom '{}': unknown diagnostic '{aid}'", s.id)),
                Some(a) if a.risk != RiskLevel::Safe => {
                    errors.push(format!("symptom '{}': diagnostic '{aid}' is {}, not SAFE", s.id, a.risk.as_str()))
                }
                Some(_) => diagnostics.push(aid.clone()),
            }
        }
        let mut fixes = Vec::new();
        for aid in &s.fixes {
            if !actions.contains_key(aid.as_str()) {
                errors.push(format!("symptom '{}': unknown fix '{aid}'", s.id));
            } else if !diagnostics.contains(aid) {
                fixes.push(aid.clone());
            }
        }
        if diagnostics.is_empty() {
            errors.push(format!("symptom '{}': no usable diagnostic - skipped", s.id));
            continue;
        }
        kept.push(Symptom { diagnostics, fixes, ..s });
    }
    table.symptoms = kept;
    errors
}

/// `symptoms.load`: never fails; a missing file is an empty table.
pub fn load(path: &Path, actions: Option<&HashMap<&str, &ActionDef>>) -> (SymptomTable, Vec<String>) {
    if !path.is_file() {
        return (SymptomTable::default(), vec![]);
    }
    let shown = path.display();
    let parsed = std::fs::read_to_string(path).map_err(|e| e.to_string()).and_then(|t| parse(&parse_yaml(&t)?));
    let (mut table, mut errors) = match parsed {
        Ok(r) => r,
        Err(e) => return (SymptomTable::default(), vec![format!("{shown}: {e}")]),
    };
    if let Some(actions) = actions {
        errors.extend(check_catalog(&mut table, actions));
    }
    (table, errors.into_iter().map(|e| format!("{shown}: {e}")).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bad_symptoms_are_skipped_not_fatal() {
        let yaml = "symptoms:\n  - {id: Bad-Id, title_sk: a}\n  - id: ok\n    title_sk: \"  a \\t b \"\n    title_en: x\n    why_sk: y\n    why_en: z\n    phrases_sk: [p]\n    diagnostics: [d, d]\n";
        let (table, errors) = parse(&parse_yaml(yaml).unwrap()).unwrap();
        assert_eq!(errors.len(), 1, "{errors:?}");
        assert_eq!(table.symptoms[0].title_sk, "a b");
        assert_eq!(table.symptoms[0].diagnostics, ["d"]);
        assert!(parse(&parse_yaml("symptoms: 5").unwrap()).is_err());
    }
}

//! `Modules/symptoms.yaml` (`portablefix/symptoms.py`, research G27):
//! loading, the catalog check and the offline complaint matcher (folding,
//! suffix strip, synonyms, a score per phrase). Nothing here runs an action.

use crate::fold_table::FOLDS;
use crate::model::{ActionDef, RiskLevel};
use crate::pyjson;
use crate::pystr::{collapse_whitespace, strip};
use crate::value::{parse_yaml, Value};
use fancy_regex::Regex;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;
use std::sync::OnceLock;

pub const SYMPTOMS_FILE: &str = "symptoms.yaml";
const MAX_RESULTS: usize = 3;
/// Below this a match is noise (one generic word out of a long phrase).
const MIN_SCORE: f64 = 0.34;
/// A weak term ("nejde", "problem") counts, but never matches on its own.
const WEAK_WEIGHT: f64 = 0.4;
/// Prefix matching (tlaciar / tlaciarn) only for terms at least this long.
const MIN_PREFIX: usize = 4;
const MAX_QUERY_CHARS: usize = 300;
/// Joined, not split on: won't -> wont, wi-fi -> wifi, e-mail -> email.
pub const JOINERS: [char; 4] = ['\'', '\u{2019}', '`', '-'];
/// `[\w'\u2019`-]+` with Python's `\w` (see redaction.rs): a combining mark splits the word.
pub const WORD_CHARS: &str = r"[\p{L}\p{N}_'\u{2019}`-]+";

const STOP_WORDS: &str = "
    a aj ako ale ani bo by do je ho i k ked ku ma mi mne moj moja moje mu
    na nam o od po pri s sa si so su ta tak ten to tu uz v vo vobec z ze
    zo stale strasne velmi dost uplne celkom trochu hrozne furt
    pocitac pocitaci pocitaca pc notebook notebooku ntb laptop windows win
    an and are be been i in is it its me my of on or the this to very when
    keeps computer";

/// Python's list also has `ujú`, which no folded word can end with.
const SUFFIXES: &str = "
    ovanie enie anie ovat ujem ujes ujeme ujete ovia och ami ach ovi ova ove
    ych ymi ich imi eho emu ieho iemu uje uju aju eju ia ie iu ej ou om
    ov ho mi il ila ilo ili al ala alo ali at it et ing es ed s y a e i o u";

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
    /// The terms of each phrase, filled in by [`parse`].
    #[serde(skip)]
    phrase_terms: Vec<BTreeSet<String>>,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct SymptomTable {
    pub symptoms: Vec<Symptom>,
    /// stemmed variant -> stemmed canonical term
    pub synonyms: BTreeMap<String, String>,
    pub weak: BTreeSet<String>,
}

pub struct SymptomMatch<'a> {
    pub symptom: &'a Symptom,
    pub score: f64,
    pub matched_words: Vec<String>,
}

/// `fold` + the joiners: a word as ASCII letters and digits, a blank for
/// every other character (Python then takes the `[a-z0-9]+` runs).
fn fold(word: &str) -> String {
    static TABLE: OnceLock<HashMap<char, &str>> = OnceLock::new();
    let table = TABLE.get_or_init(|| FOLDS.iter().flat_map(|&(to, from)| from.chars().map(move |c| (c, to))).collect());
    let mut out = String::with_capacity(word.len());
    for c in word.chars() {
        if c.is_ascii_alphanumeric() {
            out.push(c.to_ascii_lowercase());
        } else if !JOINERS.contains(&c) {
            out.push_str(table.get(&c).copied().unwrap_or(" "));
        }
    }
    out
}

/// One ending off: the longest suffix that leaves enough of the word.
fn stem(word: &str) -> &str {
    let rest = |suffix: &str| word.len() - suffix.len();
    SUFFIXES
        .split_whitespace()
        .filter(|s| word.ends_with(s) && rest(s) >= if s.len() >= 3 { 4 } else { 3 })
        .max_by_key(|s| s.len())
        .map_or(word, |s| &word[..rest(s)])
}

/// (original word, stemmed folded word) for every word that is not a stop word.
fn words(text: &str) -> Vec<(String, String)> {
    static RUN: OnceLock<Regex> = OnceLock::new();
    let run = RUN.get_or_init(|| Regex::new(WORD_CHARS).expect("constant pattern"));
    let end = text.char_indices().nth(MAX_QUERY_CHARS).map_or(text.len(), |(i, _)| i);
    let mut result = Vec::new();
    for original in run.find_iter(&text[..end]).filter_map(Result::ok).map(|m| m.as_str()) {
        for token in fold(original).split_whitespace() {
            if !STOP_WORDS.split_whitespace().any(|w| w == token) {
                result.push((original.trim_matches(JOINERS).to_owned(), stem(token).to_owned()));
            }
        }
    }
    result
}

/// The terms of `words`, when there is exactly one.
fn one_term(text: &str) -> Option<String> {
    let mut found = words(text);
    if found.len() == 1 {
        found.pop().map(|(_, term)| term)
    } else {
        None
    }
}

/// Python's `str()` of a YAML value.
fn py_str(v: &Value) -> String {
    v.as_str().map_or_else(|| pyjson::repr(v), str::to_owned)
}

impl SymptomTable {
    fn canonical(&self, term: String) -> String {
        self.synonyms.get(&term).cloned().unwrap_or(term)
    }

    /// `words` plus the synonym table: (original word, canonical term).
    fn terms(&self, text: &str) -> Vec<(String, String)> {
        words(text).into_iter().map(|(original, term)| (original, self.canonical(term))).collect()
    }

    /// The `synonyms:` mapping; a variant two terms claim is an error line.
    fn load_synonyms(&mut self, raw: &[(Value, Value)], errors: &mut Vec<String>) {
        let mut owners: HashMap<String, String> = HashMap::new();
        for (key, variants) in raw {
            let shown = py_str(key);
            let (Some(canon), Value::Seq(variants)) = (one_term(&shown), variants) else {
                errors.push(format!("synonyms: '{shown}' must be one word with a list of variants"));
                continue;
            };
            let variants = variants.iter().map(|v| (py_str(v), v.as_str().and_then(one_term)));
            for (word, term) in std::iter::once((shown.clone(), Some(canon.clone()))).chain(variants) {
                let Some(term) = term else {
                    errors.push(format!("synonyms.{shown}: '{word}' must be one word"));
                    continue;
                };
                let claimed = owners.entry(term.clone()).or_insert_with(|| canon.clone());
                if *claimed != canon {
                    errors.push(format!("synonyms.{shown}: '{word}' is already a variant of '{claimed}'"));
                } else if term != canon {
                    self.synonyms.insert(term, canon.clone());
                }
            }
        }
    }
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
        phrase_terms: vec![],
        id,
    })
}

/// `symptoms.parse`: a malformed symptom is skipped with an error line; a
/// malformed top level is an error.
pub fn parse(data: &Value) -> Result<(SymptomTable, Vec<String>), String> {
    if !matches!(data, Value::Map(_)) {
        return Err("the file must be a mapping with 'symptoms'".into());
    }
    let mut table = SymptomTable::default();
    let mut errors = Vec::new();
    match data.get("synonyms").filter(|v| v.is_truthy()) {
        None => {}
        Some(Value::Map(raw)) => table.load_synonyms(raw, &mut errors),
        Some(_) => return Err("'synonyms' must map a term to a list of variants".into()),
    }
    match data.get("weak").filter(|v| v.is_truthy()) {
        None => {}
        Some(Value::Seq(raw)) => {
            for w in raw {
                match w {
                    Value::Str(w) => {
                        let terms: Vec<String> = table.terms(w).into_iter().map(|(_, term)| term).collect();
                        table.weak.extend(terms);
                    }
                    other => errors.push(format!("weak: {} is not a word (quote it)", pyjson::repr(other))),
                }
            }
        }
        Some(_) => return Err("'weak' must be a list of words".into()),
    }
    let Some(Value::Seq(raw_symptoms)) = data.get("symptoms") else {
        return Err("'symptoms' must be a list".into());
    };
    let mut seen = Vec::new();
    for (index, raw) in raw_symptoms.iter().enumerate() {
        match symptom(raw, index, &seen) {
            Ok(mut s) => {
                s.phrase_terms =
                    s.phrases.iter().map(|p| table.terms(p).into_iter().map(|(_, term)| term).collect()).collect();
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

fn term_match(a: &str, b: &str) -> bool {
    let (short, long) = if a.len() <= b.len() { (a, b) } else { (b, a) };
    a == b || (short.len() >= MIN_PREFIX && long.starts_with(short))
}

/// Python 3.12's `sum()` of floats (compensated), so scores tie alike.
fn py_sum(values: impl Iterator<Item = f64>) -> f64 {
    let (mut sum, mut lost) = (0.0_f64, 0.0_f64);
    for x in values {
        let t = sum + x;
        lost += if sum.abs() >= x.abs() { (sum - t) + x } else { (x - t) + sum };
        sum = t;
    }
    sum + lost
}

/// 0..1 - how much of the phrase the complaint covers (mostly) and how much
/// of the complaint the phrase explains, with the complaint's terms that hit;
/// 0 without a strong term.
fn score<'a>(
    query: &BTreeSet<&'a str>,
    phrase: &BTreeSet<String>,
    weak: &BTreeSet<String>,
) -> (f64, BTreeSet<&'a str>) {
    let weight = |term: &str| if weak.contains(term) { WEAK_WEIGHT } else { 1.0 };
    let hits: BTreeSet<&str> = query.iter().copied().filter(|q| phrase.iter().any(|p| term_match(q, p))).collect();
    if hits.iter().all(|t| weak.contains(*t)) {
        return (0.0, BTreeSet::new());
    }
    let hit_phrase = phrase.iter().filter(|p| query.iter().any(|q| term_match(q, p)));
    let phrase_cover = py_sum(hit_phrase.map(|t| weight(t))) / py_sum(phrase.iter().map(|t| weight(t)));
    let query_cover = py_sum(hits.iter().map(|t| weight(t))) / py_sum(query.iter().map(|t| weight(t)));
    (0.65 * phrase_cover + 0.35 * query_cover, hits)
}

/// `symptoms.suggest`: the best symptoms for a complaint, best first, at most three.
pub fn suggest<'a>(table: &'a SymptomTable, text: &str) -> Vec<SymptomMatch<'a>> {
    let query = table.terms(text);
    let query_terms: BTreeSet<&str> = query.iter().map(|(_, term)| term.as_str()).collect();
    let mut results = Vec::new();
    for symptom in &table.symptoms {
        let (mut best, mut best_hits) = (0.0, BTreeSet::new());
        for phrase in &symptom.phrase_terms {
            let (score, hits) = score(&query_terms, phrase, &table.weak);
            if score > best {
                (best, best_hits) = (score, hits);
            }
        }
        if best >= MIN_SCORE {
            let mut matched_words: Vec<String> = Vec::new();
            for (original, term) in &query {
                if best_hits.contains(term.as_str()) && !matched_words.contains(original) {
                    matched_words.push(original.clone());
                }
            }
            // `round(best, 3)`: both round the exact binary value half to even.
            let score = format!("{best:.3}").parse().unwrap_or(best);
            results.push(SymptomMatch { symptom, score, matched_words });
        }
    }
    results.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| a.symptom.id.cmp(&b.symptom.id)));
    results.truncate(MAX_RESULTS);
    results
}

/// `symptoms.plan`: what a suggestion would select, in the key order of
/// Python's dict. `needs_approval`: a fix is not SAFE.
pub fn plan(symptom: &Symptom, actions: &HashMap<&str, &ActionDef>, language: &str) -> Vec<(Value, Value)> {
    let text = |s: &str| Value::Str(s.to_owned());
    let listed = |ids: &[String]| -> Vec<Value> {
        let known = ids.iter().filter_map(|id| actions.get(id.as_str()));
        known
            .map(|a| {
                Value::Map(vec![
                    (text("id"), text(&a.id)),
                    (text("label"), text(a.label(language))),
                    (text("risk"), text(a.risk.as_str())),
                ])
            })
            .collect()
    };
    let (title, why) =
        if language == "en" { (&symptom.title_en, &symptom.why_en) } else { (&symptom.title_sk, &symptom.why_sk) };
    let needs_approval =
        symptom.fixes.iter().filter_map(|id| actions.get(id.as_str())).any(|a| a.risk != RiskLevel::Safe);
    vec![
        (text("symptom"), text(&symptom.id)),
        (text("title"), text(title)),
        (text("why"), text(why)),
        (text("diagnostics"), Value::Seq(listed(&symptom.diagnostics))),
        (text("fixes"), Value::Seq(listed(&symptom.fixes))),
        (text("needs_approval"), Value::Bool(needs_approval)),
    ]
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

    #[test]
    fn words_fold_join_and_stem() {
        let terms = |t: &str| words(t).into_iter().map(|(_, term)| term).collect::<Vec<_>>();
        assert_eq!(terms("Neotvára"), ["neotvar"]);
        assert_eq!(terms("pomalá wi-fi won\u{2019}t"), ["pomal", "wif", "wont"]);
        // A combining mark is not `\w` in Python: it splits the word.
        assert_eq!(terms("neotva\u{301}ra"), ["neotv", "ra"]);
        assert!(terms("pc 😀 _").is_empty());
    }

    #[test]
    fn a_weak_word_never_matches_alone() {
        let yaml = "synonyms: {wifi: [wlan]}\nweak: [nejde]\nsymptoms:\n  - {id: w, title_sk: a, title_en: a, why_sk: a, why_en: a, phrases_sk: [nejde wifi], diagnostics: [d]}\n";
        let (table, errors) = parse(&parse_yaml(yaml).unwrap()).unwrap();
        assert!(errors.is_empty(), "{errors:?}");
        assert!(suggest(&table, "nejde").is_empty());
        let found = suggest(&table, "WLAN nejde");
        assert_eq!((found[0].score, &found[0].matched_words[..]), (1.0, &["WLAN".to_owned(), "nejde".to_owned()][..]));
    }
}

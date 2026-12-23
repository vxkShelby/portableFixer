//! A parsed YAML document as the Python loader sees it after
//! `yaml.safe_load`: the validation in [`crate::catalog`] and
//! [`crate::ops`] is written against these values, exactly like
//! `module_engine.py` checks `isinstance` on PyYAML's output.
//!
//! Parsing settings (vs PyYAML, which is YAML 1.1): only `true`/`false`
//! are booleans (YAML 1.2). PyYAML also reads `yes`/`no`/`on`/`off` as
//! booleans, and serde-saphyr's YAML 1.1 mode would even read `y`/`n` -
//! which PyYAML keeps as text, so `exclude_from_select_all: y` would flip
//! silently. With 1.2 booleans every such spelling is text in Rust, which
//! the strict loader rejects where a bool is expected: loud, not silent.
//! Legacy octal (`0755`) is read as PyYAML reads it; a duplicate key is an
//! error (PyYAML silently keeps the last one). Other 1.1 differences are
//! listed in rust/README.md; the differential test pins the real catalog.

use serde::de::{Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i128),
    Float(f64),
    Str(String),
    Seq(Vec<Value>),
    /// Insertion order kept, like a Python dict.
    Map(Vec<(Value, Value)>),
}

impl Value {
    /// `dict.get(key)` for a string key; None when absent or not a mapping.
    pub fn get(&self, key: &str) -> Option<&Value> {
        match self {
            Value::Map(entries) => entries.iter().find(|(k, _)| matches!(k, Value::Str(s) if s == key)).map(|(_, v)| v),
            _ => None,
        }
    }

    /// `dict.get(key)` that treats an explicit `null` like a missing key.
    pub fn get_some(&self, key: &str) -> Option<&Value> {
        self.get(key).filter(|v| !matches!(v, Value::Null))
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Value::Str(s) => Some(s),
            _ => None,
        }
    }

    /// A non-bool integer (Python's `isinstance(v, int) and not isinstance(v, bool)`).
    pub fn as_int(&self) -> Option<i128> {
        match self {
            Value::Int(i) => Some(*i),
            _ => None,
        }
    }

    /// Python truthiness, for `raw.get(key) or []`.
    pub fn is_truthy(&self) -> bool {
        match self {
            Value::Null => false,
            Value::Bool(b) => *b,
            Value::Int(i) => *i != 0,
            Value::Float(f) => *f != 0.0,
            Value::Str(s) => !s.is_empty(),
            Value::Seq(v) => !v.is_empty(),
            Value::Map(v) => !v.is_empty(),
        }
    }

    /// Short description for error messages.
    pub fn describe(&self) -> String {
        match self {
            Value::Null => "null".into(),
            Value::Bool(b) => b.to_string(),
            Value::Int(i) => i.to_string(),
            Value::Float(f) => f.to_string(),
            Value::Str(s) => format!("{s:?}"),
            Value::Seq(_) => "a list".into(),
            Value::Map(_) => "a mapping".into(),
        }
    }
}

/// Parses one YAML document (an empty document is `Null`, like `safe_load`).
pub fn parse_yaml(text: &str) -> Result<Value, String> {
    let mut options = serde_saphyr::Options::default();
    // PyYAML (YAML 1.1) reads 0755 as octal 493.
    options.legacy_octal_numbers = true;
    options.strict_booleans = true;
    if text.trim().is_empty() {
        return Ok(Value::Null);
    }
    serde_saphyr::from_str_with_options::<Value>(text, options).map_err(|e| e.to_string())
}

impl<'de> Deserialize<'de> for Value {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(ValueVisitor)
    }
}

struct ValueVisitor;

impl<'de> Visitor<'de> for ValueVisitor {
    type Value = Value;

    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("any YAML value")
    }
    fn visit_bool<E>(self, v: bool) -> Result<Value, E> {
        Ok(Value::Bool(v))
    }
    fn visit_i64<E>(self, v: i64) -> Result<Value, E> {
        Ok(Value::Int(v.into()))
    }
    fn visit_u64<E>(self, v: u64) -> Result<Value, E> {
        Ok(Value::Int(v.into()))
    }
    fn visit_i128<E>(self, v: i128) -> Result<Value, E> {
        Ok(Value::Int(v))
    }
    fn visit_u128<E: serde::de::Error>(self, v: u128) -> Result<Value, E> {
        i128::try_from(v).map(Value::Int).map_err(|_| E::custom("integer too large"))
    }
    fn visit_f64<E>(self, v: f64) -> Result<Value, E> {
        Ok(Value::Float(v))
    }
    fn visit_str<E>(self, v: &str) -> Result<Value, E> {
        Ok(Value::Str(v.to_owned()))
    }
    fn visit_string<E>(self, v: String) -> Result<Value, E> {
        Ok(Value::Str(v))
    }
    fn visit_unit<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_none<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_some<D: Deserializer<'de>>(self, d: D) -> Result<Value, D::Error> {
        Value::deserialize(d)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Value, A::Error> {
        let mut items = Vec::new();
        while let Some(item) = seq.next_element()? {
            items.push(item);
        }
        Ok(Value::Seq(items))
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Value, A::Error> {
        let mut entries = Vec::new();
        while let Some(entry) = map.next_entry()? {
            entries.push(entry);
        }
        Ok(Value::Map(entries))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Review I3 (was Suspected): YAML 1.1 (PyYAML) against serde-saphyr,
    /// pinned. Where they differ, one side refuses the value in every field
    /// type, except `0o17`, `1e3`, `1.0e3` in a number field (PyYAML: text,
    /// refused; Rust: a number) - none occurs in the catalog.
    #[test]
    fn yaml_1_1_edge_cases_are_pinned() {
        let one = |text: &str| parse_yaml(text).map(|v| v.get("a").cloned());
        assert_eq!(one("a: 0o17"), Ok(Some(Value::Int(15)))); // PyYAML: "0o17"
        assert_eq!(one("a: 1_000"), Ok(Some(Value::Int(1000)))); // PyYAML: 1000
        assert_eq!(one("a: 1:30"), Ok(Some(Value::Str("1:30".into())))); // PyYAML: 90
        assert_eq!(one("a: 2026-01-01"), Ok(Some(Value::Str("2026-01-01".into())))); // PyYAML: a date
        assert_eq!(one("a: 1e3"), Ok(Some(Value::Float(1000.0)))); // PyYAML: "1e3"
        assert_eq!(one("a: 0b101"), Ok(Some(Value::Int(5)))); // PyYAML: 5
        assert_eq!(one("\u{feff}a: 1"), Ok(Some(Value::Int(1)))); // PyYAML skips the BOM too
        assert!(one("a: .inf").is_err()); // PyYAML: inf
        assert!(one("a: 1\n---\nb: 2\n").is_err()); // safe_load refuses two documents too
        let merged = parse_yaml("b: &x {k: 1}\nc:\n  <<: *x\n").unwrap();
        // Merge keys, as PyYAML.
        assert_eq!(merged.get("c").and_then(|c| c.get("k")), Some(&Value::Int(1)));
    }

    #[test]
    fn scalars_are_typed_safely() {
        let v =
            parse_yaml("a: yes\ny: y\nt: true\nb: 0755\nc: '0755'\nd: 0x10\ne: ~\nf: 18446744073709551615\n").unwrap();
        assert_eq!(v.get("a"), Some(&Value::Str("yes".into())));
        assert_eq!(v.get("y"), Some(&Value::Str("y".into())));
        assert_eq!(v.get("t"), Some(&Value::Bool(true)));
        assert_eq!(v.get("b"), Some(&Value::Int(493)));
        assert_eq!(v.get("c"), Some(&Value::Str("0755".into())));
        assert_eq!(v.get("d"), Some(&Value::Int(16)));
        assert_eq!(v.get("e"), Some(&Value::Null));
        assert_eq!(v.get("f"), Some(&Value::Int(18446744073709551615)));
    }

    #[test]
    fn duplicate_keys_are_an_error() {
        assert!(parse_yaml("a: 1\na: 2\n").is_err());
    }

    #[test]
    fn key_order_is_kept() {
        let v = parse_yaml("z: 1\na: 2\n").unwrap();
        let Value::Map(entries) = v else { panic!() };
        assert_eq!(entries[0].0, Value::Str("z".into()));
    }
}

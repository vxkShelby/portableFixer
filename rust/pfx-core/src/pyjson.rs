//! JSON exactly as Python's `json` module reads and writes it, for the files
//! both engines share (audit log lines, PFJSON records, ops state files).
//!
//! * [`dumps`] is `json.dumps(value)` with the default separators (`", "`,
//!   `": "`), `ensure_ascii` on or off, and floats in `repr()` form - so a
//!   line Rust appends to an audit log is byte-identical to Python's.
//! * [`loads`] keeps key order like a Python dict and, like `json.loads`,
//!   lets a repeated key's last value win (at the first key's position).
//! * [`repr`] is Python's `repr()` for the error texts that end up in undo.ps1.
//!
//! Deviations: `loads` refuses the non-standard `NaN`/`Infinity` tokens
//! Python accepts, and reads an integer beyond the u64/i64 range as a float
//! (serde_json). No value in the shared formats is that large: the ones that
//! may be (QWord, item priors) are range-checked to 64 bits by both engines,
//! so such a value is refused either way - only the error text differs.

use crate::value::Value;
use std::fmt::Write;

/// `json.loads`: the ordered value tree, or the parser's message.
pub fn loads(text: &str) -> Result<Value, String> {
    serde_json::from_str::<Value>(text).map(last_key_wins).map_err(|e| e.to_string())
}

fn last_key_wins(value: Value) -> Value {
    match value {
        Value::Seq(items) => Value::Seq(items.into_iter().map(last_key_wins).collect()),
        Value::Map(entries) => {
            let mut out: Vec<(Value, Value)> = Vec::with_capacity(entries.len());
            for (k, v) in entries {
                let v = last_key_wins(v);
                match out.iter_mut().find(|(seen, _)| *seen == k) {
                    Some(slot) => slot.1 = v,
                    None => out.push((k, v)),
                }
            }
            Value::Map(out)
        }
        other => other,
    }
}

/// `repr(float)`: the shortest round-trip digits, fixed notation for
/// exponents -4..16, otherwise `1e+16` / `1.5e-05`.
pub fn float_repr(f: f64) -> String {
    if f.is_nan() {
        return "NaN".into();
    }
    if f.is_infinite() {
        return if f > 0.0 { "Infinity".into() } else { "-Infinity".into() };
    }
    let sci = format!("{:e}", f.abs());
    let (mantissa, exp) = sci.split_once('e').expect("{:e} has an exponent");
    let exp: i32 = exp.parse().expect("{:e} exponent is an integer");
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let n = digits.len() as i32;
    let sign = if f.is_sign_negative() { "-" } else { "" };
    let body = if !(-4..16).contains(&exp) {
        let m = if n > 1 { format!("{}.{}", &digits[..1], &digits[1..]) } else { digits.clone() };
        format!("{m}e{}{:02}", if exp < 0 { '-' } else { '+' }, exp.abs())
    } else if exp >= n - 1 {
        format!("{digits}{}.0", "0".repeat((exp - (n - 1)) as usize))
    } else if exp >= 0 {
        format!("{}.{}", &digits[..=exp as usize], &digits[exp as usize + 1..])
    } else {
        format!("0.{}{digits}", "0".repeat((-exp - 1) as usize))
    };
    format!("{sign}{body}")
}

fn write_str(out: &mut String, s: &str, ensure_ascii: bool) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            // DEL too: Python keeps only ' '..'~' as they are.
            c if ensure_ascii && !(' '..='~').contains(&c) => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// `depth`: None = `json.dumps`' one-line form, else the nesting level of
/// `indent=2`, where every item starts a line.
fn write_value(out: &mut String, v: &Value, ensure_ascii: bool, depth: Option<usize>) {
    let inner = depth.map(|d| d + 1);
    let new_line = |out: &mut String, depth: Option<usize>| {
        if let Some(d) = depth {
            out.push('\n');
            out.push_str(&"  ".repeat(d));
        }
    };
    let separate = |out: &mut String, n: usize| {
        if n > 0 {
            out.push_str(if inner.is_some() { "," } else { ", " });
        }
        new_line(out, inner);
    };
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Int(i) => {
            let _ = write!(out, "{i}");
        }
        Value::Float(f) => out.push_str(&float_repr(*f)),
        Value::Str(s) => write_str(out, s, ensure_ascii),
        Value::Seq(items) if items.is_empty() => out.push_str("[]"),
        Value::Seq(items) => {
            out.push('[');
            for (n, item) in items.iter().enumerate() {
                separate(out, n);
                write_value(out, item, ensure_ascii, inner);
            }
            new_line(out, depth);
            out.push(']');
        }
        Value::Map(entries) if entries.is_empty() => out.push_str("{}"),
        Value::Map(entries) => {
            out.push('{');
            for (n, (k, item)) in entries.iter().enumerate() {
                separate(out, n);
                match k {
                    Value::Str(s) => write_str(out, s, ensure_ascii),
                    // json.dumps turns int/float/bool/None keys into strings.
                    other => write_str(out, &dumps(other, ensure_ascii), ensure_ascii),
                }
                out.push_str(": ");
                write_value(out, item, ensure_ascii, inner);
            }
            new_line(out, depth);
            out.push('}');
        }
    }
}

/// `json.dumps(value, ensure_ascii=ensure_ascii)`.
pub fn dumps(v: &Value, ensure_ascii: bool) -> String {
    let mut out = String::new();
    write_value(&mut out, v, ensure_ascii, None);
    out
}

/// `json.dumps(value, indent=2)`.
pub fn dumps_indented(v: &Value) -> String {
    let mut out = String::new();
    write_value(&mut out, v, true, Some(0));
    out
}

/// `json.dumps(value, indent=2, ensure_ascii=False)`.
pub fn dumps_indented_unicode(v: &Value) -> String {
    let mut out = String::new();
    write_value(&mut out, v, false, Some(0));
    out
}

/// `str.isprintable()` for one character, closely enough for error texts:
/// control, format, separator (other than space), surrogate-free.
fn printable(c: char) -> bool {
    !(c.is_control()
        || (c.is_whitespace() && c != ' ')
        || matches!(c, '\u{ad}' | '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2060}'..='\u{2064}' | '\u{feff}'))
}

fn str_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::from(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if printable(c) => out.push(c),
            c if (c as u32) < 0x100 => {
                let _ = write!(out, "\\x{:02x}", c as u32);
            }
            c if (c as u32) < 0x10000 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => {
                let _ = write!(out, "\\U{:08x}", c as u32);
            }
        }
    }
    out.push(quote);
    out
}

/// Python's `repr()` of a JSON-shaped value (`{value!r}` in error messages).
pub fn repr(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(b) => if *b { "True" } else { "False" }.into(),
        Value::Int(i) => i.to_string(),
        Value::Float(f) if f.is_nan() => "nan".into(),
        Value::Float(f) if f.is_infinite() => if *f > 0.0 { "inf" } else { "-inf" }.into(),
        Value::Float(f) => float_repr(*f),
        Value::Str(s) => str_repr(s),
        Value::Seq(items) => format!("[{}]", items.iter().map(repr).collect::<Vec<_>>().join(", ")),
        Value::Map(entries) => format!(
            "{{{}}}",
            entries.iter().map(|(k, v)| format!("{}: {}", repr(k), repr(v))).collect::<Vec<_>>().join(", ")
        ),
    }
}

/// `repr()` of an optional `dict.get()` result.
pub fn repr_opt(v: Option<&Value>) -> String {
    v.map_or_else(|| "None".into(), repr)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_print_like_python_repr() {
        let cases = [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (1.0, "1.0"),
            (1.25, "1.25"),
            (0.1, "0.1"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
            (1.5e-7, "1.5e-07"),
            (123456.789, "123456.789"),
            (1e15, "1000000000000000.0"),
            (1e16, "1e+16"),
            (1.2345e22, "1.2345e+22"),
            (9999999999999998.0, "9999999999999998.0"),
            (-2.5, "-2.5"),
            (12.34, "12.34"),
            (1e300, "1e+300"),
        ];
        for (f, want) in cases {
            assert_eq!(float_repr(f), want, "{f}");
        }
    }

    #[test]
    fn dumps_matches_python_defaults() {
        let v = loads(r#"{"a": [1, 2.0, null, true], "s": "\u017e\"\\\n\u0001\u007f\ud83d\ude00", "e": {}, "l": []}"#)
            .unwrap();
        assert_eq!(
            dumps(&v, true),
            r#"{"a": [1, 2.0, null, true], "s": "\u017e\"\\\n\u0001\u007f\ud83d\ude00", "e": {}, "l": []}"#
        );
        assert_eq!(dumps(&Value::Str("ž😀".into()), false), "\"ž😀\"");
    }

    #[test]
    fn dumps_indented_matches_python() {
        let v = loads(r#"{"a": [1, {"b": "ž"}], "e": {}, "l": []}"#).unwrap();
        let want = "{\n  \"a\": [\n    1,\n    {\n      \"b\": \"\\u017e\"\n    }\n  ],\n  \"e\": {},\n  \"l\": []\n}";
        assert_eq!(dumps_indented(&v), want);
    }

    #[test]
    fn repeated_keys_keep_the_last_value_at_the_first_place() {
        let v = loads(r#"{"a": 1, "b": 2, "a": 3}"#).unwrap();
        assert_eq!(dumps(&v, true), r#"{"a": 3, "b": 2}"#);
    }

    #[test]
    fn repr_matches_python() {
        let v = loads(r#"[1, "it's", "a\"b", "x\ny", null, true, 1.5, {"k": "\u00e9\u200b"}]"#).unwrap();
        assert_eq!(repr(&v), r#"[1, "it's", 'a"b', 'x\ny', None, True, 1.5, {'k': 'é\u200b'}]"#);
        assert_eq!(repr(&Value::Str("a'\"".into())), r#"'a\'"'"#);
    }
}

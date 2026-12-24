//! `json.loads` for the files a person may have edited, and
//! `json.dumps(value, indent=2)` for writing them back.
//!
//! `pfx_core::pyjson::loads` refuses on purpose some texts Python reads.
//! This reader takes them: `NaN` / `Infinity` / `-Infinity`, a lone surrogate
//! (`"\ud800"`) and an integer beyond 64 bits; a repeated key's last value wins.
//!
//! A Rust string cannot hold a lone surrogate, so U+D800..U+DFFF is kept as the
//! private-use character U+10D800..U+10DFFF, which counts as one character as
//! in Python, and is written back as the surrogate.
//! shortcut: a file that really holds one of those private-use characters gets
//! a surrogate on the next save; use another string type if that ever matters.

use pfx_core::pyjson;
use pfx_core::value::Value;

/// shortcut: Python reads about 3000 levels; no file of the app nests this
/// deep, and a refused settings file means the defaults (DRY-RUN on).
const MAX_DEPTH: usize = 128;
/// `sys.get_int_max_str_digits()`: Python refuses a longer integer.
const MAX_INT_DIGITS: usize = 4300;
const SURROGATE_OFFSET: u32 = 0x10_0000;

/// `json.loads(text)`. shortcut: an integer beyond i128 is read as i128's limit.
pub fn loads(text: &str) -> Result<Value, String> {
    let mut parser = Parser { text, pos: 0 };
    let value = parser.value(0)?;
    parser.skip_space();
    match parser.peek() {
        None => Ok(value),
        Some(_) => Err(parser.error("extra data")),
    }
}

struct Parser<'a> {
    text: &'a str,
    pos: usize,
}

impl Parser<'_> {
    fn error(&self, what: &str) -> String {
        format!("{what} at byte {}", self.pos)
    }

    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.pos).copied()
    }

    fn skip_space(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.pos += 1;
        }
    }

    fn take(&mut self, token: &str) -> bool {
        let found = self.text.as_bytes()[self.pos..].starts_with(token.as_bytes());
        if found {
            self.pos += token.len();
        }
        found
    }

    /// One value and the white space before it.
    fn value(&mut self, depth: usize) -> Result<Value, String> {
        if depth > MAX_DEPTH {
            return Err(self.error("nested too deep"));
        }
        self.skip_space();
        match self.peek() {
            Some(b'"') => self.string().map(Value::Str),
            Some(b'{') => self.object(depth),
            Some(b'[') => self.array(depth),
            _ => self.scalar(),
        }
    }

    fn scalar(&mut self) -> Result<Value, String> {
        let words = [
            ("null", Value::Null),
            ("true", Value::Bool(true)),
            ("false", Value::Bool(false)),
            ("NaN", Value::Float(f64::NAN)),
            ("Infinity", Value::Float(f64::INFINITY)),
            ("-Infinity", Value::Float(f64::NEG_INFINITY)),
        ];
        for (word, value) in words {
            if self.take(word) {
                return Ok(value);
            }
        }
        self.number()
    }

    fn digits(&mut self) -> usize {
        let start = self.pos;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.pos += 1;
        }
        self.pos - start
    }

    fn number(&mut self) -> Result<Value, String> {
        let start = self.pos;
        let negative = self.take("-");
        let leading_zero = self.peek() == Some(b'0');
        let digits = self.digits();
        if digits == 0 || (leading_zero && digits > 1) {
            return Err(self.error("no value"));
        }
        let mut float = false;
        if self.take(".") {
            float = true;
            if self.digits() == 0 {
                return Err(self.error("no digit after the point"));
            }
        }
        if self.take("e") || self.take("E") {
            float = true;
            let _sign = self.take("+") || self.take("-");
            if self.digits() == 0 {
                return Err(self.error("no exponent"));
            }
        }
        let number = &self.text[start..self.pos];
        if float {
            return number.parse().map(Value::Float).map_err(|_| self.error("bad number"));
        }
        if digits > MAX_INT_DIGITS {
            return Err(self.error("integer too long"));
        }
        // Only an overflow can fail here.
        Ok(Value::Int(number.parse().unwrap_or(if negative { i128::MIN } else { i128::MAX })))
    }

    fn array(&mut self, depth: usize) -> Result<Value, String> {
        self.pos += 1;
        let mut items = Vec::new();
        self.skip_space();
        if self.take("]") {
            return Ok(Value::Seq(items));
        }
        loop {
            items.push(self.value(depth + 1)?);
            self.skip_space();
            if self.take("]") {
                return Ok(Value::Seq(items));
            }
            if !self.take(",") {
                return Err(self.error("no ',' or ']'"));
            }
        }
    }

    fn object(&mut self, depth: usize) -> Result<Value, String> {
        self.pos += 1;
        let mut entries: Vec<(Value, Value)> = Vec::new();
        self.skip_space();
        if self.take("}") {
            return Ok(Value::Map(entries));
        }
        loop {
            self.skip_space();
            if self.peek() != Some(b'"') {
                return Err(self.error("no key"));
            }
            let key = Value::Str(self.string()?);
            self.skip_space();
            if !self.take(":") {
                return Err(self.error("no ':'"));
            }
            let value = self.value(depth + 1)?;
            // As in a Python dict: the last value, at the first one's place.
            match entries.iter_mut().find(|(seen, _)| *seen == key) {
                Some(entry) => entry.1 = value,
                None => entries.push((key, value)),
            }
            self.skip_space();
            if self.take("}") {
                return Ok(Value::Map(entries));
            }
            if !self.take(",") {
                return Err(self.error("no ',' or '}'"));
            }
        }
    }

    fn string(&mut self) -> Result<String, String> {
        self.pos += 1;
        let mut out = String::new();
        loop {
            let start = self.pos;
            while self.peek().is_some_and(|b| b != b'"' && b != b'\\' && b >= 0x20) {
                self.pos += 1;
            }
            out.push_str(&self.text[start..self.pos]);
            if self.take("\"") {
                return Ok(out);
            }
            if !self.take("\\") {
                return Err(self.error("string not closed, or a control character in it"));
            }
            let escape = self.peek().ok_or_else(|| self.error("string not closed"))?;
            self.pos += 1;
            out.push(match escape {
                b'"' | b'\\' | b'/' => char::from(escape),
                b'b' => '\x08',
                b'f' => '\x0c',
                b'n' => '\n',
                b'r' => '\r',
                b't' => '\t',
                b'u' => self.unicode_escape()?,
                _ => return Err(self.error("bad escape")),
            });
        }
    }

    fn unicode_escape(&mut self) -> Result<char, String> {
        let unit = self.hex4()?;
        if (0xD800..0xDC00).contains(&unit) {
            let after_high = self.pos;
            if self.take("\\u") {
                let low = self.hex4()?;
                if (0xDC00..0xE000).contains(&low) {
                    let code = 0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00);
                    return Ok(char::from_u32(code).expect("a surrogate pair is a character"));
                }
                self.pos = after_high;
            }
        }
        Ok(char::from_u32(unit)
            .or_else(|| char::from_u32(unit + SURROGATE_OFFSET))
            .expect("a surrogate plus the offset is a private-use character"))
    }

    fn hex4(&mut self) -> Result<u32, String> {
        let hex = self.text.as_bytes().get(self.pos..self.pos + 4).unwrap_or_default();
        if hex.len() != 4 || !hex.iter().all(u8::is_ascii_hexdigit) {
            return Err(self.error("bad \\u escape"));
        }
        self.pos += 4;
        Ok(hex.iter().fold(0, |code, b| code * 16 + char::from(*b).to_digit(16).expect("checked above")))
    }
}

/// `json.dumps(value, indent=2)`, with the surrogates [`loads`] kept.
pub fn dumps_indented(value: &Value) -> String {
    let mut out = String::new();
    write_value(&mut out, value, 0);
    out
}

fn write_value(out: &mut String, value: &Value, level: usize) {
    let new_line = |out: &mut String, level: usize| {
        out.push('\n');
        out.push_str(&"  ".repeat(level));
    };
    match value {
        Value::Str(s) => write_str(out, s),
        Value::Seq(items) if !items.is_empty() => {
            for (n, item) in items.iter().enumerate() {
                out.push(if n == 0 { '[' } else { ',' });
                new_line(out, level + 1);
                write_value(out, item, level + 1);
            }
            new_line(out, level);
            out.push(']');
        }
        Value::Map(entries) if !entries.is_empty() => {
            for (n, (key, item)) in entries.iter().enumerate() {
                out.push(if n == 0 { '{' } else { ',' });
                new_line(out, level + 1);
                write_value(out, key, level + 1);
                out.push_str(": ");
                write_value(out, item, level + 1);
            }
            new_line(out, level);
            out.push('}');
        }
        scalar_or_empty => out.push_str(&pyjson::dumps(scalar_or_empty, true)),
    }
}

fn write_str(out: &mut String, s: &str) {
    out.push('"');
    for part in s.split_inclusive(is_kept_surrogate) {
        let (text, surrogate) = match part.chars().next_back().filter(|c| is_kept_surrogate(*c)) {
            Some(c) => (&part[..part.len() - c.len_utf8()], Some(c as u32 - SURROGATE_OFFSET)),
            None => (part, None),
        };
        let quoted = pyjson::dumps(&Value::Str(text.to_owned()), true);
        out.push_str(&quoted[1..quoted.len() - 1]);
        if let Some(unit) = surrogate {
            out.push_str(&format!("\\u{unit:04x}"));
        }
    }
    out.push('"');
}

fn is_kept_surrogate(c: char) -> bool {
    ('\u{10d800}'..='\u{10dfff}').contains(&c)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_what_python_reads_and_writes_it_back() {
        let text = r#"{"a":[1,-0,2.50,true,null],"a":[1,{"b":[]}],"s":"\ud800x\ud83d\ude00\udc00\"\u017e","n":[NaN,-Infinity]}"#;
        let value = loads(text).unwrap();
        assert_eq!(
            dumps_indented(&value),
            "{\n  \"a\": [\n    1,\n    {\n      \"b\": []\n    }\n  ],\n  \
             \"s\": \"\\ud800x\\ud83d\\ude00\\udc00\\\"\\u017e\",\n  \"n\": [\n    NaN,\n    -Infinity\n  ]\n}"
        );
        assert_eq!(loads("1180591620717411303424"), Ok(Value::Int(1 << 70)));
        assert_eq!(loads(&"9".repeat(4300)), Ok(Value::Int(i128::MAX)));
    }

    #[test]
    fn refuses_what_python_refuses() {
        for text in ["", "\u{feff}{}", "{}x", "[1,]", "{\"a\":1,}", "{a:1}", "01", "1.", "-", "+1", "\"\t\"", "\"\\x\""]
        {
            assert!(loads(text).is_err(), "{text:?}");
        }
        assert!(loads(&"1".repeat(4301)).is_err());
        assert!(loads(&"[".repeat(100_000)).is_err());
    }
}

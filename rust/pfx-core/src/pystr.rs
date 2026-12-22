//! Python `str` semantics the mirrored code depends on. Rust's own
//! `lines()`/`trim()` differ (Python also splits on \x0b, \x1c, U+2028...),
//! and a manifest or YAML value must be cut exactly where Python cuts it.

/// `str.isspace()`: Unicode White_Space plus the \x1c..\x1f separators.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

/// `str.strip()`.
pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// `str.split()` (no argument): runs of whitespace, no empty parts.
pub fn split_whitespace(s: &str) -> Vec<&str> {
    s.split(is_space).filter(|p| !p.is_empty()).collect()
}

/// `str.splitlines()`.
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = s.char_indices().peekable();
    while let Some((i, c)) = chars.next() {
        let is_break =
            matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}');
        if !is_break {
            continue;
        }
        lines.push(&s[start..i]);
        let mut end = i + c.len_utf8();
        if c == '\r' {
            if let Some((j, '\n')) = chars.peek().copied() {
                chars.next();
                end = j + 1;
            }
        }
        start = end;
    }
    if start < s.len() {
        lines.push(&s[start..]);
    }
    lines
}

/// "a ~ b" collapsed like `" ".join(value.split())`.
pub fn collapse_whitespace(s: &str) -> String {
    split_whitespace(s).join(" ")
}

/// A control character as `ops._no_control` / `ops.ps_str` see one.
pub fn is_control(c: char) -> bool {
    (c as u32) < 32 || c as u32 == 127
}

/// Python `len()` of a str: code points, not bytes.
pub fn py_len(s: &str) -> usize {
    s.chars().count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splitlines_matches_python() {
        assert_eq!(splitlines("a\r\nb\rc\nd\x0be\u{2028}f\n"), ["a", "b", "c", "d", "e", "f"]);
        assert_eq!(splitlines("a\n\nb"), ["a", "", "b"]);
        assert!(splitlines("").is_empty());
        assert_eq!(splitlines("x\r"), ["x"]);
    }

    #[test]
    fn whitespace_matches_python() {
        assert_eq!(strip("\x1f a b\u{3000}\n"), "a b");
        assert_eq!(split_whitespace(" a\u{a0}b\t c "), ["a", "b", "c"]);
        assert_eq!(collapse_whitespace("  x \n y "), "x y");
    }
}

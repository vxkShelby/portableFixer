//! The shared PowerShell helper functions (`portablefix/ps_helpers.py`,
//! review A1): only the helpers a script calls, plus the helpers those call,
//! are put in front of it, in the fixed HELPERS order.

use crate::resources::ps_text;

/// Python's `re.IGNORECASE` folding for the characters that can matter
/// here: simple lowercase, plus the special pairs sre treats as equal
/// (dotless i, long s, dotted capital I).
fn fold(c: char) -> char {
    match c {
        '\u{131}' | '\u{130}' => 'i',
        '\u{17f}' => 's',
        _ => {
            let mut lower = c.to_lowercase();
            match (lower.next(), lower.next()) {
                (Some(l), None) => l,
                _ => c,
            }
        }
    }
}

/// Python's `\w` in a str pattern, or `-` (the helper-name boundary).
fn is_word_or_dash(c: char) -> bool {
    c.is_alphanumeric() || c == '_' || c == '-'
}

/// `(?<![\w-])name(?![\w-])`, case-insensitive.
fn calls(text: &str, name: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    let pattern: Vec<char> = name.chars().map(fold).collect();
    if pattern.len() > chars.len() {
        return false;
    }
    (0..=chars.len() - pattern.len()).any(|i| {
        chars[i..i + pattern.len()].iter().zip(&pattern).all(|(&c, &p)| fold(c) == p)
            && (i == 0 || !is_word_or_dash(chars[i - 1]))
            && chars.get(i + pattern.len()).is_none_or(|&c| !is_word_or_dash(c))
    })
}

/// The definitions `script` calls, each followed by "; "; "" for none.
pub fn helpers_for(script: &str) -> String {
    let helpers = &ps_text().helpers;
    let mut needed = vec![false; helpers.len()];
    let mut todo: Vec<&str> = vec![script];
    while let Some(text) = todo.pop() {
        for (i, (name, body)) in helpers.iter().enumerate() {
            if !needed[i] && calls(text, name) {
                needed[i] = true;
                todo.push(body);
            }
        }
    }
    helpers.iter().zip(needed).filter(|(_, n)| *n).map(|((_, body), _)| format!("{body}; ")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_whole_names_count() {
        assert!(calls("x; Remove-PfSafe $p", "Remove-PfSafe"));
        assert!(calls("REMOVE-PFSAFE", "Remove-PfSafe"));
        assert!(!calls("XRemove-PfSafe", "Remove-PfSafe"));
        assert!(!calls("Remove-PfSafe-2", "Remove-PfSafe"));
        assert!(!calls("-Remove-PfSafe", "Remove-PfSafe"));
        assert!(calls("(Remove-PfSafe)", "Remove-PfSafe"));
    }

    #[test]
    fn dependencies_come_along_in_helper_order() {
        let out = helpers_for("Get-PfProfiles $r $true");
        let profiles = out.find("function Get-PfProfiles").unwrap();
        let real_dir = out.find("function Test-PfRealDir").unwrap();
        assert!(real_dir < profiles, "HELPERS order: Test-PfRealDir is defined before Get-PfProfiles");
        assert_eq!(helpers_for("Write-Output 1"), "");
    }
}

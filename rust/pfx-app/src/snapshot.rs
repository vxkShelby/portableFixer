//! `portablefix/snapshot.py`, the part that compares two snapshots for the
//! batch summary and the report. The measuring half is `sysinfo.rs`.

use pfx_core::value::Value;
use std::collections::HashSet;

/// (snapshot key, i18n key, unit, more is better, the key that is False when
/// the value is only a lower bound).
type Metric = (&'static str, &'static str, &'static str, bool, Option<&'static str>);

const METRICS: [Metric; 6] = [
    ("free_gb", "snapshot_free_space", "gb", true, None),
    ("temp_user_mb", "snapshot_temp_user", "mb", false, Some("temp_user_complete")),
    ("temp_windows_mb", "snapshot_temp_windows", "mb", false, Some("temp_windows_complete")),
    ("recycle_bin_mb", "snapshot_recycle_bin", "mb", false, None),
    ("startup_entries", "snapshot_startup", "count", false, None),
    ("mem_available_mb", "snapshot_memory", "mb", true, None),
];

/// One line of the comparison, with the texts to show.
#[derive(Debug, Clone, PartialEq)]
pub struct Row {
    pub key: &'static str,
    pub label_key: &'static str,
    pub before: String,
    pub after: String,
    /// None: the change is not known (a lower bound on the wrong side).
    pub delta: Option<String>,
    /// An int when both sides are, as in Python.
    pub delta_value: Option<Value>,
    /// "good", "bad" or "same".
    pub trend: Option<&'static str>,
    pub lower_bound: bool,
}

/// Python's `round(value, digits)`: both round the exact binary value, ties to even.
pub(crate) fn round(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}").parse().expect("a formatted number")
}

/// `_number`. A number that is not finite is unknown (Python would raise on it).
fn number(snapshot: &Value, key: &str) -> Option<f64> {
    match snapshot.get(key)? {
        Value::Int(i) => Some(*i as f64),
        Value::Float(f) if f.is_finite() => Some(*f),
        _ => None,
    }
}

fn trim(value: f64) -> String {
    if value == value.trunc() {
        return format!("{:.0}", value + 0.0); // + 0.0: no "-0"
    }
    format!("{value:.2}").trim_end_matches('0').trim_end_matches('.').to_owned()
}

/// `format_value`; `unit` is "gb", "mb" (shown as MB or GB) or "count".
pub fn format_value(value: f64, unit: &str, signed: bool) -> String {
    let sign = match value {
        v if signed && v > 0.0 => "+",
        v if signed && v < 0.0 => "\u{2212}",
        _ => "",
    };
    let value = if signed { value.abs() } else { value };
    match unit {
        "gb" => format!("{sign}{} GB", trim(round(value, 2))),
        "mb" if value.abs() >= 1024.0 => format!("{sign}{} GB", trim(round(value / 1024.0, 2))),
        "mb" => format!("{sign}{} MB", trim(round(value, 1))),
        _ => format!("{sign}{}", trim(round(value, 2))),
    }
}

/// `compare_snapshots`: a row for every metric known on both sides. An old,
/// partial or damaged snapshot only gives fewer rows.
pub fn compare_snapshots(before: &Value, after: &Value) -> Vec<Row> {
    let mut rows = Vec::new();
    for (key, label_key, unit, up, complete_key) in METRICS {
        let (Some(b), Some(a)) = (number(before, key), number(after, key)) else { continue };
        let bound = |snapshot: &Value| complete_key.is_some_and(|k| snapshot.get(k) == Some(&Value::Bool(false)));
        let (b_bound, a_bound) = (bound(before), bound(after));
        let diff = round(a - b, 2);
        // A real "before" was at least b, so the real change is at most diff.
        let prefix = match (b_bound, a_bound) {
            (false, false) => Some(""),
            (true, false) if diff < 0.0 => Some("\u{2264} "),
            (false, true) if diff > 0.0 => Some("\u{2265} "),
            _ => None,
        };
        let shown =
            |bound, value| format!("{}{}", if bound { "\u{2265} " } else { "" }, format_value(value, unit, false));
        rows.push(Row {
            key,
            label_key,
            before: shown(b_bound, b),
            after: shown(a_bound, a),
            delta: prefix.map(|prefix| prefix.to_owned() + &format_value(diff, unit, true)),
            delta_value: prefix.map(|_| match (before.get(key), after.get(key)) {
                (Some(Value::Int(b)), Some(Value::Int(a))) => Value::Int(a.saturating_sub(*b)),
                _ => Value::Float(diff),
            }),
            trend: prefix.map(|_| match diff {
                0.0 => "same",
                d if (d > 0.0) == up => "good",
                _ => "bad",
            }),
            lower_bound: b_bound || a_bound,
        });
    }
    rows
}

/// `new_autostart_entries`: what starts with Windows now and did not at the
/// previous visit; None when either side has no list.
pub fn new_autostart_entries(previous: &Value, current: &Value) -> Option<Vec<String>> {
    let texts = |snapshot: &Value| match snapshot.get("autostart") {
        Some(Value::Seq(items)) => Some(items.iter().filter_map(|i| i.as_str().map(str::to_owned)).collect::<Vec<_>>()),
        _ => None,
    };
    let (before, now) = (texts(previous)?, texts(current)?);
    let known: HashSet<String> = before.into_iter().collect();
    Some(now.into_iter().filter(|entry| !known.contains(entry)).collect())
}

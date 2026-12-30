//! The data of a run's report, `report.build_report_data`, and what it is made
//! of: the health verdict (`health.py`), earlier reports (`history.py`), the
//! intake and outtake forms and the work time (`intake.py`).
//!
//! An audit log or report.json may be damaged or edited by hand: a value of
//! the wrong type must never stop the report.

use crate::branding::{clean_branding, clean_text};
use crate::json;
use crate::preflight::translate;
use crate::snapshot::{new_autostart_entries, round};
use pfx_core::audit::{audit_log_path, iso_utc};
use pfx_core::model::{ActionDef, ModuleDef};
use pfx_core::output::{clean_metric, AREAS, SEVERITIES};
use pfx_core::value::Value;
use pfx_core::{pyjson, pystr};
use std::path::{Path, PathBuf};

const SYSTEM_MODULE: &str = "_system";
/// `SCHEMA_VERSION`: raised when a key changes shape.
const SCHEMA_VERSION: i128 = 1;

// --- Values as Python treats them ---------------------------------------------

pub(super) fn string(text: impl Into<String>) -> Value {
    Value::Str(text.into())
}

fn strings<T: Into<String>>(items: impl IntoIterator<Item = T>) -> Value {
    Value::Seq(items.into_iter().map(string).collect())
}

fn count(n: usize) -> Value {
    Value::Int(n as i128)
}

pub(super) fn map<const N: usize>(entries: [(&str, Value); N]) -> Value {
    Value::Map(entries.into_iter().map(|(key, value)| (string(key), value)).collect())
}

/// `value.get(key, default)`.
fn get_or(value: &Value, key: &str, default: Value) -> Value {
    value.get(key).cloned().unwrap_or(default)
}

/// The items of a list, none when it is not one.
pub(super) fn items<'a>(value: &'a Value, key: &str) -> &'a [Value] {
    match value.get(key) {
        Some(Value::Seq(items)) => items,
        _ => &[],
    }
}

fn is_true(value: &Value, key: &str) -> bool {
    value.get(key) == Some(&Value::Bool(true))
}

pub(super) fn truthy<'a>(value: &'a Value, key: &str) -> Option<&'a Value> {
    value.get(key).filter(|v| v.is_truthy())
}

/// `str(value.get(key) or "")`.
pub(super) fn text_or_empty(value: &Value, key: &str) -> String {
    truthy(value, key).map(str_of).unwrap_or_default()
}

/// `isinstance(value, (int, float))`: a bool is an int in Python.
pub(super) fn number(value: &Value) -> Option<f64> {
    match value {
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        Value::Int(i) => Some(*i as f64),
        Value::Float(f) => Some(*f),
        _ => None,
    }
}

/// `a == b`: 0, 0.0 and False are equal.
pub(super) fn same(a: &Value, b: &Value) -> bool {
    match (number(a), number(b)) {
        (Some(a), Some(b)) => a == b,
        _ => a == b,
    }
}

pub(super) fn succeeded(action: &Value) -> bool {
    action.get("exit_code").is_some_and(|code| same(code, &Value::Int(0)))
}

/// `round(now - before, 2)`: an int when both are.
pub(super) fn change(now: &Value, before: &Value) -> Option<Value> {
    let int = |value: &Value| match value {
        Value::Bool(b) => Some(i128::from(*b)),
        other => other.as_int(),
    };
    Some(match (int(now), int(before)) {
        (Some(now), Some(before)) => Value::Int(now.saturating_sub(before)),
        _ => Value::Float(round(number(now)? - number(before)?, 2)),
    })
}

/// `str(value)` of a JSON value.
pub(crate) fn str_of(value: &Value) -> String {
    value.as_str().map_or_else(|| pyjson::repr(value), str::to_owned)
}

/// `Path.stem` and `Path.suffix` of a file name.
pub(crate) fn split_name(name: &str) -> (&str, &str) {
    match name.rfind('.') {
        Some(dot) if dot > 0 && dot + 1 < name.len() => name.split_at(dot),
        _ => (name, ""),
    }
}

// --- Dates --------------------------------------------------------------------

/// Seconds from 1970 to a date and time of day; None when there is no such date.
pub(crate) fn seconds_of([year, month, day, hour, minute, second]: [i64; 6]) -> Option<i64> {
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days_in_month = match month {
        2 => 28 + i64::from(leap),
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    };
    let valid = (1..=9999).contains(&year)
        && (1..=12).contains(&month)
        && (1..=days_in_month).contains(&day)
        && (0..24).contains(&hour)
        && (0..60).contains(&minute)
        && (0..60).contains(&second);
    // Howard Hinnant's days_from_civil, for years from 0 on.
    let y = if month <= 2 { year - 1 } else { year };
    let day_of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let days = 365 * y + y / 4 - y / 100 + y / 400 + day_of_year - 719_468;
    valid.then_some(days * 86_400 + hour * 3600 + minute * 60 + second)
}

/// Two-digit fields of `text` from `pos` on: CPython's `parse_hh_mm_ss_ff`,
/// oddities included. Hours, minutes, seconds, microseconds, and whether
/// something follows them.
fn clock_fields(text: &[u8], start: usize, end: usize) -> Option<([i64; 4], bool)> {
    let at = |pos: usize| text.get(pos).copied().unwrap_or(0);
    let digits = |pos: usize, count: usize| {
        (pos..pos + count).try_fold(0, |n, p| at(p).is_ascii_digit().then(|| n * 10 + i64::from(at(p) - b'0')))
    };
    let mut fields = [0; 4];
    let mut pos = start;
    let mut separated = true;
    for i in 0..3 {
        fields[i] = digits(pos, 2)?;
        let next = at(pos + 2);
        pos += 3;
        if i == 0 {
            separated = next == b':';
        }
        if pos >= end {
            return Some((fields, next != 0));
        }
        match next {
            b':' if separated => {}
            b'.' | b',' => break,
            _ if !separated => pos -= 1,
            _ => return None,
        }
    }
    let count = (end - pos).min(6);
    fields[3] = digits(pos, count)? * 10_i64.pow(6 - count as u32);
    pos += count;
    while at(pos).is_ascii_digit() {
        pos += 1;
    }
    Some((fields, at(pos) != 0))
}

/// `datetime.fromisoformat(text)`: the wall clock in microseconds from 1970,
/// and the offset of its zone if it names one. shortcut: week dates
/// (2026-W51-4) are not read; no version ever wrote one.
pub(crate) fn from_iso(text: &str) -> Option<(i64, Option<i64>)> {
    let bytes = text.as_bytes();
    let number = |range: std::ops::Range<usize>| {
        let part = text.get(range).filter(|p| p.bytes().all(|b| b.is_ascii_digit()))?;
        part.parse::<i64>().ok()
    };
    let dashes = bytes.get(4) == Some(&b'-');
    let (month, day, date_end) = if dashes { (5..7, 8..10, 10) } else { (4..6, 6..8, 8) };
    if dashes && bytes.get(7) != Some(&b'-') {
        return None;
    }
    let mut fields = [number(0..4)?, number(month)?, number(day)?, 0, 0, 0];
    let mut micros = 0;
    let mut zone = None;
    if bytes.len() > date_end {
        // Any one character separates the date from the time.
        let start = date_end + text[date_end..].chars().next()?.len_utf8();
        let end = bytes.len();
        // CPython looks at the first byte even when there is none.
        let sign = (start..end).find(|p| matches!(bytes[*p], b'+' | b'-' | b'Z')).unwrap_or(end);
        let ([hour, minute, second, fraction], more) = clock_fields(bytes, start, sign)?;
        fields[3..].copy_from_slice(&[hour, minute, second]);
        micros = fraction;
        match bytes.get(sign) {
            None if more => return None,
            None => {}
            Some(b'Z') if sign + 1 < end => return None,
            Some(b'Z') => zone = Some(0),
            Some(sign_char) => {
                let ([h, m, s, us], more) = clock_fields(bytes, sign + 1, end)?;
                let offset = ((h * 60 + m) * 60 + s) * 1_000_000 + us;
                if more || offset >= 86_400_000_000 {
                    return None;
                }
                zone = Some(if *sign_char == b'-' { -offset } else { offset });
            }
        }
    }
    Some((seconds_of(fields)? * 1_000_000 + micros, zone))
}

// --- Health (`health.py`) -------------------------------------------------------

fn rank(finding: &Value) -> Option<usize> {
    let severity = finding.get("severity")?.as_str()?;
    SEVERITIES.iter().position(|s| *s == severity)
}

/// `latest_findings`: the newest finding of each id, over audit entries or
/// report actions in the order they ran.
pub fn latest_findings(entries: &[Value]) -> Vec<&Value> {
    let mut latest: Vec<&Value> = Vec::new();
    for entry in entries.iter().filter(|e| truthy(e, "dry_run").is_none()) {
        for finding in items(entry, "findings") {
            if let Some(id @ Value::Str(_)) = finding.get("id") {
                latest.retain(|f| f.get("id") != Some(id));
                latest.push(finding);
            }
        }
    }
    latest
}

/// `area_verdicts`: every area's worst severity ("unknown" when nothing
/// reported on it) and its findings, worst first.
pub fn area_verdicts<'a>(findings: &[&'a Value]) -> Vec<(&'static str, &'static str, Vec<&'a Value>)> {
    let verdict = |area: &'static str| {
        let of_area = |f: &&Value| f.get("area").and_then(Value::as_str) == Some(area) && rank(f).is_some();
        let mut found: Vec<&Value> = findings.iter().copied().filter(of_area).collect();
        found.sort_by_key(|f| std::cmp::Reverse(rank(f)));
        (area, found.first().and_then(|f| rank(f)).map_or("unknown", |rank| SEVERITIES[rank]), found)
    };
    AREAS.into_iter().map(verdict).collect()
}

/// `problems`: the findings that need something done.
pub fn problems<'a>(findings: &[&'a Value]) -> Vec<&'a Value> {
    findings.iter().copied().filter(|f| rank(f) > Some(0)).collect()
}

/// `recommended_fixes`: the fix action ids of every problem, each once.
pub fn recommended_fixes<'a>(findings: &[&'a Value]) -> Vec<&'a Value> {
    let mut fixes: Vec<&Value> = Vec::new();
    for fix in problems(findings).into_iter().flat_map(|f| items(f, "fix")) {
        if !fixes.contains(&fix) {
            fixes.push(fix);
        }
    }
    fixes
}

/// `client_summary`: Found / Fixed / Recommended for the top of the report.
pub fn client_summary(actions: &[Value], language: &str, label_of: impl Fn(&str) -> Option<String>) -> Value {
    let findings = latest_findings(actions);
    let mut open = problems(&findings);
    open.sort_by_key(|f| std::cmp::Reverse(rank(f)));
    let message_key = if language == "en" { "msg_en" } else { "msg_sk" };
    let found = open.into_iter().map(|f| {
        map([
            ("id", get_or(f, "id", Value::Null)),
            ("severity", get_or(f, "severity", Value::Null)),
            ("area", get_or(f, "area", Value::Null)),
            ("message", truthy(f, message_key).cloned().unwrap_or_else(|| get_or(f, "msg_en", string("")))),
        ])
    });

    let id = |action: &Value| get_or(action, "action_id", Value::Null);
    let done: Vec<&Value> = actions.iter().filter(|a| succeeded(a) && truthy(a, "dry_run").is_none()).collect();
    // Once per action id: one that ran twice is one fix.
    let mut fixed: Vec<(Value, Value)> = Vec::new();
    for action in &done {
        let risk = action.get("risk").and_then(Value::as_str);
        if truthy(action, "already_applied").is_some() || matches!(risk, Some("SAFE" | "UNKNOWN")) {
            continue;
        }
        let id = id(action);
        let label = truthy(action, "label").cloned().unwrap_or_else(|| id.clone());
        match fixed.iter_mut().find(|(seen, _)| same(seen, &id)) {
            Some(entry) => *entry = (id, label),
            None => fixed.push((id, label)),
        }
    }
    let recommended: Vec<(Value, Value)> = recommended_fixes(&findings)
        .into_iter()
        .filter(|fix| !done.iter().any(|a| same(&id(a), fix)))
        .map(|fix| {
            let ran = actions.iter().rev().find(|a| same(&id(a), fix));
            let label = ran.and_then(|a| truthy(a, "label")).cloned();
            let label = label.or_else(|| label_of(fix.as_str()?).filter(|l| !l.is_empty()).map(Value::Str));
            (fix.clone(), label.unwrap_or_else(|| fix.clone()))
        })
        .collect();
    let labelled = |list: Vec<(Value, Value)>| {
        Value::Seq(list.into_iter().map(|(id, label)| map([("action_id", id), ("label", label)])).collect())
    };
    map([("found", Value::Seq(found.collect())), ("fixed", labelled(fixed)), ("recommended", labelled(recommended))])
}

// --- Earlier reports (`history.py`) ---------------------------------------------

/// A report is a few KB; anything this large is not one of ours.
const MAX_REPORT_BYTES: u64 = 10 * 1024 * 1024;
/// `CLIENT_SUFFIX`: ends the name of the redacted copy for the client.
pub(crate) const CLIENT_SUFFIX: &str = "_client";
/// `_MAX_PREVIOUS_REPORT_CANDIDATES`: how many damaged reports are stepped over.
const MAX_PREVIOUS_CANDIDATES: usize = 20;

/// `RunSummary`.
#[derive(Debug, Clone, PartialEq)]
pub struct RunSummary {
    pub run_id: String,
    pub generated_at: String,
    pub action_count: usize,
    pub failed_count: usize,
    /// True only when every action was a DRY-RUN.
    pub dry_run: bool,
    pub html_path: Option<PathBuf>,
    pub json_path: PathBuf,
}

impl RunSummary {
    /// `display_date`: local time, or what the report says when it is no date.
    #[cfg(windows)]
    pub fn display_date(&self) -> String {
        use crate::visits::{local_iso, minute_text, parse_iso};
        match parse_iso(&self.generated_at).and_then(local_iso) {
            Some(local) => minute_text(&local),
            None if self.generated_at.is_empty() => "?".into(),
            None => self.generated_at.clone(),
        }
    }
}

/// `run_report_paths`: (html, json) of the technician's report.
pub fn run_report_paths(reports_dir: &Path, hostname: &str, run_id: &str) -> (PathBuf, PathBuf) {
    let path = |suffix| reports_dir.join(format!("{hostname}_{run_id}{suffix}"));
    (path(".html"), path(".json"))
}

/// `client_report_paths`: (html, json) of the redacted copy.
pub fn client_report_paths(reports_dir: &Path, run_id: &str) -> (PathBuf, PathBuf) {
    run_report_paths(reports_dir, "pc", &format!("{run_id}{CLIENT_SUFFIX}"))
}

/// A report.json; None when it cannot be read or is no JSON.
pub(crate) fn read_json(path: &Path) -> Option<Value> {
    if std::fs::metadata(path).ok()?.len() > MAX_REPORT_BYTES {
        return None;
    }
    json::loads(&std::fs::read_to_string(path).ok()?).ok()
}

/// The names of this computer's report files, newest first: run ids start with
/// the UTC time.
fn report_names(reports_dir: &Path, hostname: &str) -> Vec<String> {
    let prefix = format!("{hostname}_");
    let entries = std::fs::read_dir(reports_dir).into_iter().flatten().flatten();
    let mut names: Vec<String> = entries
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .filter(|name| name.starts_with(&prefix) && name.to_ascii_lowercase().ends_with(".json"))
        .collect();
    names.sort_by(|a, b| b.cmp(a));
    names
}

/// This computer's earlier runs with their reports, newest first; read one by one.
fn runs<'a>(
    reports_dir: &'a Path,
    hostname: &str,
    exclude_run_id: Option<&'a str>,
) -> impl Iterator<Item = (RunSummary, Value)> + 'a {
    let names = report_names(reports_dir, hostname).into_iter();
    names.filter(|name| !split_name(name).0.ends_with(CLIENT_SUFFIX)).filter_map(move |name| {
        let json_path = reports_dir.join(&name);
        let data = read_json(&json_path)?;
        let Some(Value::Seq(actions)) = data.get("actions") else { return None };
        let actions: Vec<&Value> = actions.iter().filter(|a| matches!(a, Value::Map(_))).collect();
        let html_path = json_path.with_extension("html");
        let summary = RunSummary {
            run_id: data.get("run_id").map_or_else(|| split_name(&name).0.to_owned(), str_of),
            generated_at: data.get("generated_at").map(str_of).unwrap_or_default(),
            action_count: actions.len(),
            failed_count: actions.iter().filter(|a| !succeeded(a)).count(),
            dry_run: actions.iter().all(|a| is_true(a, "dry_run")),
            html_path: html_path.exists().then_some(html_path),
            json_path,
        };
        (exclude_run_id != Some(summary.run_id.as_str())).then_some((summary, data))
    })
}

/// `recent_runs`.
pub fn recent_runs(reports_dir: &Path, hostname: &str, limit: usize, exclude_run_id: Option<&str>) -> Vec<RunSummary> {
    runs(reports_dir, hostname, exclude_run_id).take(limit).map(|(summary, _)| summary).collect()
}

fn same_device(a: &Value, b: &Value) -> bool {
    ["kind", "device"].iter().all(|key| a.get(key) == b.get(key))
}

/// `latest_metrics`: the newest metrics record of each device.
pub fn latest_metrics(actions: &[Value]) -> Vec<Value> {
    let mut latest: Vec<Value> = Vec::new();
    for metric in actions.iter().flat_map(|a| items(a, "metrics")).filter_map(clean_metric) {
        match latest.iter_mut().find(|seen| same_device(seen, &metric)) {
            Some(seen) => *seen = metric,
            None => latest.push(metric),
        }
    }
    latest
}

/// `metric_trends`: a row per device of `current` that an earlier report
/// measured too, with the change since then.
pub fn metric_trends(
    reports_dir: &Path,
    hostname: &str,
    current: Vec<Value>,
    exclude_run_id: Option<&str>,
    limit: usize,
) -> Vec<Value> {
    let mut rows = Vec::new();
    if current.is_empty() {
        return rows;
    }
    let mut pending = current;
    for (run, data) in runs(reports_dir, hostname, exclude_run_id).take(limit) {
        let earlier = latest_metrics(items(&data, "actions"));
        pending.retain(|now| {
            let Some(before) = earlier.iter().find(|before| same_device(before, now)) else { return true };
            let Value::Map(fields) = now else { return false };
            // After kind, device and name come the measured values.
            let values = fields[3..].iter().filter_map(|(field, now)| {
                let before = before.get(field.as_str()?)?;
                let change = change(now, before)?;
                let row = [("field", field), ("now", now), ("before", before), ("change", &change)];
                Some(map(row.map(|(key, value)| (key, value.clone()))))
            });
            let values: Vec<Value> = values.collect();
            if !values.is_empty() {
                rows.push(map([
                    ("kind", get_or(now, "kind", Value::Null)),
                    ("device", get_or(now, "device", Value::Null)),
                    ("name", get_or(now, "name", string(""))),
                    ("previous_run_id", string(&run.run_id)),
                    ("previous_generated_at", string(&run.generated_at)),
                    ("values", Value::Seq(values)),
                ]));
            }
            false
        });
        if pending.is_empty() {
            break;
        }
    }
    rows
}

/// `typical_durations`: action id and the median seconds of its real runs.
pub fn typical_durations(reports_dir: &Path, hostname: &str, limit: usize) -> Vec<(String, f64)> {
    let mut samples: Vec<(String, Vec<f64>)> = Vec::new();
    for (_, data) in runs(reports_dir, hostname, None).take(limit) {
        for action in items(&data, "actions") {
            let seconds = action.get("duration_sec").and_then(number).filter(|s| *s > 0.0);
            let Some(seconds) = seconds.filter(|_| !is_true(action, "dry_run")) else { continue };
            let id = action.get("action_id").map_or_else(|| "None".into(), str_of);
            match samples.iter_mut().find(|(seen, _)| *seen == id) {
                Some((_, values)) => values.push(seconds),
                None => samples.push((id, vec![seconds])),
            }
        }
    }
    let median = |mut values: Vec<f64>| {
        values.sort_by(f64::total_cmp);
        let middle = values.len() / 2;
        if values.len() % 2 == 1 {
            values[middle]
        } else {
            (values[middle - 1] + values[middle]) / 2.0
        }
    };
    samples.into_iter().map(|(id, values)| (id, median(values))).collect()
}

/// `_find_previous_report`: the newest earlier report that can be read.
fn previous_report(reports_dir: &Path, hostname: &str, run_id: &str) -> Option<Value> {
    // This run's own report is written again after every batch.
    let own = (!run_id.is_empty()).then(|| format!("{hostname}_{run_id}.json"));
    report_names(reports_dir, hostname)
        .into_iter()
        .filter(|name| Some(name) != own.as_ref())
        .take(MAX_PREVIOUS_CANDIDATES)
        .filter_map(|name| read_json(&reports_dir.join(name)))
        .find(|data| matches!(data, Value::Map(_)))
}

/// `_build_comparison`.
fn comparison(previous: &Value, action_count: usize, snapshot_after: &Value) -> Value {
    let free = |snapshot: Option<&Value>| snapshot.and_then(|s| s.get("free_gb")).cloned().unwrap_or(Value::Null);
    let delta = change(&free(Some(snapshot_after)), &free(previous.get("snapshot_after")));
    map([
        ("previous_run_id", get_or(previous, "run_id", Value::Null)),
        ("previous_generated_at", get_or(previous, "generated_at", Value::Null)),
        ("free_gb_delta", delta.unwrap_or(Value::Null)),
        ("previous_action_count", count(items(previous, "actions").len())),
        ("action_count", count(action_count)),
    ])
}

/// `_check_drift`: the actions applied at the last visit and not any more, sorted.
fn check_drift(previous: Option<&Value>, current: &Value) -> Vec<String> {
    let (Some(before), Some(Value::Map(now))) = (previous.and_then(|s| s.get("checks")), current.get("checks")) else {
        return Vec::new();
    };
    let state = |value: Option<&Value>, wanted: &str| value.and_then(Value::as_str) == Some(wanted);
    let mut drift: Vec<String> = now
        .iter()
        .filter(|(_, now)| state(Some(now), "NOT_APPLIED"))
        .filter_map(|(id, _)| id.as_str().filter(|id| state(before.get(id), "APPLIED")).map(str::to_owned))
        .collect();
    drift.sort();
    drift
}

// --- Intake, outtake and work time (`intake.py`) --------------------------------

const EVENT_KINDS: [&str; 4] = ["intake", "outtake", "work_timer", "batch_duration"];
const CONDITION_FLAGS: [&str; 4] = ["scratches", "cracked_screen", "missing_keys", "liquid_damage"];
const BACKUP_CHOICES: [&str; 2] = ["requested", "waiver"];
const PASSWORD_CHOICES: [&str; 3] = ["not_needed", "given_by_client", "reset"];
const OUTTAKE_CHECKS: [&str; 9] =
    ["wifi", "sound", "camera", "keyboard", "usb", "charging", "display", "microphone", "touchpad"];
pub(super) const CHECK_RESULTS: [&str; 3] = ["pass", "fail", "na"];
/// One batch longer than this is a clock jump or a damaged entry, not work.
const MAX_BATCH_SECONDS: i128 = 7 * 24 * 3600;

/// `_choice`.
fn choice(value: Option<&Value>, choices: &[&'static str]) -> Option<&'static str> {
    let text = value?.as_str()?;
    choices.iter().copied().find(|c| *c == text)
}

/// `IntakeForm`. There is no field for a password, only how it was handled.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct IntakeForm {
    pub problem: String,
    pub condition: String,
    pub condition_flags: Vec<&'static str>,
    pub accessories: String,
    pub backup: Option<&'static str>,
    pub password_handling: Option<&'static str>,
}

impl IntakeForm {
    /// `from_dict`: only known fields and values.
    pub fn from_value(raw: &Value) -> IntakeForm {
        let flags = items(raw, "condition_flags");
        IntakeForm {
            problem: clean_text(raw.get("problem"), 2000),
            condition: clean_text(raw.get("condition"), 1000),
            condition_flags: CONDITION_FLAGS
                .into_iter()
                .filter(|f| flags.iter().any(|v| v.as_str() == Some(f)))
                .collect(),
            accessories: clean_text(raw.get("accessories"), 500),
            backup: choice(raw.get("backup"), &BACKUP_CHOICES),
            password_handling: choice(raw.get("password_handling"), &PASSWORD_CHOICES),
        }
    }

    fn fields(&self) -> Value {
        map([
            ("problem", string(&self.problem)),
            ("condition", string(&self.condition)),
            ("condition_flags", strings(self.condition_flags.iter().copied())),
            ("accessories", string(&self.accessories)),
            ("backup", string(self.backup.unwrap_or_default())),
            ("password_handling", string(self.password_handling.unwrap_or_default())),
        ])
    }

    /// `to_dict`: always the cleaned form.
    pub fn to_value(&self) -> Value {
        IntakeForm::from_value(&self.fields()).fields()
    }

    pub fn is_empty(&self) -> bool {
        IntakeForm::from_value(&self.fields()) == IntakeForm::default()
    }
}

/// `OuttakeForm`.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct OuttakeForm {
    /// (check, result); a check not made is missing.
    pub checks: Vec<(&'static str, &'static str)>,
    pub handed_to: String,
    /// Local time as the technician set it, only with `handed_to`.
    pub handed_at: String,
}

impl OuttakeForm {
    pub fn from_value(raw: &Value) -> OuttakeForm {
        let handed_to = clean_text(raw.get("handed_to"), 120);
        let result = |key| choice(raw.get("checks")?.get(key), &CHECK_RESULTS);
        OuttakeForm {
            checks: OUTTAKE_CHECKS.into_iter().filter_map(|key| Some((key, result(key)?))).collect(),
            handed_at: if handed_to.is_empty() { String::new() } else { clean_text(raw.get("handed_at"), 32) },
            handed_to,
        }
    }

    fn fields(&self) -> Value {
        let checks = self.checks.iter().map(|(key, result)| (string(*key), string(*result))).collect();
        map([
            ("checks", Value::Map(checks)),
            ("handed_to", string(&self.handed_to)),
            ("handed_at", string(&self.handed_at)),
        ])
    }

    pub fn to_value(&self) -> Value {
        OuttakeForm::from_value(&self.fields()).fields()
    }

    pub fn is_empty(&self) -> bool {
        OuttakeForm::from_value(&self.fields()) == OuttakeForm::default()
    }
}

/// `form_to_output`: a form's `to_value()` as the audit entry's one line.
pub fn form_to_output(form: &Value) -> String {
    fn sorted(value: &Value) -> Value {
        let Value::Map(entries) = value else { return value.clone() };
        let mut entries: Vec<_> = entries.iter().map(|(key, value)| (key.clone(), sorted(value))).collect();
        entries.sort_by(|a, b| a.0.as_str().cmp(&b.0.as_str()));
        Value::Map(entries)
    }
    pyjson::dumps(&sorted(form), false)
}

/// `_system_events`.
fn system_events<'a>(entries: &'a [Value], kind: &'a str) -> impl DoubleEndedIterator<Item = &'a Value> {
    let is = |entry: &Value, key: &str, text: &str| entry.get(key).and_then(Value::as_str) == Some(text);
    entries.iter().filter(move |e| is(e, "module_id", SYSTEM_MODULE) && is(e, "action_id", kind))
}

/// `_parse_output`: the JSON object an event holds.
fn event_data(entry: &Value) -> Option<Value> {
    json::loads(entry.get("output")?.as_str()?).ok().filter(|data| matches!(data, Value::Map(_)))
}

/// The last form saved in the run, with its time. A torn entry is passed over.
fn latest_form(entries: &[Value], kind: &str) -> Option<(Value, String)> {
    system_events(entries, kind).rev().find_map(|e| Some((event_data(e)?, text_or_empty(e, "timestamp"))))
}

/// `latest_intake`; None also when the last save cleared the form.
pub fn latest_intake(entries: &[Value]) -> Option<(IntakeForm, String)> {
    let (raw, timestamp) = latest_form(entries, "intake")?;
    Some((IntakeForm::from_value(&raw), timestamp)).filter(|(form, _)| !form.is_empty())
}

/// `latest_outtake`.
pub fn latest_outtake(entries: &[Value]) -> Option<(OuttakeForm, String)> {
    let (raw, timestamp) = latest_form(entries, "outtake")?;
    Some((OuttakeForm::from_value(&raw), timestamp)).filter(|(form, _)| !form.is_empty())
}

/// `batch_seconds`: (seconds, batches) of the run without its DRY-RUNs.
pub fn batch_seconds(entries: &[Value]) -> (i128, usize) {
    system_events(entries, "batch_duration")
        .filter(|entry| !is_true(entry, "dry_run"))
        .filter_map(|entry| event_data(entry)?.get("seconds")?.as_int())
        .filter(|seconds| (0..=MAX_BATCH_SECONDS).contains(seconds))
        .fold((0, 0), |(total, count), seconds| (total + seconds, count + 1))
}

/// `TimerState`; times in microseconds from 1970.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct TimerState {
    /// Closed start-stop intervals only.
    pub stopped_seconds: i64,
    pub running_since: Option<i64>,
}

impl TimerState {
    pub fn total_seconds(&self, now: i64) -> i64 {
        self.stopped_seconds + self.running_since.map_or(0, |since| ((now - since) / 1_000_000).max(0))
    }
}

/// `timer_state`: a second start or stop is ignored, an interval that runs
/// backwards counts as zero.
pub fn timer_state(entries: &[Value]) -> TimerState {
    let mut state = TimerState::default();
    for entry in system_events(entries, "work_timer") {
        let time = entry.get("timestamp").and_then(|t| from_iso(&str_of(t)));
        // Audit times are UTC; one without a zone is taken as UTC.
        let Some(when) = time.map(|(wall, offset)| wall - offset.unwrap_or(0)) else { continue };
        match (entry.get("decision").and_then(Value::as_str), state.running_since) {
            (Some("start"), None) => state.running_since = Some(when),
            (Some("stop"), Some(_)) => {
                state = TimerState { stopped_seconds: state.total_seconds(when), running_since: None }
            }
            _ => {}
        }
    }
    state
}

/// `format_duration`: "1 h 05 min", "12 min", "45 s".
pub fn format_duration(seconds: i128) -> String {
    match seconds.max(0) {
        s @ 0..60 => format!("{s} s"),
        s @ 60..3600 => format!("{} min", s / 60),
        s => format!("{} h {:02} min", s / 3600, s % 3600 / 60),
    }
}

/// `_build_intake`: the codes are for machines, the labels for the page.
fn intake_data(entries: &[Value], language: &str) -> Option<Value> {
    let (form, timestamp) = latest_intake(entries)?;
    let label = |field: &str, code: &str| translate(&format!("intake_{field}_{code}"), language).to_owned();
    let Value::Map(mut data) = form.to_value() else { return None };
    let more = [
        ("timestamp", string(timestamp)),
        ("condition_labels", strings(form.condition_flags.iter().map(|flag| label("flag", flag)))),
        ("backup_label", string(form.backup.map(|code| label("backup", code)).unwrap_or_default())),
        (
            "password_handling_label",
            string(form.password_handling.map(|code| label("password", code)).unwrap_or_default()),
        ),
    ];
    data.extend(more.map(|(key, value)| (string(key), value)));
    Some(Value::Map(data))
}

/// `_build_outtake`.
fn outtake_data(entries: &[Value], language: &str) -> Option<Value> {
    let (form, timestamp) = latest_outtake(entries)?;
    let checks = form.checks.iter().map(|(key, result)| {
        map([
            ("key", string(*key)),
            ("label", string(translate(&format!("outtake_check_{key}"), language))),
            ("result", string(*result)),
            ("result_label", string(translate(&format!("outtake_result_{result}"), language))),
        ])
    });
    Some(map([
        ("timestamp", string(timestamp)),
        ("checks", Value::Seq(checks.collect())),
        ("handed_to", string(form.handed_to)),
        ("handed_at", string(form.handed_at)),
    ]))
}

/// `_build_work_time`.
fn work_time(entries: &[Value], now: i64) -> Option<Value> {
    let (batch_seconds, batches) = batch_seconds(entries);
    let timer = timer_state(entries);
    let timer_seconds = timer.total_seconds(now);
    (batches != 0 || timer_seconds != 0 || timer.running_since.is_some()).then(|| {
        map([
            ("batch_seconds", Value::Int(batch_seconds)),
            ("batch_count", count(batches)),
            ("timer_seconds", Value::Int(timer_seconds.into())),
            ("timer_running", Value::Bool(timer.running_since.is_some())),
        ])
    })
}

// --- Safety events ----------------------------------------------------------------

/// Subjects of the Programs and winget panels; no catalog module id starts with "_".
pub(super) const UNINSTALL: &str = "_uninstaller/";
const LEFTOVER: &str = "_uninstaller/orphan_cleanup:";
const WINGET: &str = "_winget/";
/// The leftover prefix is itself an uninstaller one, so it goes first.
const PANELS: [(&str, &str, &str); 3] = [
    (LEFTOVER, "report_subject_leftover", "{name}"),
    (UNINSTALL, "report_subject_uninstall", "{name}"),
    (WINGET, "report_subject_winget", "{package}"),
];

fn find_action<'a>(modules: &'a [ModuleDef], module_id: &str, action_id: &str) -> Option<&'a ActionDef> {
    modules.iter().filter(|m| m.module_id == module_id).flat_map(|m| &m.actions).find(|a| a.id == action_id)
}

/// `_find_action_by_id`: action ids are unique across the catalog.
fn action_label(modules: &[ModuleDef], action_id: &str, language: &str) -> Option<String> {
    modules.iter().flat_map(|m| &m.actions).find(|a| a.id == action_id).map(|a| a.label(language).to_owned())
}

/// `_guarded_subjects_label` or `_subject_label`: what an event was about, in
/// the report's language. One restore point can guard several programs.
fn subject_label(subject: &str, subjects: &[String], modules: &[ModuleDef], language: &str) -> String {
    for (prefix, key, place) in PANELS {
        let Some(name) = subject.strip_prefix(prefix) else { continue };
        let guarded: Vec<&str> = subjects
            .iter()
            .filter(|item| prefix != UNINSTALL || !item.starts_with(LEFTOVER))
            .filter_map(|item| item.strip_prefix(prefix))
            .collect();
        let name = if guarded.len() < 2 { name.to_owned() } else { guarded.join(", ") };
        return translate(key, language).replace(place, &name);
    }
    let Some((module_id, action_id)) = subject.split_once('/') else { return String::new() };
    find_action(modules, module_id, action_id).map_or(action_id, |a| a.label(language)).to_owned()
}

/// What one of PortableFix's own English sentences names between `prefix` and
/// `end`; the sentence ends the text, only white space may follow.
fn named_last<'a>(output: &'a str, prefix: &str, end: &str) -> Option<&'a str> {
    let text = output.trim_end_matches(pystr::is_space).strip_suffix(end)?;
    text.match_indices(prefix).map(|(at, _)| &text[at + prefix.len()..]).find(|named| is_one_line(named))
}

fn is_one_line(text: &str) -> bool {
    !text.is_empty() && !text.contains('\n')
}

/// `_RESTART_SAVED`.
pub(super) fn restart_saved(output: &str) -> Option<&str> {
    named_last(output, "Saved to continue after the restart: ", ".")
}

/// `_RESTART_NOT_SAVED`.
pub(super) fn restart_unsaved(output: &str) -> Option<&str> {
    let prefix = "Could not save the rest of the batch (";
    output.match_indices(prefix).find_map(|(at, _)| {
        let ids = output[at + prefix.len()..].split_once(") - start it again by hand")?.0;
        Some(ids).filter(|ids| is_one_line(ids))
    })
}

/// `_RESUME_HIVE_MISSING`.
pub(super) fn hive_backup_missing(output: &str) -> Option<&str> {
    named_last(output, "Registry hive backup of the first half not found: ", ".")
}

/// The action ids a restart or resume event names (`_RESUME_PATTERNS`); None
/// for another kind of event.
fn resumed_ids<'a>(kind: &str, output: &'a str) -> Option<Option<&'a str>> {
    let last = |prefix, end| named_last(output, prefix, end);
    Some(match kind {
        "restart_pending" => restart_saved(output).or_else(|| restart_unsaved(output)),
        "resumed_after_reboot" => last("Continuing the batch after a restart (", ").").and_then(|text| {
            let rest = text.trim_start_matches(|c: char| c.is_ascii_digit());
            rest.strip_prefix(" action(s): ").filter(|ids| !ids.is_empty() && rest.len() < text.len())
        }),
        "resume_skipped" => last("Not in this version's catalog, not continued: ", "."),
        "resume_declined" => last("Technician declined to continue the batch after the restart: ", "."),
        _ => return None,
    })
}

/// `_build_event`.
fn build_event(entry: &Value, modules: &[ModuleDef], language: &str) -> Value {
    let subject = text_or_empty(entry, "subject");
    let subjects: Vec<String> = items(entry, "subjects").iter().map(str_of).collect();
    let kind = get_or(entry, "action_id", Value::Null);
    let resumed = resumed_ids(kind.as_str().unwrap_or(""), &text_or_empty(entry, "output")).map(|ids| {
        let ids = ids.into_iter().flat_map(|ids| ids.split(',')).map(pystr::strip);
        strings(ids.map(|id| action_label(modules, id, language).unwrap_or_else(|| id.to_owned())))
    });
    let label = subject_label(&subject, &subjects, modules, language);
    let Value::Map(mut event) = map([
        ("timestamp", get_or(entry, "timestamp", Value::Null)),
        ("kind", kind),
        ("exit_code", get_or(entry, "exit_code", Value::Null)),
        ("dry_run", get_or(entry, "dry_run", Value::Null)),
        ("output", get_or(entry, "output", string(""))),
        ("subject", string(subject)),
        ("subject_label", string(label)),
        ("subjects", strings(subjects)),
        ("risk", truthy(entry, "risk").cloned().unwrap_or_else(|| string(""))),
        ("warning_text", get_or(entry, "warning_text", string(""))),
        ("decision", get_or(entry, "decision", string(""))),
        ("restore_point_sequence", get_or(entry, "restore_point_sequence", Value::Null)),
    ]) else {
        unreachable!("map() makes a mapping")
    };
    if let Some(labels) = resumed {
        event.push((string("action_labels"), labels));
    }
    Value::Map(event)
}

/// `_summarize_restore_points`: the answer to "continue without one?" belongs
/// to the latest point of the same subject.
fn restore_points(events: &[Value]) -> Value {
    struct Point<'a> {
        event: &'a Value,
        subject: &'a str,
        decision: Option<&'a Value>,
    }
    let mut points: Vec<Point> = Vec::new();
    for event in events {
        let subject = event.get("subject").and_then(Value::as_str).unwrap_or("");
        match event.get("kind").and_then(Value::as_str) {
            Some("restore_point") => points.push(Point { event, subject, decision: None }),
            Some("restore_point_decision") => {
                let same_subject = |p: &&mut Point| subject.is_empty() || p.subject.is_empty() || p.subject == subject;
                if let Some(point) = points.iter_mut().rev().find(same_subject) {
                    point.decision = point.decision.or(truthy(event, "decision"));
                }
            }
            _ => {}
        }
    }
    let point = |Point { event, subject, decision }: Point| {
        map([
            ("timestamp", get_or(event, "timestamp", Value::Null)),
            ("created", Value::Bool(succeeded(event))),
            ("detail", get_or(event, "output", Value::Null)),
            ("decision", decision.cloned().unwrap_or(Value::Null)),
            ("sequence", get_or(event, "restore_point_sequence", Value::Null)),
            ("subject", string(subject)),
            ("subject_label", get_or(event, "subject_label", Value::Null)),
            ("subjects", get_or(event, "subjects", Value::Null)),
            ("panel", Value::Bool(subject.starts_with('_'))),
        ])
    };
    Value::Seq(points.into_iter().map(point).collect())
}

// --- The report --------------------------------------------------------------------

/// `read_audit_entries`: every whole entry of the run's log; none without a log.
pub fn read_audit_entries(base_dir: &Path, run_id: &str) -> std::io::Result<Vec<Value>> {
    let log = match std::fs::read(audit_log_path(base_dir, run_id)) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        log => log?,
    };
    let whole = |entry: &Value| {
        ["module_id", "action_id", "timestamp", "exit_code", "dry_run"].iter().all(|key| entry.get(key).is_some())
    };
    // Line by line: one torn line must not take the others with it.
    let lines = log.split(|b| matches!(b, b'\n' | b'\r')).filter_map(|line| std::str::from_utf8(line).ok());
    Ok(lines.filter_map(|line| json::loads(pystr::strip(line)).ok()).filter(whole).collect())
}

/// Whether the action that an `action_started` entry announces has its own
/// entry after it. Python writes no such entry; the report shows only that of
/// an action that never ended.
fn has_ended(begun: &Value, later: &[Value]) -> bool {
    let text = |entry: &Value, key| entry.get(key).and_then(Value::as_str).unwrap_or_default().to_owned();
    let subject = text(begun, "subject");
    later.iter().any(|e| subject == format!("{}/{}", text(e, "module_id"), text(e, "action_id")))
}

/// One action of the report.
fn build_action(entry: &Value, modules: &[ModuleDef], language: &str) -> Value {
    let field = |key| get_or(entry, key, Value::Null);
    let list = |key| Value::Seq(items(entry, key).to_vec());
    let text = |key| entry.get(key).and_then(Value::as_str);
    let module = text("module_id").and_then(|id| modules.iter().find(|m| m.module_id == id));
    let action = text("module_id").zip(text("action_id")).and_then(|(m, a)| find_action(modules, m, a));
    // What the technician saw and confirmed, not what the catalog says now.
    let risk = text("risk").filter(|risk| !risk.is_empty());
    let duration = entry.get("duration_sec").filter(|v| !matches!(v, Value::Bool(_))).and_then(number);
    map([
        ("timestamp", field("timestamp")),
        ("module_id", field("module_id")),
        ("action_id", field("action_id")),
        ("label", action.map_or_else(|| field("action_id"), |a| string(a.label(language)))),
        ("risk", string(risk.unwrap_or_else(|| action.map_or("UNKNOWN", |a| a.risk.as_str())))),
        ("exit_code", field("exit_code")),
        ("dry_run", field("dry_run")),
        ("output", get_or(entry, "output", string(""))),
        ("command", string(text_or_empty(entry, "command"))),
        ("duration_sec", duration.filter(|s| *s >= 0.0).map_or(Value::Null, Value::Float)),
        ("category", string(module.map_or("UNKNOWN", |m| &m.category))),
        ("warned", field("warned")),
        ("warning_text", get_or(entry, "warning_text", string(""))),
        ("elevated", field("elevated")),
        ("already_applied", Value::Bool(text("decision") == Some("already_applied"))),
        ("items", list("items")),
        ("findings", list("findings")),
        ("metrics", list("metrics")),
        ("custom", Value::Bool(module.is_some_and(|m| m.custom))),
    ])
}

/// `_build_module_summary`: a row per module, in the order they first ran.
pub(super) fn module_summary(actions: &[Value]) -> Value {
    let mut rows: Vec<(&Value, Vec<&Value>)> = Vec::new();
    for action in actions {
        let Some(id) = action.get("module_id") else { continue };
        match rows.iter_mut().find(|(seen, _)| same(seen, id)) {
            Some((_, of_module)) => of_module.push(action),
            None => rows.push((id, vec![action])),
        }
    }
    let row = |(id, actions): (&Value, Vec<&Value>)| {
        let ok = actions.iter().filter(|a| succeeded(a)).count();
        map([
            ("module_id", id.clone()),
            ("category", get_or(actions[0], "category", string("UNKNOWN"))),
            ("total", count(actions.len())),
            ("ok", count(ok)),
            ("failed", count(actions.len() - ok)),
            ("dry_run", count(actions.iter().filter(|a| truthy(a, "dry_run").is_some()).count())),
        ])
    };
    Value::Seq(rows.into_iter().map(row).collect())
}

/// `_summarize_elevation`: null when not recorded or not the same throughout.
fn elevation(entries: &[Value]) -> Value {
    let mut values = entries.iter().filter_map(|e| e.get("elevated")).filter(|v| matches!(v, Value::Bool(_)));
    let first = values.next();
    first.filter(|first| values.all(|v| v == *first)).cloned().unwrap_or(Value::Null)
}

/// `_summarize_target_user`: whose settings were changed; the newest entry wins.
fn target_user(entries: &[Value]) -> Value {
    let status = |e: &Value| {
        e.get("target_user_status").and_then(Value::as_str).filter(|s| !matches!(*s, "" | "unknown")).map(str::to_owned)
    };
    entries.iter().rev().find_map(|e| Some((e, status(e)?))).map_or(Value::Map(Vec::new()), |(entry, status)| {
        map([
            ("status", string(status)),
            ("user", string(text_or_empty(entry, "target_user"))),
            ("sid", string(text_or_empty(entry, "target_user_sid"))),
        ])
    })
}

/// `_clean_job`: technician, client and note, only those that are set.
fn clean_job(job: &Value) -> Value {
    let field = |key: &'static str| Some((key, pystr::strip(job.get(key)?.as_str()?)));
    let set = ["technician", "client", "note"].into_iter().filter_map(field).filter(|(_, text)| !text.is_empty());
    Value::Map(set.map(|(key, text)| (string(key), string(text))).collect())
}

/// What [`build_report_data`] is told; the rest it reads from `base_dir`.
#[derive(Debug, Clone, Copy)]
pub struct ReportInput<'a> {
    pub base_dir: &'a Path,
    pub run_id: &'a str,
    pub modules: &'a [ModuleDef],
    pub language: &'a str,
    pub snapshot_before: &'a Value,
    pub snapshot_after: &'a Value,
    /// Technician, client, note; `Null` when there are none.
    pub job: &'a Value,
    pub storage_fallback: bool,
    /// Company, company id, contact, logo; `Null` when there are none.
    pub branding: &'a Value,
    pub app_version: &'a str,
    /// `audit::hostname()`.
    pub hostname: &'a str,
    /// `sysinfo::os_version_text()`.
    pub os: &'a str,
    /// The report's time, in microseconds from 1970.
    pub now: i64,
}

/// `build_report_data`. Fails only when the run's audit log is there and
/// cannot be read.
pub fn build_report_data(input: &ReportInput) -> std::io::Result<Value> {
    let ReportInput { modules, language, hostname, run_id, .. } = *input;
    let entries = read_audit_entries(input.base_dir, run_id)?;
    let mut actions = Vec::new();
    let mut events = Vec::new();
    for (i, entry) in entries.iter().enumerate() {
        let text = |key| entry.get(key).and_then(Value::as_str);
        if text("action_id") == Some("action_started") && has_ended(entry, &entries[i + 1..]) {
            continue;
        }
        if text("module_id") != Some(SYSTEM_MODULE) {
            actions.push(build_action(entry, modules, language));
        } else if !text("action_id").is_some_and(|kind| EVENT_KINDS.contains(&kind)) {
            events.push(build_event(entry, modules, language));
        }
    }
    let reports_dir = input.base_dir.join("Reports");
    let previous = previous_report(&reports_dir, hostname, run_id);
    // Only a real run that succeeded left a change that a restart applies.
    let mut requires_restart: Vec<Value> = Vec::new();
    for action in actions
        .iter()
        .filter(|a| succeeded(a) && truthy(a, "dry_run").is_none() && truthy(a, "already_applied").is_none())
    {
        let id = get_or(action, "action_id", Value::Null);
        if action.get("risk") == Some(&string("REQUIRES_REBOOT")) && !requires_restart.iter().any(|r| same(r, &id)) {
            requires_restart.push(id);
        }
    }
    let areas = area_verdicts(&latest_findings(&actions));
    let areas = Value::Map(areas.into_iter().map(|(area, state, _)| (string(area), string(state))).collect());
    let summary = client_summary(&actions, language, |id| action_label(modules, id, language));
    let compared = previous.as_ref().map(|p| comparison(p, actions.len(), input.snapshot_after));
    let trends = metric_trends(&reports_dir, hostname, latest_metrics(&actions), Some(run_id), 20);
    let modules_run = module_summary(&actions);
    let points = restore_points(&events);

    let (seconds, micros) = (input.now.div_euclid(1_000_000), input.now.rem_euclid(1_000_000) as u32);
    let mut data = vec![
        ("schema_version", Value::Int(SCHEMA_VERSION)),
        ("generator", string("PortableFix")),
        ("app_version", string(input.app_version)),
        ("run_id", string(run_id)),
        ("language", string(language)),
        ("hostname", string(hostname)),
        ("generated_at", string(iso_utc(seconds, micros))),
        ("os", string(input.os)),
        ("snapshot_before", input.snapshot_before.clone()),
        ("snapshot_after", input.snapshot_after.clone()),
        ("actions", Value::Seq(actions)),
        ("requires_restart", Value::Seq(requires_restart)),
        ("previous_comparison", compared.unwrap_or(Value::Null)),
        ("module_summary", modules_run),
        ("job", clean_job(input.job)),
        ("events", Value::Seq(events)),
        ("restore_points", points),
        ("elevated", elevation(&entries)),
        ("target_user", target_user(&entries)),
        ("storage_fallback", Value::Bool(input.storage_fallback)),
        ("client_summary", summary),
        ("health_areas", areas),
    ];
    // The rest only when there is something to show.
    let mut add = |key, value: Option<Value>| data.extend(value.map(|value| (key, value)));
    add("intake", intake_data(&entries, language));
    add("outtake", outtake_data(&entries, language));
    add("work_time", work_time(&entries, input.now));
    add("branding", Some(clean_branding(input.branding)).filter(Value::is_truthy));
    add("trends", (!trends.is_empty()).then_some(Value::Seq(trends)));
    if let Some(previous) = &previous {
        let after = previous.get("snapshot_after");
        // The masked names of a redacted report would all look new.
        let new = after.filter(|_| truthy(previous, "redacted").is_none());
        add(
            "new_autostart",
            new.and_then(|after| new_autostart_entries(after, input.snapshot_before)).map(|new| {
                map([("previous_run_id", get_or(previous, "run_id", Value::Null)), ("entries", strings(new))])
            }),
        );
        let drift = check_drift(after, input.snapshot_before).into_iter().map(|id| {
            let label = action_label(modules, &id, language).unwrap_or_else(|| id.clone());
            map([("action_id", string(id)), ("label", string(label))])
        });
        add("drift", Some(Value::Seq(drift.collect())).filter(Value::is_truthy));
    }
    Ok(Value::Map(data.into_iter().map(|(key, value)| (string(key), value)).collect()))
}

/// report.json as `generate_report` writes it.
pub fn json_text(data: &Value) -> String {
    text_file(pyjson::dumps_indented_unicode(data))
}

/// What Python's text mode writes: CRLF on Windows.
pub(super) fn text_file(text: String) -> String {
    if cfg!(windows) {
        text.replace('\n', "\r\n")
    } else {
        text
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_action_that_never_ended_is_shown_as_started() {
        let entry = |module: &str, action: &str, subject: &str| {
            map([("module_id", string(module)), ("action_id", string(action)), ("subject", string(subject))])
        };
        let begun = entry("_system", "action_started", "m01/a");
        assert!(has_ended(&begun, &[entry("m01", "b", ""), entry("m01", "a", "")]));
        assert!(!has_ended(&begun, &[entry("m02", "a", ""), entry("_system", "restore_point", "m01/a")]));
        assert!(!has_ended(&begun, &[]));
    }
}

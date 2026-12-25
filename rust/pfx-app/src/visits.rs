//! `portablefix/visits.py`: one row per past run of every PC, read from
//! `Reports/<host>_<run_id>.json`, written as CSV or HTML - the same bytes.

use crate::json;
use crate::preflight::translate;
use pfx_core::audit::iso_utc;
use pfx_core::value::Value;
use pfx_core::win::local_time;
use pfx_core::{pyjson, pystr, redaction};
use std::path::Path;

/// `history._MAX_REPORT_BYTES`, `history.CLIENT_SUFFIX`.
const MAX_REPORT_BYTES: u64 = 10 * 1024 * 1024;
pub(crate) const CLIENT_SUFFIX: &str = "_client";
const CLIENT_MASK: &str = "<client>";
const COLUMNS: [&str; 10] =
    ["date", "computer", "technician", "client", "actions", "failed", "dry_run", "work", "timer", "run_id"];

#[derive(Debug, Clone, PartialEq)]
pub struct Visit {
    pub run_id: String,
    /// Local time as `YYYY-MM-DDTHH:MM:SS+00:00` (the offset means nothing).
    started: Option<String>,
    pub hostname: String,
    pub technician: String,
    pub client: String,
    pub actions: usize,
    pub failed: usize,
    pub dry_run: bool,
    pub work_seconds: Option<i128>,
    pub timer_seconds: Option<i128>,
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

/// `datetime.astimezone()` on a time without a zone: the local wall clock to
/// Unix time, CPython's `local_to_seconds` for `fold=0`.
pub(crate) fn local_to_unix(wall: i64) -> Option<i64> {
    let offset = local_time(wall)? - wall;
    let first = wall - offset;
    if local_time(first)? == wall {
        // The clock may show this time twice: the earlier one, if a day before had another offset.
        let day_before = first - 86_400;
        let other = local_time(day_before)? - day_before;
        let second = wall - other;
        return Some(if other != offset && local_time(second)? == wall { second } else { first });
    }
    let second = wall - (local_time(first)? - first);
    // Neither: a time the clock skipped when summer time began.
    Some(if local_time(second)? == wall { second } else { first.max(second) })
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

/// `datetime.fromisoformat(text).astimezone()` as Unix time. shortcut: week
/// dates (2026-W51-4) are not read; no version ever wrote one.
fn parse_iso(text: &str) -> Option<i64> {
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
    let wall = seconds_of(fields)?;
    match zone {
        Some(offset) => Some((wall * 1_000_000 + micros - offset).div_euclid(1_000_000)),
        None => local_to_unix(wall),
    }
}

/// `str(value)` of a JSON value.
fn str_of(value: &Value) -> String {
    value.as_str().map_or_else(|| pyjson::repr(value), str::to_owned)
}

/// Unix time as the local `YYYY-MM-DDTHH:MM:SS+00:00`.
pub(crate) fn local_iso(unix: i64) -> Option<String> {
    Some(iso_utc(local_time(unix)?, 0))
}

/// `"%Y-%m-%d %H:%M"` of a [`local_iso`] text.
pub(crate) fn minute_text(iso: &str) -> String {
    iso[..16].replace('T', " ")
}

/// `datetime.strptime(text, "%Y-%m-%d")` as `YYYY-MM-DD`, with Python's error texts.
pub fn parse_since(text: &str) -> Result<String, String> {
    // One of the pattern's alternatives: two digits where they make a number in range, else one.
    fn field(rest: &str, max: i64) -> Option<(i64, &str)> {
        let take = |count: usize| {
            let digits = rest.get(..count).filter(|d| d.bytes().all(|b| b.is_ascii_digit()))?;
            let value = digits.parse().ok().filter(|v| (1..=max).contains(v))?;
            Some((value, &rest[count..]))
        };
        take(2).or_else(|| take(1))
    }
    let parts = || {
        let year = text.get(..4).filter(|y| y.bytes().all(|b| b.is_ascii_digit()))?;
        let (month, rest) = field(text[4..].strip_prefix('-')?, 12)?;
        let rest = rest.strip_prefix('-')?;
        // Only a one-digit day may have a space before it.
        let spaced = || field(rest.strip_prefix(' ')?.get(..1)?, 9).map(|(day, _)| (day, &rest[2..]));
        let (day, rest) = field(rest, 31).or_else(spaced)?;
        Some((year.parse::<i64>().ok()?, month, day, rest))
    };
    let Some((year, month, day, rest)) = parts() else {
        return Err(format!("time data {} does not match format '%Y-%m-%d'", pyjson::repr(&Value::Str(text.into()))));
    };
    if !rest.is_empty() {
        return Err(format!("unconverted data remains: {rest}"));
    }
    if year == 0 {
        return Err("year 0 is out of range".into());
    }
    seconds_of([year, month, day, 0, 0, 0]).ok_or("day is out of range for month")?;
    Ok(format!("{year:04}-{month:02}-{day:02}"))
}

// --- Reading ------------------------------------------------------------------

/// `Path.stem` and `Path.suffix` of a file name.
pub(crate) fn split_name(name: &str) -> (&str, &str) {
    match name.rfind('.') {
        Some(dot) if dot > 0 && dot + 1 < name.len() => name.split_at(dot),
        _ => (name, ""),
    }
}

fn seconds(value: Option<&Value>) -> Option<i128> {
    match value? {
        Value::Int(i) if *i >= 0 => Some(*i),
        Value::Float(f) if f.is_finite() && *f >= 0.0 => Some(*f as i128),
        _ => None,
    }
}

/// `_read_visit`.
pub(crate) fn read_visit(path: &Path) -> Option<Visit> {
    if std::fs::metadata(path).ok()?.len() > MAX_REPORT_BYTES {
        return None;
    }
    let data = json::loads(&std::fs::read_to_string(path).ok()?).ok()?;
    let Some(Value::Seq(actions)) = data.get("actions") else { return None };
    let actions: Vec<&Value> = actions.iter().filter(|a| matches!(a, Value::Map(_))).collect();
    let name = path.file_name()?.to_string_lossy();
    let (stem, _) = split_name(&name);
    let truthy = |value: Option<&Value>| value.filter(|v| v.is_truthy()).map(str_of);
    // Only the last part of the name is the id: the part before it is the computer name, which must be masked.
    let run_id =
        truthy(data.get("run_id")).unwrap_or_else(|| stem.rsplit_once('_').map_or(stem, |(_, id)| id).to_owned());
    let hostname = match data.get("hostname").and_then(Value::as_str) {
        Some(host) if !pystr::strip(host).is_empty() => host,
        // An old report: the name before "_<run_id>" in the file name.
        _ => stem.strip_suffix(&run_id).and_then(|s| s.strip_suffix('_')).unwrap_or(""),
    };
    let block = |key: &str, field: &str| data.get(key).and_then(|b| b.get(field));
    let work_seconds = seconds(block("work_time", "batch_seconds")).or_else(|| {
        // No work_time block: what the actions themselves timed.
        let timed: Vec<i128> =
            actions.iter().filter_map(|a| seconds(a.get("duration_sec"))).filter(|s| *s != 0).collect();
        (!timed.is_empty()).then(|| timed.iter().fold(0, |sum: i128, s| sum.saturating_add(*s)))
    });
    // Python's `!= 0`: 0.0 and False are 0 as well.
    let succeeded = |a: &Value| match a.get("exit_code") {
        Some(Value::Int(0) | Value::Bool(false)) => true,
        Some(Value::Float(f)) => *f == 0.0,
        _ => false,
    };
    Some(Visit {
        started: data.get("generated_at").and_then(|v| local_iso(parse_iso(&str_of(v))?)),
        hostname: pystr::strip(hostname).to_owned(),
        technician: truthy(block("job", "technician")).unwrap_or_default(),
        client: truthy(block("job", "client")).unwrap_or_default(),
        actions: actions.len(),
        failed: actions.iter().filter(|a| !succeeded(a)).count(),
        dry_run: actions.iter().all(|a| a.get("dry_run") == Some(&Value::Bool(true))),
        work_seconds,
        timer_seconds: seconds(block("work_time", "timer_seconds")),
        run_id,
    })
}

/// `collect_visits`: newest first. `since`: [`parse_since`]'s text, only runs
/// from that local date on; `redact`: computer and customer names masked.
pub fn collect_visits(reports_dir: &Path, since: Option<&str>, redact: bool) -> Vec<Visit> {
    let Ok(entries) = std::fs::read_dir(reports_dir) else { return Vec::new() };
    let mut rows: Vec<Visit> = entries
        .flatten()
        .filter(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            name.to_ascii_lowercase().ends_with(".json") && !split_name(&name).0.ends_with(CLIENT_SUFFIX)
        })
        .filter_map(|entry| read_visit(&entry.path()))
        .filter(|v| since.is_none_or(|since| v.started.as_ref().is_some_and(|started| &started[..10] >= since)))
        .collect();
    if redact {
        for v in &mut rows {
            for (field, mask) in [(&mut v.hostname, redaction::PC), (&mut v.client, CLIENT_MASK)] {
                if !field.is_empty() {
                    *field = mask.to_owned();
                }
            }
        }
    }
    rows.sort_by(|a, b| b.run_id.cmp(&a.run_id));
    rows
}

// --- Writing ------------------------------------------------------------------

/// `intake.format_clock`.
fn clock(seconds: Option<i128>) -> String {
    seconds.map_or_else(String::new, |s| format!("{}:{:02}:{:02}", s / 3600, s % 3600 / 60, s % 60))
}

fn cells(visit: &Visit, language: &str) -> [String; 10] {
    [
        visit.started.as_deref().map_or_else(String::new, minute_text),
        visit.hostname.clone(),
        visit.technician.clone(),
        visit.client.clone(),
        visit.actions.to_string(),
        visit.failed.to_string(),
        translate(if visit.dry_run { "visits_yes" } else { "visits_no" }, language).to_owned(),
        clock(visit.work_seconds),
        clock(visit.timer_seconds),
        visit.run_id.clone(),
    ]
}

fn header(language: &str) -> [String; 10] {
    COLUMNS.map(|name| translate(&format!("visits_col_{name}"), language).to_owned())
}

/// `write_csv`'s bytes: UTF-8 with a BOM, ';' separated, CRLF lines.
pub fn csv_text(visits: &[Visit], language: &str) -> String {
    let line = |cells: [String; 10]| {
        let quoted = cells.map(|cell| match cell.contains([';', '"', '\r', '\n']) {
            true => format!("\"{}\"", cell.replace('"', "\"\"")),
            false => cell,
        });
        quoted.join(";") + "\r\n"
    };
    // A customer name starting with = + - @ would run as a formula in Excel.
    let safe =
        |cell: String| if cell.starts_with(['=', '+', '-', '@', '\t', '\r']) { format!("'{cell}") } else { cell };
    let rows = visits.iter().map(|visit| line(cells(visit, language).map(safe)));
    format!("\u{feff}{}{}", line(header(language)), rows.collect::<String>())
}

const CSS: &str = "body{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#222}\
    table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:4px 10px;text-align:left}\
    th{background:#f0f0f0}td.n{text-align:right}";

/// `html.escape`.
fn escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;").replace('\'', "&#x27;")
}

/// `write_html`'s bytes, with the CRLF of Python's text mode.
pub fn html_text(visits: &[Visit], language: &str) -> String {
    let title = escape(translate("visits_title", language));
    let head: String = header(language).iter().map(|name| format!("<th>{}</th>", escape(name))).collect();
    let cell = |(i, cell): (usize, &String)| {
        format!("<td{}>{}</td>", if matches!(i, 4 | 5) { " class=\"n\"" } else { "" }, escape(cell))
    };
    let body: String = visits
        .iter()
        .map(|v| format!("<tr>{}</tr>", cells(v, language).iter().enumerate().map(cell).collect::<String>()))
        .collect();
    format!(
        "<!doctype html><html lang=\"{language}\"><head><meta charset=\"utf-8\"><title>{title}</title>\
         <style>{CSS}</style></head><body><h1>{title}</h1>\
         <table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></body></html>"
    )
    .replace('\n', "\r\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_dates_with_a_zone_are_read_like_fromisoformat() {
        let day = 1_790_208_000; // 2026-09-24
        for (text, seconds) in [
            ("2026-09-24T10:00:00+00:00", Some(36_000)),
            ("20260924 100000Z", Some(36_000)),
            ("2026-09-24T10:00:00.999999+02:00", Some(28_800)),
            ("2026-09-24T10-01", Some(39_600)),
            ("2026-09-24T10:00:00+24:00", None),
            ("2026-09-24T24:00Z", None),
            ("2026-02-29T10:00Z", None),
            ("202609244", None),
            ("2026-9-24T10:00Z", None),
            ("None", None),
        ] {
            assert_eq!(parse_iso(text), seconds.map(|s: i64| day + s), "{text}");
        }
    }

    #[test]
    fn since_is_read_like_strptime() {
        assert_eq!(parse_since("2026-9-4").as_deref(), Ok("2026-09-04"));
        assert_eq!(parse_since("2026-09- 4").as_deref(), Ok("2026-09-04"));
        for (text, error) in [
            ("2026-13-01", "time data '2026-13-01' does not match format '%Y-%m-%d'"),
            ("2026-01-32", "unconverted data remains: 2"),
            ("2026-02-30", "day is out of range for month"),
            ("0000-01-01", "year 0 is out of range"),
        ] {
            assert_eq!(parse_since(text).unwrap_err(), error);
        }
    }
}

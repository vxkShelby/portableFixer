//! Reading what a command printed, exactly as `portablefix/executor.py`
//! and `pfjson.py` do: the UTF-8 / UTF-16LE switch per pipe chunk, lines
//! split on `\r` and `\n` (a bare `\r` is a progress redraw), `PFJSON:`
//! records, the state-check answer and the disk verdict lines. Pure: the
//! process side is [`crate::exec`].

use crate::pyjson;
use crate::pystr::{collapse_whitespace, py_len, strip};
use crate::value::Value;

/// `executor.READ_CHUNK_SIZE`: the detection below runs per chunk.
pub const READ_CHUNK_SIZE: usize = 4096;

/// `executor._looks_utf16`: sfc.exe writes UTF-16LE into the pipe; every
/// ASCII character then carries a NUL byte. Once in UTF-16, any NUL keeps it.
pub fn looks_utf16(chunk: &[u8], utf16: bool) -> bool {
    if utf16 {
        return chunk.contains(&0) || chunk.len() < 2;
    }
    let nuls = chunk.iter().filter(|b| **b == 0).count();
    chunk.len() >= 2 && (nuls * 10 >= chunk.len() || chunk.windows(2).any(|w| w == b" \x00" || w == b"\n\x00"))
}

/// Python's incremental `utf-8` / `utf-16-le` decoders with `errors="replace"`.
#[derive(Default)]
struct Decoder {
    utf16: bool,
    pending: Vec<u8>,
    /// UTF-16: a high surrogate waiting for its pair.
    high: Option<u16>,
}

impl Decoder {
    fn decode(&mut self, chunk: &[u8], out: &mut String) {
        self.pending.extend_from_slice(chunk);
        if self.utf16 {
            let whole = self.pending.len() / 2 * 2;
            let units: Vec<u16> =
                self.pending[..whole].as_chunks::<2>().0.iter().map(|p| u16::from_le_bytes(*p)).collect();
            self.pending.drain(..whole);
            for unit in units {
                self.unit(unit, out);
            }
            return;
        }
        let mut start = 0;
        loop {
            match std::str::from_utf8(&self.pending[start..]) {
                Ok(s) => {
                    out.push_str(s);
                    start = self.pending.len();
                    break;
                }
                Err(e) => {
                    let valid = start + e.valid_up_to();
                    out.push_str(std::str::from_utf8(&self.pending[start..valid]).expect("validated prefix"));
                    match e.error_len() {
                        Some(bad) => {
                            out.push('\u{fffd}');
                            start = valid + bad;
                        }
                        None => {
                            // An incomplete sequence at the end: wait for the next chunk.
                            start = valid;
                            break;
                        }
                    }
                }
            }
        }
        self.pending.drain(..start);
    }

    fn unit(&mut self, unit: u16, out: &mut String) {
        if let Some(high) = self.high.take() {
            if (0xDC00..0xE000).contains(&unit) {
                let c = 0x10000 + ((u32::from(high) - 0xD800) << 10) + (u32::from(unit) - 0xDC00);
                out.push(char::from_u32(c).expect("valid surrogate pair"));
                return;
            }
            out.push('\u{fffd}');
        }
        match unit {
            0xD800..=0xDBFF => self.high = Some(unit),
            0xDC00..=0xDFFF => out.push('\u{fffd}'),
            _ => out.push(char::from_u32(u32::from(unit)).expect("BMP code point")),
        }
    }

    /// `decode(b"", final=True)`: whatever is left is replaced.
    fn finish(&mut self, out: &mut String) {
        if self.high.take().is_some() || !self.pending.is_empty() {
            out.push('\u{fffd}');
        }
        self.pending.clear();
    }
}

/// `executor._PROGRESS_BAR`: DISM's bar, e.g. `[===  62.2%==  ]`.
pub fn is_progress_bar(line: &str) -> bool {
    let pad = |c: char| c == '=' || c == ' ';
    let digits = |s: &str| !s.is_empty() && s.chars().all(|c| c.is_ascii_digit());
    let inner = strip(line).strip_prefix('[').and_then(|s| s.strip_suffix(']'));
    let Some((before, after)) = inner.and_then(|s| s.split_once('%')) else { return false };
    let Some((whole, tenth)) = before.trim_start_matches(pad).split_once(['.', ',']) else { return false };
    whole.len() <= 3 && digits(whole) && tenth.len() == 1 && digits(tenth) && after.chars().all(pad)
}

/// `executor._iter_output_segments`, fed chunk by chunk: yields
/// (text, is_real_line); a segment ended by a bare `\r` is a progress redraw.
#[derive(Default)]
pub struct Segmenter {
    decoder: Decoder,
    buf: String,
    /// `buf[..scanned]` holds no line end: each byte is searched once
    /// (review M4: a long line cost quadratic time).
    scanned: usize,
}

/// A line longer than this is cut and passed on as a line of its own
/// (review M4: memory; Python keeps buffering). Real output stays far below.
pub const MAX_LINE_BYTES: usize = 1 << 20;

impl Segmenter {
    pub fn feed(&mut self, chunk: &[u8]) -> Vec<(String, bool)> {
        if looks_utf16(chunk, self.decoder.utf16) != self.decoder.utf16 {
            self.decoder.finish(&mut self.buf);
            self.decoder = Decoder { utf16: !self.decoder.utf16, ..Default::default() };
        }
        self.decoder.decode(chunk, &mut self.buf);
        let mut out = Vec::new();
        // `\r*\n|\r+`, as the Python loop, but searched only past `scanned`.
        while let Some(found) = self.buf[self.scanned..].find(['\r', '\n']) {
            let start = self.scanned + found;
            let rest = &self.buf[start..];
            let crs = rest.len() - rest.trim_start_matches('\r').len();
            let real = rest[crs..].starts_with('\n');
            let end = start + crs + usize::from(real);
            if !real && end == self.buf.len() {
                // A trailing \r may be the first half of a \r\n split across reads.
                self.scanned = start;
                break;
            }
            let text = self.buf[..start].to_owned();
            let real = real && !is_progress_bar(&text);
            out.push((text, real));
            self.buf.drain(..end);
            self.scanned = 0;
        }
        if self.buf.len() >= MAX_LINE_BYTES {
            out.push((std::mem::take(&mut self.buf), true));
            self.scanned = 0;
        } else if !self.buf[self.scanned..].contains('\r') {
            self.scanned = self.buf.len();
        }
        out
    }

    pub fn finish(mut self) -> Option<String> {
        self.decoder.finish(&mut self.buf);
        let rest = self.buf.trim_end_matches('\r');
        (!rest.is_empty()).then(|| rest.to_owned())
    }
}

/// Every segment of `data` read in [`READ_CHUNK_SIZE`] pieces (tests, the differential).
pub fn segments_of(data: &[u8]) -> Vec<(String, bool)> {
    let mut seg = Segmenter::default();
    let mut out: Vec<(String, bool)> = data.chunks(READ_CHUNK_SIZE).flat_map(|c| seg.feed(c)).collect();
    out.extend(seg.finish().map(|s| (s, true)));
    out
}

/// `executor._clean_line`.
pub fn clean_line(raw: &str) -> String {
    raw.replace('\0', "").trim_end_matches('\n').to_owned()
}

pub const CHECK_STATES: [&str; 3] = ["APPLIED", "NOT_APPLIED", "UNKNOWN"];

/// `executor.parse_check_state`: the last non-empty line when it is one of
/// [`CHECK_STATES`], otherwise UNKNOWN.
pub fn parse_check_state(lines: &[String]) -> &'static str {
    for line in lines.iter().rev() {
        let text = strip(line).to_uppercase();
        if !text.is_empty() {
            return CHECK_STATES.into_iter().find(|s| *s == text).unwrap_or("UNKNOWN");
        }
    }
    "UNKNOWN"
}

/// One `VERDICT:` line of the disk-health action (`disk_health.DiskVerdict`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiskVerdict {
    pub disk: String,
    pub status: String,
    pub reasons: Vec<String>,
    pub name: String,
    pub system: bool,
}

fn non_space_token(s: &str) -> Option<(&str, &str)> {
    let end = s.find(char::is_whitespace).unwrap_or(s.len());
    (end > 0).then(|| s.split_at(end))
}

/// `disk_health._VERDICT_RE`:
/// `^VERDICT: disk=\S+ system=(yes|no) status=(OK|WARNING|FAILING|UNKNOWN) reasons=\S+ name=.*$`
fn verdict(line: &str) -> Option<DiskVerdict> {
    let rest = line.strip_prefix("VERDICT: disk=")?;
    let (disk, rest) = non_space_token(rest)?;
    let rest = rest.strip_prefix(" system=")?;
    let (system, rest) =
        if let Some(r) = rest.strip_prefix("yes") { (true, r) } else { (false, rest.strip_prefix("no")?) };
    let rest = rest.strip_prefix(" status=")?;
    let status = ["OK", "WARNING", "FAILING", "UNKNOWN"].into_iter().find(|s| rest.starts_with(s))?;
    let rest = rest[status.len()..].strip_prefix(" reasons=")?;
    let (reasons, rest) = non_space_token(rest)?;
    let name = rest.strip_prefix(" name=")?;
    if name.contains('\n') {
        return None;
    }
    Some(DiskVerdict {
        disk: disk.into(),
        status: status.into(),
        reasons: if reasons == "-" { vec![] } else { reasons.split(',').map(String::from).collect() },
        name: if name == "-" { String::new() } else { strip(name).into() },
        system,
    })
}

/// `disk_health.parse_verdicts`.
pub fn parse_verdicts(output: &str) -> Vec<DiskVerdict> {
    crate::pystr::splitlines(output).into_iter().filter_map(|l| verdict(strip(l))).collect()
}

// --- PFJSON (portablefix/pfjson.py) -----------------------------------------

pub const PFJSON_PREFIX: &str = "PFJSON:";
const MAX_PAYLOAD_CHARS: usize = 64_000;

pub fn is_pfjson(line: &str) -> bool {
    line.starts_with(PFJSON_PREFIX)
}

/// `pfjson.parse_line`: the object on a `PFJSON:` line, never an error.
pub fn parse_pfjson(line: &str) -> Option<Value> {
    let text = strip(line.strip_prefix(PFJSON_PREFIX)?);
    if text.is_empty() || py_len(text) > MAX_PAYLOAD_CHARS {
        return None;
    }
    pyjson::loads(text).ok().filter(|v| matches!(v, Value::Map(_)))
}

/// `pfjson.records`: every entry under `key`, lists flattened (and the
/// 5.1 `{"value": [...], "Count": n}` shape of an Add-Member array).
pub fn records<'a>(payloads: &'a [Value], key: &str) -> Vec<&'a Value> {
    let mut found = Vec::new();
    for payload in payloads {
        let Some(value) = payload.get(key) else { continue };
        match value {
            Value::Seq(items) => found.extend(items),
            Value::Map(entries)
                if entries.len() == 2
                    && value.get("Count").is_some()
                    && matches!(value.get("value"), Some(Value::Seq(_))) =>
            {
                if let Some(Value::Seq(items)) = value.get("value") {
                    found.extend(items);
                }
            }
            other => found.push(other),
        }
    }
    found
}

pub const AREAS: [&str; 7] = ["disk", "crashes", "security", "updates", "battery", "boot", "hardware"];
pub const SEVERITIES: [&str; 3] = ["ok", "attention", "critical"];
const MAX_FINDINGS: usize = 50;
const MAX_METRICS: usize = 20;
const MAX_MESSAGE_CHARS: usize = 500;

fn one_line(text: &str) -> String {
    collapse_whitespace(text).chars().take(MAX_MESSAGE_CHARS).collect()
}

/// `^[a-z0-9][a-z0-9_.\-]{0,63}$`
fn is_finding_id(s: &str) -> bool {
    let ok = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit();
    let n = s.chars().count();
    (1..=64).contains(&n) && s.chars().next().is_some_and(ok) && s.chars().all(|c| ok(c) || "_.-".contains(c))
}

/// `^[A-Za-z0-9_.\-]{1,80}$`
fn is_action_id(s: &str) -> bool {
    (1..=80).contains(&s.len()) && s.chars().all(|c| c.is_ascii_alphanumeric() || "_.-".contains(c))
}

fn text_of<'a>(raw: &'a Value, key: &str) -> Option<&'a str> {
    raw.get(key).and_then(Value::as_str)
}

fn map(entries: Vec<(&str, Value)>) -> Value {
    Value::Map(entries.into_iter().map(|(k, v)| (Value::Str(k.into()), v)).collect())
}

/// `pfjson.clean_finding`.
pub fn clean_finding(raw: &Value) -> Option<Value> {
    let fid = text_of(raw, "id").filter(|s| is_finding_id(s))?;
    let severity = text_of(raw, "severity").filter(|s| SEVERITIES.contains(s))?;
    let area = text_of(raw, "area").filter(|s| AREAS.contains(s))?;
    let msg_en = text_of(raw, "msg_en").filter(|s| !strip(s).is_empty())?;
    let msg_sk = text_of(raw, "msg_sk").filter(|s| !strip(s).is_empty()).unwrap_or(msg_en);
    let fix: Vec<Value> = match raw.get("fix") {
        Some(Value::Str(s)) => vec![Value::Str(s.clone())],
        Some(Value::Seq(items)) => items.clone(),
        _ => vec![],
    };
    let fix: Vec<Value> = fix.into_iter().filter(|f| f.as_str().is_some_and(is_action_id)).take(10).collect();
    Some(map(vec![
        ("id", Value::Str(fid.into())),
        ("severity", Value::Str(severity.into())),
        ("area", Value::Str(area.into())),
        ("msg_sk", Value::Str(one_line(msg_sk))),
        ("msg_en", Value::Str(one_line(msg_en))),
        ("fix", Value::Seq(fix)),
    ]))
}

/// `pfjson.findings`: first occurrence of an id wins, at most 50.
pub fn findings(payloads: &[Value]) -> Vec<Value> {
    let mut result: Vec<Value> = Vec::new();
    for finding in records(payloads, "findings").into_iter().filter_map(clean_finding) {
        if result.iter().any(|f| f.get("id") == finding.get("id")) {
            continue;
        }
        result.push(finding);
        if result.len() >= MAX_FINDINGS {
            break;
        }
    }
    result
}

fn metric_fields(kind: &str) -> Option<[&'static str; 4]> {
    match kind {
        "disk" => Some(["wear_pct", "power_on_hours", "read_errors_uncorrected", "temperature_c"]),
        "battery" => Some(["wear_pct", "full_charge_mwh", "design_mwh", "cycle_count"]),
        _ => None,
    }
}

/// `pfjson.clean_metric`.
pub fn clean_metric(raw: &Value) -> Option<Value> {
    let kind = text_of(raw, "kind")?;
    let fields = metric_fields(kind)?;
    let device = text_of(raw, "device")
        .filter(|d| d.len() == 16 && d.chars().all(|c| c.is_ascii_digit() || ('a'..='f').contains(&c)))?;
    let values: Vec<(&str, Value)> = fields
        .into_iter()
        .filter_map(|name| match raw.get(name) {
            Some(Value::Int(i)) if i.unsigned_abs() < 1_000_000_000_000 => Some((name, Value::Int(*i))),
            Some(Value::Float(f)) if f.abs() < 1e12 => Some((name, Value::Float(*f))),
            _ => None,
        })
        .collect();
    if values.is_empty() {
        return None;
    }
    let name = text_of(raw, "name").map(|n| one_line(n).chars().take(100).collect()).unwrap_or_default();
    let mut entries =
        vec![("kind", Value::Str(kind.into())), ("device", Value::Str(device.into())), ("name", Value::Str(name))];
    entries.extend(values);
    Some(map(entries))
}

/// `pfjson.metrics`: first (kind, device) wins, at most 20.
pub fn metrics(payloads: &[Value]) -> Vec<Value> {
    let mut result: Vec<Value> = Vec::new();
    for metric in records(payloads, "metrics").into_iter().filter_map(clean_metric) {
        let key = |m: &Value| (m.get("kind").cloned(), m.get("device").cloned());
        if result.iter().any(|m| key(m) == key(&metric)) {
            continue;
        }
        result.push(metric);
        if result.len() >= MAX_METRICS {
            break;
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn utf16(s: &str) -> Vec<u8> {
        s.encode_utf16().flat_map(u16::to_le_bytes).collect()
    }

    #[test]
    fn a_line_without_end_is_cut_and_scanned_once() {
        // 5 MiB with no line end, then a normal line: bounded memory, linear time.
        let mut data = vec![b'x'; 5 * MAX_LINE_BYTES];
        data.extend_from_slice(b"\r\ntail\r\n");
        let started = std::time::Instant::now();
        let segs = segments_of(&data);
        assert!(started.elapsed() < std::time::Duration::from_secs(5), "{:?}", started.elapsed());
        assert!(segs.iter().all(|(s, real)| *real && s.len() < MAX_LINE_BYTES + 2 * READ_CHUNK_SIZE));
        assert_eq!(segs.last(), Some(&("tail".to_owned(), true)));
        let joined: usize = segs.iter().map(|(s, _)| s.len()).sum();
        assert_eq!(joined, 5 * MAX_LINE_BYTES + 4, "nothing lost");
        // A \r at a chunk's end is still the first half of \r\n.
        let mut seg = Segmenter::default();
        assert!(seg.feed(b"abc\r").is_empty());
        assert_eq!(seg.feed(b"\ndef\n"), [("abc".to_owned(), true), ("def".to_owned(), true)]);
    }

    #[test]
    fn progress_redraws_and_real_lines() {
        let segs = segments_of(b"a\r\nb\rc\r\r\nd\re");
        assert_eq!(
            segs,
            [("a".into(), true), ("b".into(), false), ("c".into(), true), ("d".into(), false), ("e".into(), true)]
        );
    }

    #[test]
    fn a_crlf_split_across_reads_is_one_line_end() {
        let mut seg = Segmenter::default();
        assert!(seg.feed(b"abc\r").is_empty());
        assert_eq!(seg.feed(b"\ndef"), [("abc".to_owned(), true)]);
        assert_eq!(seg.finish().as_deref(), Some("def"));
    }

    #[test]
    fn utf16_output_is_detected_and_decoded() {
        let segs = segments_of(&utf16("Overenie 100 % dokončené.\r\nПроверка\r\n"));
        assert_eq!(segs, [("Overenie 100 % dokončené.".into(), true), ("Проверка".into(), true)]);
        assert!(looks_utf16(&utf16("Проверка завершена"), false));
        assert!(!looks_utf16(b"plain text", false));
        assert!(looks_utf16(b"\x00", true));
    }

    #[test]
    fn invalid_utf8_is_replaced_like_python() {
        assert_eq!(segments_of(b"a\xffb\xe2\x82\n"), [("a\u{fffd}b\u{fffd}".into(), true)]);
        // A sequence split across two chunks is kept whole.
        let mut seg = Segmenter::default();
        assert!(seg.feed(b"\xc5").is_empty());
        assert_eq!(seg.feed(b"\xbe\n"), [("ž".to_owned(), true)]);
    }

    #[test]
    fn lone_surrogates_are_replaced() {
        let data: Vec<u8> = [0x41u16, 0xD800, 0x42, 0xDC00, 0x0A, 0xD83D, 0xDE00, 0x0A]
            .into_iter()
            .flat_map(u16::to_le_bytes)
            .collect();
        assert_eq!(segments_of(&data), [("A\u{fffd}B\u{fffd}".into(), true), ("😀".into(), true)]);
    }

    #[test]
    fn check_state_is_the_last_non_empty_line() {
        let lines = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(parse_check_state(&lines(&["x", " applied ", ""])), "APPLIED");
        assert_eq!(parse_check_state(&lines(&["NOT_APPLIED", "maybe"])), "UNKNOWN");
        assert_eq!(parse_check_state(&[]), "UNKNOWN");
    }

    #[test]
    fn verdict_lines() {
        let out = "x\nVERDICT: disk=0 system=yes status=WARNING reasons=smart.wear,temp name=Samsung SSD \n\
                   VERDICT: disk=? system=no status=OK reasons=- name=-\nVERDICT: disk=1 system=maybe status=OK reasons=- name=-";
        let v = parse_verdicts(out);
        assert_eq!(v.len(), 2);
        assert_eq!(v[0].reasons, ["smart.wear", "temp"]);
        assert_eq!(v[0].name, "Samsung SSD");
        assert!(v[0].system && !v[1].system && v[1].name.is_empty() && v[1].reasons.is_empty());
    }

    #[test]
    fn pfjson_lines_and_findings() {
        assert!(parse_pfjson("PFJSON:[1]").is_none());
        assert!(parse_pfjson("PFJSON: not json").is_none());
        let p = parse_pfjson(
            r#"PFJSON: {"findings": {"id": "disk.smart", "severity": "critical", "area": "disk", "msg_en": " a \n b ", "fix": "chkdsk_scan"}}"#,
        )
        .unwrap();
        let f = findings(&[p]);
        assert_eq!(
            pyjson::dumps(&f[0], true),
            r#"{"id": "disk.smart", "severity": "critical", "area": "disk", "msg_sk": "a b", "msg_en": "a b", "fix": ["chkdsk_scan"]}"#
        );
        let m = parse_pfjson(r#"PFJSON:{"metrics": {"value": [{"kind": "disk", "device": "0123456789abcdef", "wear_pct": 3, "temperature_c": 41.5, "x": 1}], "Count": 1}}"#).unwrap();
        assert_eq!(
            pyjson::dumps(&metrics(&[m])[0], true),
            r#"{"kind": "disk", "device": "0123456789abcdef", "name": "", "wear_pct": 3, "temperature_c": 41.5}"#
        );
    }
}

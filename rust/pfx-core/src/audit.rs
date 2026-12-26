//! The audit log (`portablefix/audit_log.py`): one JSON object per line in
//! `<state>/Logs/<run_id>.jsonl`, written exactly as Python's
//! `json.dumps(asdict(entry))` writes it - same keys, same order, ASCII
//! escapes, Python float repr - so either engine can append to and read the
//! other's log. Reading keeps unknown keys out and fills missing ones with
//! the dataclass defaults, like the Python readers.

use crate::pyjson;
use crate::value::Value;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, PartialEq, Default)]
pub struct AuditEntry {
    pub timestamp: String,
    pub module_id: String,
    pub action_id: String,
    pub command: String,
    pub exit_code: Option<i64>,
    pub output: String,
    pub dry_run: bool,
    pub hostname: String,
    pub run_id: String,
    pub risk: String,
    pub warned: bool,
    pub elevated: bool,
    pub warning_text: String,
    pub subject: String,
    pub decision: String,
    pub restore_point_sequence: Option<i64>,
    pub restore_point_created: String,
    pub subjects: Vec<String>,
    pub target_user: String,
    pub target_user_sid: String,
    pub target_user_status: String,
    pub items: Vec<String>,
    pub findings: Vec<Value>,
    pub metrics: Vec<Value>,
    pub duration_sec: Option<f64>,
    /// Which engine: pfx's run id for the action, in its own log that of the run itself;
    /// no key when "", the line of a Python run.
    pub engine_run: String,
}

/// `datetime.now(timezone.utc).isoformat()`: microseconds left out when 0.
pub fn utc_now_iso() -> String {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    iso_utc(now.as_secs() as i64, now.subsec_micros())
}

pub fn iso_utc(secs: i64, micros: u32) -> String {
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    // Howard Hinnant's civil_from_days.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    let time = format!("{:02}:{:02}:{:02}", rem / 3600, rem % 3600 / 60, rem % 60);
    let frac = if micros == 0 { String::new() } else { format!(".{micros:06}") };
    format!("{year:04}-{month:02}-{day:02}T{time}{frac}+00:00")
}

/// `socket.gethostname()`.
pub fn hostname() -> String {
    #[cfg(windows)]
    let name = crate::win::computer_name();
    #[cfg(not(windows))]
    let name = std::fs::read_to_string("/proc/sys/kernel/hostname").ok().map(|s| s.trim().to_owned());
    name.unwrap_or_default()
}

fn s(v: &str) -> Value {
    Value::Str(v.to_owned())
}

fn strs(v: &[String]) -> Value {
    Value::Seq(v.iter().map(|x| s(x)).collect())
}

impl AuditEntry {
    /// `audit_log.make_entry`: timestamp and host name of now and here.
    pub fn new(module_id: &str, action_id: &str, command: &str, exit_code: Option<i64>, output: &str) -> AuditEntry {
        AuditEntry {
            timestamp: utc_now_iso(),
            module_id: module_id.into(),
            action_id: action_id.into(),
            command: command.into(),
            exit_code,
            output: output.into(),
            hostname: hostname(),
            ..Default::default()
        }
    }

    /// What `audit_log.entry_line` writes, field order kept.
    pub fn to_value(&self) -> Value {
        let opt_int = |v: Option<i64>| v.map_or(Value::Null, |i| Value::Int(i.into()));
        let mut fields = vec![
            ("timestamp", s(&self.timestamp)),
            ("module_id", s(&self.module_id)),
            ("action_id", s(&self.action_id)),
            ("command", s(&self.command)),
            ("exit_code", opt_int(self.exit_code)),
            ("output", s(&self.output)),
            ("dry_run", Value::Bool(self.dry_run)),
            ("hostname", s(&self.hostname)),
            ("run_id", s(&self.run_id)),
            ("risk", s(&self.risk)),
            ("warned", Value::Bool(self.warned)),
            ("elevated", Value::Bool(self.elevated)),
            ("warning_text", s(&self.warning_text)),
            ("subject", s(&self.subject)),
            ("decision", s(&self.decision)),
            ("restore_point_sequence", opt_int(self.restore_point_sequence)),
            ("restore_point_created", s(&self.restore_point_created)),
            ("subjects", strs(&self.subjects)),
            ("target_user", s(&self.target_user)),
            ("target_user_sid", s(&self.target_user_sid)),
            ("target_user_status", s(&self.target_user_status)),
            ("items", strs(&self.items)),
            ("findings", Value::Seq(self.findings.clone())),
            ("metrics", Value::Seq(self.metrics.clone())),
            ("duration_sec", self.duration_sec.map_or(Value::Null, Value::Float)),
        ];
        if !self.engine_run.is_empty() {
            fields.push(("engine_run", s(&self.engine_run)));
        }
        Value::Map(fields.into_iter().map(|(k, v)| (s(k), v)).collect())
    }

    /// `audit_log.entry_line`: the log line, without its newline.
    pub fn to_line(&self) -> String {
        pyjson::dumps(&self.to_value(), true)
    }

    /// One log line back into an entry; missing keys get the defaults.
    pub fn from_line(line: &str) -> Result<AuditEntry, String> {
        let v = pyjson::loads(line)?;
        if !matches!(v, Value::Map(_)) {
            return Err("an audit log line is a JSON object".into());
        }
        let text = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or_default().to_owned();
        let flag = |k: &str| matches!(v.get(k), Some(Value::Bool(true)));
        let int = |k: &str| v.get(k).and_then(Value::as_int).and_then(|i| i64::try_from(i).ok());
        let list = |k: &str| match v.get(k) {
            Some(Value::Seq(items)) => items.clone(),
            _ => vec![],
        };
        let texts = |k: &str| list(k).iter().filter_map(|x| x.as_str().map(String::from)).collect();
        Ok(AuditEntry {
            timestamp: text("timestamp"),
            module_id: text("module_id"),
            action_id: text("action_id"),
            command: text("command"),
            exit_code: int("exit_code"),
            output: text("output"),
            dry_run: flag("dry_run"),
            hostname: text("hostname"),
            run_id: text("run_id"),
            risk: text("risk"),
            warned: flag("warned"),
            elevated: flag("elevated"),
            warning_text: text("warning_text"),
            subject: text("subject"),
            decision: text("decision"),
            restore_point_sequence: int("restore_point_sequence"),
            restore_point_created: text("restore_point_created"),
            subjects: texts("subjects"),
            target_user: text("target_user"),
            target_user_sid: text("target_user_sid"),
            target_user_status: text("target_user_status"),
            items: texts("items"),
            findings: list("findings"),
            metrics: list("metrics"),
            duration_sec: match v.get("duration_sec") {
                Some(Value::Float(f)) => Some(*f),
                Some(Value::Int(i)) => Some(*i as f64),
                _ => None,
            },
            engine_run: text("engine_run"),
        })
    }
}

/// `audit_log.audit_log_path`.
pub fn audit_log_path(state_dir: &Path, run_id: &str) -> PathBuf {
    state_dir.join("Logs").join(format!("{run_id}.jsonl"))
}

/// `audit_log.append_entry`.
pub fn append_entry(state_dir: &Path, run_id: &str, entry: &AuditEntry) -> std::io::Result<()> {
    let path = audit_log_path(state_dir, run_id);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut file = std::fs::OpenOptions::new().create(true).append(true).open(path)?;
    file.write_all(format!("{}\n", bounded_line(entry)).as_bytes())
}

/// One audit line stays readable (review M4): the executor keeps at most
/// 1 MiB of output, which JSON escaping can still grow about six-fold.
pub const MAX_AUDIT_LINE: usize = 8 << 20;

/// [`AuditEntry::to_line`], with the output replaced by a note when the
/// line would exceed [`MAX_AUDIT_LINE`] (Python writes any length).
pub fn bounded_line(entry: &AuditEntry) -> String {
    let line = entry.to_line();
    if line.len() <= MAX_AUDIT_LINE {
        return line;
    }
    let mut short = entry.clone();
    short.output = format!("[PortableFix] Output not kept: the audit line would have been {} bytes.", line.len());
    short.to_line()
}

/// `round(x, 2)` for the duration (ties to even on the binary value, like Python).
pub fn round2(x: f64) -> f64 {
    let scaled = format!("{x:.2}");
    scaled.parse().unwrap_or(x)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_oversized_audit_line_drops_the_output_only() {
        let mut entry = AuditEntry::new("m", "a", "c", Some(0), &"\u{1}".repeat(2 << 20));
        entry.run_id = "r".into();
        let line = bounded_line(&entry);
        assert!(line.len() <= MAX_AUDIT_LINE);
        assert!(line.contains("Output not kept") && line.contains(r#""run_id": "r""#), "{line}");
        let small = AuditEntry::new("m", "a", "c", Some(0), "fine");
        assert_eq!(bounded_line(&small), small.to_line());
    }

    #[test]
    fn timestamps_are_python_isoformat() {
        assert_eq!(iso_utc(0, 0), "1970-01-01T00:00:00+00:00");
        assert_eq!(iso_utc(1_798_000_000, 42), "2026-12-23T04:26:40.000042+00:00");
        assert_eq!(iso_utc(951_782_400, 0), "2000-02-29T00:00:00+00:00");
    }

    #[test]
    fn a_line_round_trips_byte_for_byte() {
        let line = r#"{"timestamp": "2026-12-22T09:06:40.000042+00:00", "module_id": "m01", "action_id": "flush_dns", "command": "ipconfig /flushdns", "exit_code": 0, "output": "\u017e\n\"x\"", "dry_run": false, "hostname": "PC-1", "run_id": "R1", "risk": "SAFE", "warned": false, "elevated": false, "warning_text": "", "subject": "", "decision": "", "restore_point_sequence": null, "restore_point_created": "", "subjects": [], "target_user": "", "target_user_sid": "", "target_user_status": "", "items": ["a"], "findings": [{"id": "x", "n": 1.5}], "metrics": [], "duration_sec": 1.25}"#;
        assert_eq!(AuditEntry::from_line(line).unwrap().to_line(), line);
    }

    #[test]
    fn rounding_matches_python() {
        assert_eq!(round2(1.005), 1.0); // 1.005 is 1.00499999... in binary, as in Python
        assert_eq!(round2(2.675), 2.67);
        assert_eq!(round2(0.125), 0.12);
        assert_eq!(round2(12.3456), 12.35);
    }
}

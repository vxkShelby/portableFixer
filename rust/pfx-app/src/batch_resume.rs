//! `portablefix/batch_resume.py`: the order of a batch around a restart, the
//! file that keeps what is left (`Data/pending_batch.json`, the same bytes as
//! Python's), and holding off sleep while a batch runs. Nothing is ever
//! registered to start with Windows.
//!
//! The file lies on a stick between the two halves. Stricter than Python: a
//! run id that is not a plain name (it becomes a folder name) and a time not
//! written as PortableFix writes it drop the file.

use crate::json;
use pfx_core::audit::iso_utc;
use pfx_core::casefold::casefold;
use pfx_core::plan;
use pfx_core::pyjson::{self, repr};
use pfx_core::value::Value;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const RESUME_FORMAT_VERSION: i128 = 1;
/// A day later someone else may have used, updated or repaired the PC.
pub const MAX_RESUME_AGE: Duration = Duration::from_secs(24 * 3600);
/// A file "from tomorrow" is not trusted, a small clock difference is fine.
const MAX_CLOCK_SKEW: Duration = Duration::from_secs(5 * 60);

pub fn resume_path(state_dir: &Path) -> PathBuf {
    state_dir.join("Data").join("pending_batch.json")
}

/// Every action that restarts the PC moved to the end, both orders kept.
pub fn order_restarting_last(queue: &[String], restarts_pc: impl Fn(&str) -> bool) -> Vec<String> {
    let (last, first): (Vec<_>, Vec<_>) = queue.iter().cloned().partition(|id| restarts_pc(id));
    [first, last].concat()
}

/// Where an ordered batch stops for a restart: the action it is for, and what
/// waits until after it. None: it runs through.
pub fn plan_restart_split(
    queue: &[String],
    restarts_pc: impl Fn(&str) -> bool,
    restart_before_next: impl Fn(&str) -> bool,
) -> Option<(&str, &[String])> {
    let at = queue.iter().position(|id| restarts_pc(id) || restart_before_next(id))?;
    Some((&queue[at], &queue[at + 1..]))
}

/// `PendingBatch`; what each field is for is written there.
#[derive(Debug, Clone, PartialEq)]
pub struct PendingBatch {
    pub run_id: String,
    pub action_ids: Vec<String>,
    pub dry_run: bool,
    pub restart_after: String,
    pub job: Vec<(String, String)>,
    pub undo_steps: Vec<String>,
    pub irreversible: Vec<String>,
    pub hive_backups: Vec<String>,
    pub items: Vec<(String, Vec<String>)>,
    /// A mapping.
    pub snapshot_before: Value,
    pub computer: String,
    pub created: String,
}

/// `items.check_ids` for a value read from a file.
pub(crate) fn check_item_ids(raw: &Value) -> Result<Vec<String>, String> {
    let Value::Seq(raw) = raw else { return Err("items must be a list of ids".into()) };
    let ids: Result<Vec<String>, String> = raw
        .iter()
        .map(|id| match id {
            Value::Str(id) if plan::is_item_id(id) => Ok(id.clone()),
            other => Err(format!("invalid item id {}", repr(other))),
        })
        .collect();
    plan::check_ids(&ids?).map_err(|e| e.to_string())
}

fn entries(value: Option<&Value>) -> impl Iterator<Item = (&str, &Value)> {
    let entries = match value {
        Some(Value::Map(entries)) => entries.as_slice(),
        _ => &[],
    };
    entries.iter().filter_map(|(key, value)| Some((key.as_str()?, value)))
}

/// A run id names the run's files and folders.
fn is_run_id(id: &str) -> bool {
    !id.is_empty() && !id.starts_with('.') && id.chars().all(|c| c.is_ascii_alphanumeric() || "_.-".contains(c))
}

impl PendingBatch {
    fn to_value(&self) -> Value {
        let text = |s: &String| Value::Str(s.clone());
        let list = |items: &[String]| Value::Seq(items.iter().map(text).collect());
        let fields = [
            ("run_id", text(&self.run_id)),
            ("action_ids", list(&self.action_ids)),
            ("dry_run", Value::Bool(self.dry_run)),
            ("restart_after", text(&self.restart_after)),
            ("job", Value::Map(self.job.iter().map(|(k, v)| (text(k), text(v))).collect())),
            ("undo_steps", list(&self.undo_steps)),
            ("irreversible", list(&self.irreversible)),
            ("hive_backups", list(&self.hive_backups)),
            ("items", Value::Map(self.items.iter().map(|(id, picks)| (text(id), list(picks))).collect())),
            ("snapshot_before", self.snapshot_before.clone()),
            ("computer", text(&self.computer)),
            ("created", text(&self.created)),
            ("version", Value::Int(RESUME_FORMAT_VERSION)),
        ];
        Value::Map(fields.into_iter().map(|(key, value)| (Value::Str(key.into()), value)).collect())
    }

    /// `_parse`: None for anything that is not a batch to go on with; a
    /// damaged optional field is dropped.
    fn from_value(raw: &Value) -> Option<PendingBatch> {
        if raw.get("version") != Some(&Value::Int(RESUME_FORMAT_VERSION)) {
            return None;
        }
        let run_id = raw.get("run_id")?.as_str().filter(|id| is_run_id(id))?;
        let Some(Value::Seq(ids)) = raw.get("action_ids") else { return None };
        let action_ids: Vec<String> =
            ids.iter().map(|id| id.as_str().filter(|id| !id.is_empty()).map(str::to_owned)).collect::<Option<_>>()?;
        if action_ids.is_empty() {
            return None;
        }
        // `str(raw.get(key) or "")`.
        let text = |key| match raw.get(key).filter(|value| value.is_truthy()) {
            Some(Value::Str(text)) => text.clone(),
            Some(other) => repr(other),
            None => String::new(),
        };
        let strings = |key| match raw.get(key) {
            Some(Value::Seq(items)) => items.iter().filter_map(Value::as_str).map(str::to_owned).collect(),
            _ => Vec::new(),
        };
        let items = entries(raw.get("items"))
            // An id that breaks the rules: that action asks again.
            .filter_map(|(id, picks)| Some((id.to_owned(), check_item_ids(picks).ok()?)))
            .filter(|(id, picks)| action_ids.contains(id) && !picks.is_empty())
            .collect();
        Some(PendingBatch {
            run_id: run_id.to_owned(),
            dry_run: raw.get("dry_run") == Some(&Value::Bool(true)),
            restart_after: text("restart_after"),
            job: entries(raw.get("job")).filter_map(|(k, v)| Some((k.to_owned(), v.as_str()?.to_owned()))).collect(),
            undo_steps: strings("undo_steps"),
            irreversible: strings("irreversible"),
            hive_backups: strings("hive_backups"),
            items,
            snapshot_before: match raw.get("snapshot_before") {
                Some(snapshot @ Value::Map(_)) => snapshot.clone(),
                _ => Value::Map(Vec::new()),
            },
            computer: text("computer"),
            created: text("created"),
            action_ids,
        })
    }
}

fn micros(time: SystemTime) -> i64 {
    time.duration_since(UNIX_EPOCH).map_or(0, |t| t.as_micros() as i64)
}

/// The time [`save_pending`] and Python write (`isoformat()` in UTC), in
/// microseconds from 1970; None for any other form.
fn parse_created(text: &str) -> Option<i64> {
    let number = |from: usize, to: usize| text.get(from..to)?.parse::<i64>().ok();
    let (year, month, day) = (number(0, 4)?, number(5, 7)?, number(8, 10)?);
    let time = number(11, 13)? * 3600 + number(14, 16)? * 60 + number(17, 19)?;
    let fraction = match text.get(19..)?.strip_suffix("+00:00")? {
        "" => 0,
        rest => rest.strip_prefix('.')?.parse::<u32>().ok()?,
    };
    // Howard Hinnant's days_from_civil.
    let year = if month <= 2 { year - 1 } else { year };
    let day_of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let year_of_era = year.rem_euclid(400);
    let days = year.div_euclid(400) * 146_097 + year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year
        - 719_468;
    let secs = days * 86_400 + time;
    // Written back it must be the same text: no 30 February, no other separator.
    (iso_utc(secs, fraction) == text).then_some(secs * 1_000_000 + i64::from(fraction))
}

/// `save_pending`: stamps the batch and writes it whole or not at all (a
/// restart can come right after). On an error the rest of the batch cannot
/// be continued by itself: tell the technician.
pub fn save_pending(
    state_dir: &Path,
    pending: &mut PendingBatch,
    now: SystemTime,
    computer: &str,
) -> io::Result<PathBuf> {
    let now = micros(now);
    pending.created = iso_utc(now / 1_000_000, (now % 1_000_000) as u32);
    pending.computer = computer.to_owned();
    write(state_dir, pending)
}

fn write(state_dir: &Path, pending: &PendingBatch) -> io::Result<PathBuf> {
    let path = resume_path(state_dir);
    std::fs::create_dir_all(state_dir.join("Data"))?;
    let mut text = pyjson::dumps_indented_unicode(&pending.to_value());
    if cfg!(windows) {
        // Python writes the file in text mode.
        text = text.replace('\n', "\r\n");
    }
    let tmp = path.with_extension("json.tmp");
    let mut file = std::fs::File::create(&tmp)?;
    file.write_all(text.as_bytes())?;
    file.sync_all()?;
    drop(file);
    std::fs::rename(tmp, &path)?;
    Ok(path)
}

fn read(state_dir: &Path) -> Option<PendingBatch> {
    let text = String::from_utf8(std::fs::read(resume_path(state_dir)).ok()?).ok()?;
    PendingBatch::from_value(&json::loads(&text).ok()?)
}

/// `sync_undo`: the undo lists of the file saved for `run_id` brought up to
/// date (the window may run more under the same id before the restart). False:
/// there is no such file.
pub fn sync_undo(
    state_dir: &Path,
    run_id: &str,
    undo_steps: &[String],
    irreversible: &[String],
    hive_backups: &[String],
) -> io::Result<bool> {
    let Some(mut pending) = read(state_dir).filter(|pending| pending.run_id == run_id) else { return Ok(false) };
    pending.undo_steps = undo_steps.to_vec();
    pending.irreversible = irreversible.to_vec();
    pending.hive_backups = hive_backups.to_vec();
    write(state_dir, &pending).map(|_| true)
}

/// `saved_hive_paths`: relative to the state folder when inside it, so that a
/// stick with another drive letter after the restart still finds them.
pub fn saved_hive_paths(state_dir: &Path, paths: &[PathBuf]) -> Vec<String> {
    paths.iter().map(|path| path.strip_prefix(state_dir).unwrap_or(path).display().to_string()).collect()
}

pub fn hive_paths_on_load(state_dir: &Path, saved: &[String]) -> Vec<PathBuf> {
    // An absolute path replaces the folder.
    saved.iter().map(|path| state_dir.join(path)).collect()
}

/// `discard_pending`. On a read-only stick the file stays; the next start
/// drops it once it is stale.
pub fn discard_pending(state_dir: &Path) {
    let path = resume_path(state_dir);
    let _ = std::fs::remove_file(path.with_extension("json.tmp"));
    let _ = std::fs::remove_file(path);
}

/// `load_pending`: the saved batch to offer now. One that is damaged, older
/// than [`MAX_RESUME_AGE`], from the future or from another PC is deleted.
pub fn load_pending(state_dir: &Path, now: SystemTime, computer: &str) -> Option<PendingBatch> {
    if !resume_path(state_dir).exists() {
        return None;
    }
    let pending = read(state_dir).filter(|pending| {
        let age = parse_created(&pending.created).map(|created| micros(now) - created);
        age.is_some_and(|age| age >= -(MAX_CLOCK_SKEW.as_micros() as i64) && age <= MAX_RESUME_AGE.as_micros() as i64)
            && casefold(&pending.computer) == casefold(computer)
    });
    if pending.is_none() {
        discard_pending(state_dir);
    }
    pending
}

/// `KeepAwake`: the PC does not go to sleep while this lives (the screen may
/// turn off). Windows keeps it per thread, so it stays on the one that made it.
pub struct KeepAwake(std::marker::PhantomData<*const ()>);

impl KeepAwake {
    pub fn acquire() -> KeepAwake {
        #[cfg(windows)]
        pfx_core::win::keep_awake(true);
        KeepAwake(std::marker::PhantomData)
    }
}

impl Drop for KeepAwake {
    fn drop(&mut self) {
        #[cfg(windows)]
        pfx_core::win::keep_awake(false);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_time_portablefix_writes_is_read() {
        assert_eq!(parse_created("2026-12-23T04:26:40.000042+00:00"), Some(1_798_000_000_000_042));
        assert_eq!(parse_created("2000-02-29T00:00:00+00:00"), Some(951_782_400_000_000));
        for text in [
            "",
            "yesterday",
            "2026-12-23T04:26:40",
            "2026-12-23T04:26:40Z",
            "2026-12-23 04:26:40+00:00",
            "2026-02-30T04:26:40+00:00",
            "2026-13-01T04:26:40+00:00",
            "2026-12-23T24:00:00+00:00",
            "2026-12-23T04:26:40.5+00:00",
            "2026-12-23T04:26:40+01:00",
            "\u{17e}026-12-23T04:26:40+00:00",
        ] {
            assert_eq!(parse_created(text), None, "{text:?}");
        }
    }

    #[test]
    fn a_run_id_is_a_plain_name() {
        assert!(is_run_id("20261207T090001-00000002"));
        for id in ["", ".", "..", "..\\x", "a/b", "C:x", "a b", "\u{17e}"] {
            assert!(!is_run_id(id), "{id:?}");
        }
    }
}

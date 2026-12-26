//! What a real run adds to undo.ps1 (`action_service.undo_outcome`) and
//! the file itself (`undo.create_undo_script`), plus the two generated
//! kinds of step:
//!
//! * `ops:` actions (`ops.undo_step` / `undo_script`): read the state file
//!   (version 1 = the process's HKCU, 2 = the named user's hive) that the
//!   generated command wrote, check it against the catalog's ops, and
//!   restore exactly what it captured. The key, value name, service and task
//!   always come from the catalog; the file only supplies prior values,
//!   each validated by type before it becomes a PowerShell literal.
//! * per-item actions (`items.undo_records` / `undo_step`): one step per
//!   item the command reported as changed (`PFJSON:{"undo": ...}`), only
//!   for items the technician picked.
//!
//! Security: nothing here grants rights. undo.ps1 gets the central backup-
//! folder ACL step ([`crate::plan`]'s `harden_ps`, `backup_acl.py`) in front
//! of steps that touch `%ProgramData%\PortableFix`, exactly as Python does.

use crate::model::{ActionDef, RiskLevel};
use crate::ops::{
    ancestors, hive_name, is_reg_path, ps_bool, ps_str, ps_value, user_rest, uses_classes, uses_hkcu, Op, RegValue,
    DEFAULT_VALUE_NAME, IDENTITY, REG_TYPES, SERVICES_KEY,
};
use crate::plan::{is_item_id, references_backup_dir, undo_step as plain_undo_step, TargetUser};
use crate::ps_helpers::helpers_for;
use crate::pyjson::{self, repr, repr_opt};
use crate::pystr::{collapse_whitespace, py_len, splitlines};
use crate::resources::ps_text;
use crate::value::Value;
use std::io::Write;
use std::path::{Path, PathBuf};

const SC_EXE_CALL: &str = "& (Join-Path ([Environment]::SystemDirectory) 'sc.exe')";
const CLASSES: &str = r"software\classes";

/// `ops.OpsStateError` / `items.ItemsError`: the message Python would show.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UndoError(pub String);

type R<T> = Result<T, UndoError>;

fn err<T>(msg: impl Into<String>) -> R<T> {
    Err(UndoError(msg.into()))
}

/// `ops._SID_RE`: `^S-1-[0-9]+(?:-[0-9]+){1,14}$`.
fn is_state_sid(sid: &str) -> bool {
    let Some(rest) = sid.strip_prefix("S-1-") else { return false };
    let parts: Vec<&str> = rest.split('-').collect();
    (2..=15).contains(&parts.len()) && parts.iter().all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
}

fn provider_path(path: &str, sid: Option<&str>) -> String {
    let (hive, rest) = path.split_once('\\').unwrap_or((path, ""));
    if let (true, Some(sid)) = (hive == "HKCU", sid) {
        let (suffix, below) = user_rest(rest);
        let below = if below.is_empty() { String::new() } else { format!("\\{below}") };
        return format!("Registry::HKEY_USERS\\{sid}{suffix}{below}");
    }
    format!("Registry::{}\\{rest}", hive_name(hive))
}

fn is_ancestor_or_self(ancestor: &str, path: &str) -> bool {
    let (a, p) = (ancestor.to_lowercase(), path.to_lowercase());
    p == a || p.starts_with(&format!("{a}\\"))
}

fn int_of(v: Option<&Value>) -> Option<i128> {
    v.and_then(Value::as_int)
}

/// `ops._restored_value`.
fn restored_value(reg_type: &str, value: Option<&Value>) -> R<RegValue> {
    let shown = repr_opt(value);
    match reg_type {
        "DWord" => match int_of(value) {
            Some(i) if (-(1i128 << 31)..=(1i128 << 32) - 1).contains(&i) => {
                Ok(RegValue::Int(i.rem_euclid(1 << 32) as u64))
            }
            _ => err(format!("invalid DWord {shown}")),
        },
        "QWord" => match int_of(value) {
            Some(i) if (-(1i128 << 63)..=(1i128 << 64) - 1).contains(&i) => {
                Ok(RegValue::Int(i.rem_euclid(1 << 64) as u64))
            }
            _ => err(format!("invalid QWord {shown}")),
        },
        "String" | "ExpandString" => match value {
            Some(Value::Str(s)) => Ok(RegValue::Str(s.clone())),
            _ => err(format!("invalid {reg_type} {shown}")),
        },
        "MultiString" => match value {
            Some(Value::Str(s)) => Ok(RegValue::Multi(vec![s.clone()])),
            Some(Value::Seq(items)) if items.iter().all(|i| i.as_str().is_some()) => {
                Ok(RegValue::Multi(items.iter().filter_map(|i| i.as_str().map(String::from)).collect()))
            }
            _ => err(format!("invalid MultiString {shown}")),
        },
        "Binary" => {
            let items = match value {
                Some(Value::Int(i)) => vec![Value::Int(*i)],
                Some(Value::Seq(items)) => items.clone(),
                _ => return err(format!("invalid Binary {shown}")),
            };
            let bytes: Option<Vec<u8>> = items.iter().map(|b| b.as_int().and_then(|i| u8::try_from(i).ok())).collect();
            match bytes {
                Some(b) => Ok(RegValue::Bytes(b)),
                // The repr is of the list as Python saw it (a bare int became [int]).
                None => err(format!("invalid Binary {}", repr(&Value::Seq(items)))),
            }
        }
        other => err(format!("unknown registry type {}", repr(&Value::Str(other.into())))),
    }
}

/// `ops._show`.
fn show(reg_type: &str, value: &RegValue) -> String {
    match value {
        RegValue::Bytes(b) => {
            format!("hex:{} (Binary)", b.iter().map(|x| format!("{x:02x}")).collect::<Vec<_>>().join(","))
        }
        RegValue::Multi(m) => {
            let list = Value::Seq(m.iter().map(|s| Value::Str(s.clone())).collect());
            format!("{} (MultiString)", pyjson::dumps(&list, false))
        }
        RegValue::Int(i) => format!("{i} ({reg_type})"),
        RegValue::Str(s) => format!("'{s}' ({reg_type})"),
    }
}

fn existed(entry: &Value) -> bool {
    matches!(entry.get("existed"), Some(Value::Bool(true)))
}

/// `ops._undo_reg`.
fn undo_reg(path: &str, name: &str, entry: &Value, sid: Option<&str>) -> R<Vec<String>> {
    let p = ps_str(&provider_path(path, sid));
    let what = format!("{path}\\{name}");
    if existed(entry) {
        let kind = match entry.get("kind") {
            Some(Value::Str(k)) if REG_TYPES.contains(&k.as_str()) => k.clone(),
            other => return err(format!("{what}: unknown registry type {}", repr_opt(other))),
        };
        let value = restored_value(&kind, entry.get("value"))?;
        return Ok(vec![
            format!("if (-not (Test-Path -LiteralPath {p})) {{ New-Item -Path {p} -Force | Out-Null }}"),
            format!(
                "New-ItemProperty -LiteralPath {p} -Name {} -Value {} -PropertyType {kind} -Force | Out-Null",
                ps_str(name),
                ps_value(&kind, &value)
            ),
            format!("Write-Output {}", ps_str(&format!("Restored {what} = {}", show(&kind, &value)))),
        ]);
    }
    let vn = ps_str(if name == DEFAULT_VALUE_NAME { "" } else { name });
    Ok(vec![
        format!(
            "if ((Test-Path -LiteralPath {p}) -and (@((Get-Item -LiteralPath {p}).GetValueNames()) -contains {vn})) \
             {{ Remove-ItemProperty -LiteralPath {p} -Name {} }}",
            ps_str(name)
        ),
        format!("Write-Output {}", ps_str(&format!("Restored {what}: deleted (it did not exist before)"))),
    ])
}

const SC_START: [&str; 5] = ["boot", "system", "auto", "demand", "disabled"];
const START_NAMES: [&str; 5] = ["boot", "system", "automatic", "manual", "disabled"];

/// `ops._undo_service`.
fn undo_service(name: &str, entry: &Value) -> R<Vec<String>> {
    if !existed(entry) {
        return Ok(vec![]);
    }
    let (start, delayed) = (entry.get("start"), entry.get("delayed"));
    let (start_n, delayed_b) = match (int_of(start), delayed) {
        (Some(s @ 0..=4), Some(Value::Bool(d))) => (s as usize, *d),
        _ => return err(format!("service {name}: invalid start {}/{}", repr_opt(start), repr_opt(delayed))),
    };
    let both = start_n == 2 && delayed_b;
    let arg = if both { "delayed-auto" } else { SC_START[start_n] };
    let shown = if both { "automatic (delayed)" } else { START_NAMES[start_n] };
    let p = ps_str(&format!("{SERVICES_KEY}{name}"));
    let delayed_check = if start_n == 2 { format!(" -or ($pfDl -ne {})", ps_bool(delayed_b)) } else { String::new() };
    Ok(vec![
        format!("$null = {SC_EXE_CALL} config {} start= {arg}", ps_str(name)),
        "if ($LASTEXITCODE -ne 0) { throw ('sc.exe config failed with exit code ' + $LASTEXITCODE) }".into(),
        format!(
            "$pfSk = Get-Item -LiteralPath {p}; $pfNames = @($pfSk.GetValueNames()); $pfSt = $null; \
             if ($pfNames -contains 'Start') {{ $pfSt = [int]$pfSk.GetValue('Start') }}; \
             $pfDl = [bool](($pfNames -contains 'DelayedAutostart') -and ([int]$pfSk.GetValue('DelayedAutostart') -eq 1))"
        ),
        format!(
            "if (($pfSt -ne {start_n}){delayed_check}) {{ throw ('the start type is Start=' + [string]$pfSt + ', delayed=' + [string]$pfDl + ' after sc.exe config') }}"
        ),
        format!("Write-Output {}", ps_str(&format!("Restored service {name} start type: {shown}"))),
    ])
}

/// `ops._undo_task`.
fn undo_task(path: &str, entry: &Value) -> R<Vec<String>> {
    if !existed(entry) {
        return Ok(vec![]);
    }
    let enabled = match entry.get("enabled") {
        Some(Value::Bool(b)) => *b,
        other => return err(format!("task {path}: invalid enabled {}", repr_opt(other))),
    };
    let (folder, name) = path.rsplit_once('\\').unwrap_or(("", path));
    let verb = if enabled { "Enable-ScheduledTask" } else { "Disable-ScheduledTask" };
    Ok(vec![
        format!("{verb} -TaskPath {} -TaskName {} | Out-Null", ps_str(&format!("{folder}\\")), ps_str(name)),
        format!(
            "Write-Output {}",
            ps_str(&format!("Restored task {path}: {}", if enabled { "enabled" } else { "disabled" }))
        ),
    ])
}

/// `ops._guarded`: one failing restore never stops the rest of undo.ps1.
fn guarded(lines: &[String], what: &str) -> String {
    format!(
        "try {{ {} }} catch {{ $script:__pfUndoFailed++; Write-Output ('FAILED to restore ' + {} + ' (' + [string]$_.FullyQualifiedErrorId + ', HRESULT 0x' + ('{{0:X8}}' -f $_.Exception.HResult) + '): ' + $_.Exception.Message) }}",
        lines.join("; "),
        ps_str(what)
    )
}

/// `ops.undo_script`: the undo.ps1 step restoring what `state` captured.
pub fn ops_undo_script(action_id: &str, op_list: &[Op], state: &Value, state_path: Option<&str>) -> R<String> {
    let version = match state.get("version").and_then(Value::as_int) {
        Some(v @ (1 | 2)) if matches!(state, Value::Map(_)) => v,
        _ => return err("unknown state file format"),
    };
    if state.get("action").and_then(Value::as_str) != Some(action_id) {
        return err(format!(
            "state file belongs to {}, not {}",
            repr_opt(state.get("action")),
            repr(&Value::Str(action_id.into()))
        ));
    }
    let entries = match state.get("entries") {
        Some(Value::Seq(e)) if e.len() == op_list.len() => e,
        _ => return err("state file does not list one entry per op"),
    };
    let hkcu = uses_hkcu(op_list);
    let sid = state.get("sid").and_then(Value::as_str).filter(|s| is_state_sid(s));
    if hkcu && sid.is_none() {
        return err(format!("invalid user SID {}", repr_opt(state.get("sid"))));
    }
    let user = match state.get("user") {
        Some(Value::Str(u)) => collapse_whitespace(u).chars().take(200).collect(),
        _ => "?".to_owned(),
    };
    let hive_sid = if hkcu && version >= 2 { sid } else { None };

    let (mut plain, mut per_user) = (Vec::new(), Vec::new());
    let mut created: Vec<(String, String)> = Vec::new();
    for index in (0..op_list.len()).rev() {
        let (op, entry) = (&op_list[index], &entries[index]);
        let matches_op = matches!(entry, Value::Map(_))
            && int_of(entry.get("i")) == Some(index as i128)
            && entry.get("op").and_then(Value::as_str) == Some(op.kind());
        if !matches_op {
            return err(format!("entry {index} does not match op {}", op.kind()));
        }
        if !matches!(entry.get("existed"), Some(Value::Bool(_))) {
            return err(format!("entry {index}: invalid 'existed'"));
        }
        match op {
            Op::RegSet { path, name, .. } | Op::RegDelete { path, name } => {
                if entry.get("key").and_then(Value::as_str) != Some(path)
                    || entry.get("name").and_then(Value::as_str) != Some(name)
                {
                    return err(format!("entry {index} is for another value"));
                }
                let lines = undo_reg(path, name, entry, hive_sid)?;
                if let (Op::RegSet { .. }, Some(missing)) =
                    (op, entry.get("missing_from").filter(|v| **v != Value::Null))
                {
                    let ok = !existed(entry)
                        && missing.as_str().is_some_and(|m| is_reg_path(m) && is_ancestor_or_self(m, path));
                    if !ok {
                        return err(format!("entry {index}: invalid missing_from {}", repr(missing)));
                    }
                    let depth = missing.as_str().unwrap_or_default().matches('\\').count();
                    for key in std::iter::once(path.clone()).chain(ancestors(path)) {
                        if key.matches('\\').count() >= depth && !created.iter().any(|(l, _)| *l == key.to_lowercase())
                        {
                            created.push((key.to_lowercase(), key));
                        }
                    }
                }
                let target = if path.starts_with("HKCU\\") { &mut per_user } else { &mut plain };
                target.push(guarded(&lines, &format!("{path}\\{name}")));
            }
            Op::ServiceStartType { name, .. } => {
                if entry.get("name").and_then(Value::as_str) != Some(name) {
                    return err(format!("entry {index} is for another service"));
                }
                let lines = undo_service(name, entry)?;
                if !lines.is_empty() {
                    plain.push(guarded(&lines, &format!("service {name}")));
                }
            }
            Op::TaskState { path, .. } => {
                if entry.get("path").and_then(Value::as_str) != Some(path) {
                    return err(format!("entry {index} is for another task"));
                }
                let lines = undo_task(path, entry)?;
                if !lines.is_empty() {
                    plain.push(guarded(&lines, &format!("task {path}")));
                }
            }
        }
    }

    // Keys the run created: last, deepest first (stable), only while empty.
    let mut keys: Vec<String> = created.into_iter().map(|(_, k)| k).collect();
    keys.sort_by_key(|k| std::cmp::Reverse(k.matches('\\').count()));
    for key in keys {
        if hive_sid.is_some() && key.to_lowercase() == format!("hkcu\\{CLASSES}") {
            continue; // the root of <sid>_Classes, never removable
        }
        let p = ps_str(&provider_path(&key, hive_sid));
        let removal = format!(
            "if (Test-Path -LiteralPath {p}) {{ $k = Get-Item -LiteralPath {p}; \
             if ((@($k.GetValueNames()).Count -eq 0) -and ([int]$k.SubKeyCount -eq 0)) {{ Remove-Item -LiteralPath {p}; \
             Write-Output {} }} else {{ Write-Output {} }} }}",
            ps_str(&format!("Removed key {key} (it did not exist before)")),
            ps_str(&format!("Kept key {key}: it did not exist before, but now holds data PortableFix did not write."))
        );
        let target = if key.starts_with("HKCU\\") { &mut per_user } else { &mut plain };
        target.push(guarded(&[removal], &key));
    }

    let where_ = state_path.map_or_else(|| "?".to_owned(), collapse_whitespace);
    let mut lines = vec![
        format!("# {}: restores the state captured just before it ran ({where_})", collapse_whitespace(action_id)),
        "& {".to_owned(),
        "$ErrorActionPreference = 'Stop'".to_owned(),
    ];
    lines.extend(plain);
    let sid = sid.unwrap_or_default();
    if let (false, Some(hive_sid)) = (per_user.is_empty(), hive_sid) {
        let mut need = vec![ps_str(hive_sid)];
        if uses_classes(op_list) {
            need.push(ps_str(&format!("{hive_sid}_Classes")));
        }
        lines.extend(ps_text().ops_hive_funcs.iter().cloned());
        lines.push(format!(
            "# If this script is stopped while HKU\\{hive_sid} is loaded, it stays loaded until a restart."
        ));
        lines.push(format!(
            "$pfLoadedHives = New-Object System.Collections.ArrayList; $pfOpen = $false; \
             try {{ pfHivesOpen {} @({}) $pfLoadedHives; $pfOpen = $true }} \
             catch {{ $pfE = $_; pfHivesClose $pfLoadedHives; Write-Output ({} + $pfE.Exception.Message + '). Run undo.ps1 as an administrator.') }}",
            ps_str(hive_sid),
            need.join(", "),
            ps_str(&format!(
                "Skipped the HKCU values of {user} ({hive_sid}): the registry hive is not loaded and could not be loaded ("
            ))
        ));
        lines.push("if ($pfOpen) { try {".into());
        lines.extend(per_user);
        lines.push("} finally { $k = $null; pfHivesClose $pfLoadedHives } }".into());
    } else if !per_user.is_empty() {
        lines.push(format!(
            "$pfSame = $false; try {{ $pfSame = ([string]({IDENTITY}.User.Value) -eq {}) }} catch {{ }}",
            ps_str(sid)
        ));
        lines.push(format!(
            "if (-not $pfSame) {{ Write-Output {} }}",
            ps_str(&format!(
                "Skipped the HKCU values of {user} ({sid}): this undo runs as a different user, whose HKCU is another hive. Run undo.ps1 as {user}."
            ))
        ));
        lines.push("if ($pfSame) {".into());
        lines.extend(per_user);
        lines.push("}".into());
    }
    lines.push("}".into());
    Ok(lines.join("\n"))
}

/// `ops.saved_state_sha256`: the hash the command printed for the state file it
/// wrote. Only the first such record counts: it is printed before anything read
/// from the PC.
fn saved_state_sha256(payloads: &[Value]) -> Option<String> {
    let value = payloads.iter().find_map(|p| p.get("ops_state_sha256"))?.as_str()?;
    (value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())).then(|| value.to_ascii_lowercase())
}

/// `ops.undo_step`: None when the run never saved its state (it refused
/// before changing anything); an error when the file is there but unusable, or
/// is not the file with `sha256` ([`saved_state_sha256`]) that the command wrote
/// (None: the run printed none, so nothing shows that it is).
pub fn ops_undo_step(
    action_id: &str,
    op_list: &[Op],
    state_path: Option<&Path>,
    sha256: Option<&str>,
) -> R<Option<String>> {
    let Some(path) = state_path.filter(|p| p.is_file()) else { return Ok(None) };
    let shown = path.display().to_string();
    let text = read_capped_regular_file(path, MAX_STATE_FILE)
        // The bytes that are checked are the bytes that are used.
        .and_then(|b| match sha256 {
            Some(want) if crate::integrity::sha256_hex(&b) == want => Ok(b),
            Some(_) => Err(format!("state file {shown} was changed after the run saved it")),
            // Python accepts it, for a run of an earlier version's command.
            None => Err("the run printed no SHA-256 of it".into()),
        })
        .and_then(|b| String::from_utf8(b).map_err(|e| e.to_string()))
        .map_err(|e| UndoError(format!("state file {shown} could not be read: {e}")))?;
    let text = text.strip_prefix('\u{feff}').unwrap_or(&text);
    let state = pyjson::loads(text).map_err(|e| UndoError(format!("state file {shown} could not be read: {e}")))?;
    ops_undo_script(action_id, op_list, &state, Some(&shown)).map(Some)
}

/// An ops state file is a few KiB; anything bigger was not written by a run.
pub const MAX_STATE_FILE: u64 = 1 << 20;
/// `undo._MAX_SCRIPT_BYTES`: far above any real script.
pub const MAX_UNDO_SCRIPT: u64 = 10 << 20;

/// The file's bytes, refused when it is a link or junction (the folder is
/// user-writable: review M5), not a plain file, or longer than `cap`.
pub fn read_capped_regular_file(path: &Path, cap: u64) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let meta = std::fs::symlink_metadata(path).map_err(|e| e.to_string())?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return Err("not a plain file (a link or junction?)".into());
    }
    if meta.len() > cap {
        return Err(format!("{} bytes, more than a run writes ({cap})", meta.len()));
    }
    let mut data = Vec::new();
    std::fs::File::open(path).and_then(|f| f.take(cap + 1).read_to_end(&mut data)).map_err(|e| e.to_string())?;
    if data.len() as u64 > cap {
        return Err("grew while it was read".into());
    }
    Ok(data)
}

/// What `pfx undo` may show (review M5): undo.ps1 is not signed (a key on
/// the stick would sit next to the file it protects), so this only refuses
/// what [`create_undo_script`] never writes - a missing BOM, non-UTF-8, the
/// header of another run, terminal control characters (review L7) - and
/// returns the text without the BOM.
pub fn check_undo_script(data: &[u8], run_id: &str) -> Result<String, String> {
    let body = data.strip_prefix(b"\xef\xbb\xbf").ok_or("no UTF-8 BOM - not written by PortableFix")?;
    let text = std::str::from_utf8(body).map_err(|_| "not UTF-8 - not written by PortableFix")?;
    let mut lines = text.lines();
    if lines.next() != Some(TITLE_LINE) || lines.next() != Some(&format!("# run_id: {run_id}")) {
        return Err(format!("the header is not the one PortableFix writes for run {run_id}"));
    }
    // A CR only as part of CRLF (what Python's text mode writes on Windows): a
    // bare CR rewrites the terminal line. Bidi and invisible format
    // characters reorder or hide what the user reads; the BOM is stripped above.
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        let bare_cr = c == '\r' && chars.peek() != Some(&'\n');
        let control = c.is_control() && !matches!(c, '\t' | '\r' | '\n');
        let format =
            matches!(c, '\u{200B}'..='\u{200F}' | '\u{2028}'..='\u{202E}' | '\u{2060}'..='\u{2069}' | '\u{FEFF}');
        if bare_cr || control || format {
            return Err(format!("holds the character U+{:04X} - not written by PortableFix", u32::from(c)));
        }
    }
    Ok(text.to_owned())
}

// --- per-item undo (items.py) -------------------------------------------------

const MAX_PRIOR_KEYS: usize = 16;
const MAX_PRIOR_TEXT: usize = 8192;

/// `^[A-Za-z][A-Za-z0-9_]{0,31}$`
fn is_prior_key(k: &str) -> bool {
    (1..=32).contains(&k.len())
        && k.starts_with(|c: char| c.is_ascii_alphabetic())
        && k.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
}

/// `items._clean_prior`: a small flat object of text, integers, booleans, null.
fn clean_prior(prior: Option<&Value>) -> R<Vec<(String, Value)>> {
    let entries = match prior {
        None | Some(Value::Null) => return Ok(vec![]),
        Some(Value::Map(e)) if e.len() <= MAX_PRIOR_KEYS => e,
        _ => return err("prior must be a small flat object"),
    };
    let mut clean = Vec::new();
    for (k, v) in entries {
        let key = match k {
            Value::Str(s) if is_prior_key(s) => s.clone(),
            other => return err(format!("invalid prior key {}", repr(other))),
        };
        // PowerShell refuses `@{ a = 1; A = 2 }` at parse time, which stops
        // the whole undo.ps1 (review L12; Python's items.py accepts them).
        if clean.iter().any(|(seen, _): &(String, Value)| seen.eq_ignore_ascii_case(&key)) {
            return err(format!("prior key {key} twice (keys are case-insensitive)"));
        }
        match v {
            Value::Null | Value::Bool(_) => {}
            Value::Int(i) if !(-(1i128 << 63)..(1i128 << 64)).contains(i) => {
                return err(format!("prior {key}: integer out of range"))
            }
            Value::Int(_) => {}
            Value::Str(s) if py_len(s) > MAX_PRIOR_TEXT => return err(format!("prior {key}: text too long")),
            Value::Str(_) => {}
            _ => return err(format!("prior {key}: only text, integers, true/false and null")),
        }
        clean.push((key, v.clone()));
    }
    Ok(clean)
}

/// `items.undo_records`: (id, prior) for every selected item the command
/// reported as changed; malformed or unselected records are dropped.
pub fn undo_records(payloads: &[Value], selected: &[String]) -> Vec<(String, Vec<(String, Value)>)> {
    let mut result: Vec<(String, Vec<(String, Value)>)> = Vec::new();
    for raw in crate::output::records(payloads, "undo") {
        if !matches!(raw, Value::Map(_)) {
            continue;
        }
        let Some(id) = raw.get("id").and_then(Value::as_str) else { continue };
        if !selected.iter().any(|s| s == id) || result.iter().any(|(seen, _)| seen == id) {
            continue;
        }
        if let Ok(prior) = clean_prior(raw.get("prior")) {
            result.push((id.to_owned(), prior));
        }
    }
    result
}

fn ps_literal(v: &Value) -> String {
    match v {
        Value::Null => "$null".into(),
        Value::Bool(b) => ps_bool(*b).into(),
        Value::Int(i) if (-(1i128 << 63)..(1i128 << 63)).contains(i) => i.to_string(),
        Value::Int(i) => format!("([decimal]'{i}')"),
        Value::Str(s) => ps_str(s),
        other => ps_str(&pyjson::dumps(other, false)),
    }
}

/// `items.undo_step`: one undo.ps1 step restoring one item.
pub fn item_undo_step(
    action_id: &str,
    undo_command: &str,
    item_id: &str,
    prior: &[(String, Value)],
    user_prelude: &str,
) -> R<String> {
    if !is_item_id(item_id) {
        return err(format!("invalid item id {}", repr(&Value::Str(item_id.into()))));
    }
    let prior_map = Value::Map(prior.iter().map(|(k, v)| (Value::Str(k.clone()), v.clone())).collect());
    let prior = clean_prior(Some(&prior_map))?;
    let fields: Vec<String> = prior.iter().map(|(k, v)| format!("{k} = {}", ps_literal(v))).collect();
    Ok(format!(
        "# {}: item {item_id}\n{user_prelude}& {{ $ErrorActionPreference = 'Stop'; $__pfItem = {}; $__pfPrior = @{{ {} }}; \
         try {{ {undo_command} }} catch {{ $script:__pfUndoFailed++; Write-Output ('FAILED to restore ' + $__pfItem + ' (' + [string]$_.FullyQualifiedErrorId + '): ' + $_.Exception.Message) }} }}",
        collapse_whitespace(action_id),
        ps_str(item_id),
        fields.join("; ")
    ))
}

// --- action_service.undo_outcome -------------------------------------------------

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct UndoOutcome {
    pub steps: Vec<String>,
    /// One "not reversible" line for undo.ps1's header, or "".
    pub irreversible: String,
}

fn irreversible(action: &ActionDef, language: &str, exit_code: i64, problem: &str) -> UndoOutcome {
    let label = if language == "en" { &action.label_en } else { &action.label_sk };
    let mut text = format!("[{}] {label} ({})", action.risk.as_str(), action.id);
    if !problem.is_empty() {
        text += &format!(" - {problem}");
    }
    if exit_code != 0 {
        // A failed run may still have changed part of the system.
        text += &format!(" - exit {exit_code}");
    }
    UndoOutcome { steps: vec![], irreversible: text }
}

/// `action_service._user_prelude`.
fn user_prelude(step: &str, target_user: Option<&TargetUser>) -> String {
    if !step.contains("$__pfUser") {
        return String::new();
    }
    "Remove-Variable __pfUserHive,__pfUserSid,__pfUserProfile,__pfUserAdminProt -EA SilentlyContinue; ".to_owned()
        + &target_user.map(TargetUser::prelude).unwrap_or_default()
}

/// What one real (not DRY-RUN) run adds to undo.ps1.
pub struct RunResult<'a> {
    pub exit_code: i64,
    pub target_user: Option<&'a TargetUser>,
    pub ops_state: Option<&'a Path>,
    pub item_ids: &'a [String],
    pub payloads: &'a [Value],
}

/// `action_service.undo_outcome`.
pub fn undo_outcome(action: &ActionDef, run: &RunResult, language: &str) -> UndoOutcome {
    let code = run.exit_code;
    if !action.ops.is_empty() {
        let saved = saved_state_sha256(run.payloads);
        return match ops_undo_step(&action.id, &action.ops, run.ops_state, saved.as_deref()) {
            Err(UndoError(problem)) => irreversible(action, language, code, &problem),
            Ok(Some(step)) => UndoOutcome { steps: vec![step], irreversible: String::new() },
            Ok(None) if code != 0 => UndoOutcome::default(),
            Ok(None) => irreversible(action, language, code, "the state file with the previous values is missing"),
        };
    }
    if action.items_command.is_some() {
        if let Some(undo) = &action.undo_command {
            let prelude = user_prelude(undo, run.target_user) + &helpers_for(undo);
            let steps: Vec<String> = undo_records(run.payloads, run.item_ids)
                .iter()
                .filter_map(|(id, prior)| item_undo_step(&action.id, undo, id, prior, &prelude).ok())
                .collect();
            if !steps.is_empty() {
                return UndoOutcome { steps, irreversible: String::new() };
            }
            if code == 0 {
                return UndoOutcome::default();
            }
            return irreversible(action, language, code, "no item reported what it changed");
        }
        if action.risk == RiskLevel::Safe {
            return UndoOutcome::default();
        }
        return irreversible(action, language, code, &format!("items: {}", run.item_ids.join(", ")));
    }
    if let Some(undo) = &action.undo_command {
        if code != 0 {
            return irreversible(action, language, code, "failed, so its undo step was not added");
        }
        return UndoOutcome { steps: vec![plain_undo_step(undo, run.target_user)], irreversible: String::new() };
    }
    if action.risk != RiskLevel::Safe {
        return irreversible(action, language, code, "");
    }
    UndoOutcome::default()
}

// --- undo.ps1 (undo.py) ----------------------------------------------------------

const TITLE_LINE: &str = "# PortableFix undo script";
/// Scripts of the first versions name no computer.
const COMPUTER_LINE: &str = "# computer: ";
const NO_STEPS_LINE: &str = "# No reversible changes were made in this run.";
/// SHA-256 of each script by run id. HKLM: the state folder may be writable
/// without administrator rights, this key is not, and it can be read without them.
#[cfg(windows)]
const HASH_KEY: &str = r"SOFTWARE\PortableFix\UndoScripts";

/// `undo._record_sha256`: not possible without administrator rights, that script stays unverified.
fn record_sha256(run_id: &str, sha256: &str) {
    #[cfg(windows)]
    if crate::win::create_registry_key(crate::win::Hive::LocalMachine, HASH_KEY) {
        crate::win::set_registry_text(crate::win::Hive::LocalMachine, HASH_KEY, run_id, sha256);
    }
    #[cfg(not(windows))]
    let _ = (run_id, sha256);
}

/// `undo.forget_sha256`: for a run whose Backups folder was deleted.
pub fn forget_sha256(run_id: &str) {
    #[cfg(windows)]
    crate::win::set_registry_raw(crate::win::Hive::LocalMachine, HASH_KEY, run_id, None);
    #[cfg(not(windows))]
    let _ = run_id;
}

/// The script's SHA-256 when it is the one recorded as administrator when
/// that run's undo.ps1 was written. None: the file was changed or planted, or
/// the run was made without administrator rights or by an earlier version.
pub fn verified_sha256(run_id: &str, script: &[u8]) -> Option<String> {
    #[cfg(windows)]
    let recorded = crate::win::registry_text(crate::win::Hive::LocalMachine, HASH_KEY, run_id).flatten();
    #[cfg(not(windows))]
    let recorded: Option<String> = None;
    let sha256 = crate::integrity::sha256_hex(script);
    (recorded.is_some_and(|r| !run_id.is_empty() && r == sha256)).then_some(sha256)
}

pub fn undo_script_path(state_dir: &Path, run_id: &str) -> PathBuf {
    state_dir.join("Backups").join(run_id).join("undo.ps1")
}

/// `undo.read_run_script`: the text of the run's undo.ps1 on this PC and its
/// [`verified_sha256`]; None when there is none or it has nothing to undo.
/// Unlike Python a link is not followed.
pub fn read_run_script(state_dir: &Path, run_id: &str) -> Option<(String, Option<String>)> {
    if run_id.is_empty() || !run_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-') {
        return None;
    }
    let raw = read_capped_regular_file(&undo_script_path(state_dir, run_id), MAX_UNDO_SCRIPT).ok()?;
    let text = std::str::from_utf8(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&raw)).ok()?;
    let lines = splitlines(text);
    if lines.first() != Some(&TITLE_LINE)
        || lines.get(1).and_then(|l| l.strip_prefix("# run_id: ")) != Some(run_id)
        || lines.contains(&NO_STEPS_LINE)
        || lines.get(2).and_then(|l| l.strip_prefix(COMPUTER_LINE)).is_some_and(|pc| pc != crate::audit::hostname())
    {
        return None;
    }
    Some((text.to_owned(), verified_sha256(run_id, &raw)))
}

/// `undo.saved_steps_verified`: whether `steps` (newest first), read back from
/// the resume file, are those of the run's verified undo.ps1. That file lies in
/// the same folder, so its steps must not get into a recorded script unchecked.
pub fn saved_steps_verified(state_dir: &Path, run_id: &str, steps: &[String]) -> bool {
    steps.is_empty()
        || matches!(read_run_script(state_dir, run_id), Some((text, Some(_)))
            if text.replace("\r\n", "\n").contains(&step_lines(steps).join("\n")))
}

/// `undo.run_command`: the PowerShell line that runs exactly the script that
/// was reviewed - read once, and the same bytes checked and run. None: this PC
/// has no Windows PowerShell where it belongs.
pub fn run_command(path: &Path, sha256: &str) -> Option<String> {
    Some(format!(
        "{} -NoProfile -ExecutionPolicy Bypass -Command {{ {}$b = [IO.File]::ReadAllBytes({}); \
         $h = [BitConverter]::ToString((New-Object Security.Cryptography.SHA256CryptoServiceProvider).ComputeHash($b)) -replace '-'; \
         if ($h -ne '{sha256}') {{ Write-Output 'undo.ps1 changed since it was reviewed - not run.'; exit 1 }}; \
         . ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF))) }}",
        crate::exec::powershell_executable()?,
        ps_text().undo_safe_paths,
        ps_str(&path.display().to_string()),
    ))
}

/// Review3 H1: each step in its own scope and try/catch (undo.py).
fn step_lines(steps: &[String]) -> Vec<String> {
    let total = steps.len();
    let step_lines = |(i, step): (usize, &String)| {
        let number = i + 1;
        [
            format!("# undo step {number} of {total}"),
            "& { try {".into(),
            step.clone(),
            format!(
                "}} catch {{ $script:__pfUndoFailed++; Write-Output ('FAILED: undo step {number} of {total}: ' + $_.Exception.Message) }} }}"
            ),
        ]
    };
    steps.iter().enumerate().flat_map(step_lines).collect()
}

/// `undo.create_undo_script`'s text; `generated` is the ISO timestamp line.
pub fn undo_script_text(
    state_dir: &Path,
    run_id: &str,
    hostname: &str,
    generated: &str,
    steps: &[String],
    irreversible: &[String],
    hive_backups: &[PathBuf],
) -> String {
    let report = state_dir.join("Reports").join(format!("{hostname}_{run_id}.html"));
    let mut lines = vec![
        TITLE_LINE.to_owned(),
        format!("# run_id: {run_id}"),
        format!("{COMPUTER_LINE}{hostname}"),
        format!("# generated: {generated}"),
        format!("# full report: {}", report.display()),
        format!("# audit log:   {}", crate::audit::audit_log_path(state_dir, run_id).display()),
        String::new(),
    ];
    if !irreversible.is_empty() {
        lines.push("# NOT reversible - ran in this run but has no rollback available:".into());
        lines.extend(irreversible.iter().map(|i| format!("#   - {}", collapse_whitespace(i))));
        lines.push(String::new());
    }
    for folder in hive_backups {
        let where_ = folder.display().to_string().replace(['\r', '\n'], " ");
        lines.extend([
            "# FULL REGISTRY HIVE BACKUP - manual restore only, never run by this script:".to_owned(),
            format!("#   {where_}  (SOFTWARE.hiv, SYSTEM.hiv)"),
            "#   Last resort if Windows no longer starts and the restore point cannot help.".to_owned(),
            "#   Offline only (WinRE > Troubleshoot > Command Prompt; drive letters may differ there):".to_owned(),
            "#   rename <Windows>\\System32\\config\\SOFTWARE and SYSTEM (e.g. to *.old), copy SOFTWARE.hiv".to_owned(),
            "#   and SYSTEM.hiv in their place without the .hiv extension, then restart.".to_owned(),
            "#   This undoes every registry change made since the backup, not just PortableFix's.".to_owned(),
            String::new(),
        ]);
    }
    if steps.is_empty() {
        lines.push(NO_STEPS_LINE.into());
    } else {
        let restore = &ps_text().undo_restore_paths;
        lines.push(
            "# Programs and modules from the Windows and Program Files folders only, until this script ends:".into(),
        );
        lines.push(format!("{}{}", ps_text().undo_save_paths, ps_text().undo_safe_paths.trim_end()));
        lines.push(String::new());
        if steps.iter().any(|s| references_backup_dir(s)) {
            lines.push("# Secure the backup folder before importing from it:".into());
            lines.push(ps_text().harden_ps.trim_end().replace("exit 1", &format!("{restore}exit 1")));
            lines.push(String::new());
        }
        lines.push("$__pfUndoFailed = 0".into());
        lines.extend(step_lines(steps));
        let total = steps.len();
        lines.push(format!(
            "if ($__pfUndoFailed) {{ Write-Output ('Undo finished with ' + $__pfUndoFailed + ' failure(s) - see the FAILED lines above.'); {restore}exit 1 }}"
        ));
        lines.push(format!("Write-Output 'Undo finished: all {total} step(s) ran without a failure.'"));
        lines.push(format!("{restore}exit 0"));
    }
    lines.join("\n") + "\n"
}

/// `undo.create_undo_script`: Backups/<run_id>/undo.ps1, UTF-8 with BOM
/// (Windows PowerShell 5.1 reads a BOM-less script in the ANSI code page). For
/// steps of this run: [`undo_outcome`] gives none that Python calls unverified,
/// [`ops_undo_step`] refuses a state file without the hash the run printed.
pub fn create_undo_script(
    state_dir: &Path,
    run_id: &str,
    steps: &[String],
    irreversible: &[String],
    hive_backups: &[PathBuf],
) -> std::io::Result<PathBuf> {
    write_undo_script(state_dir, run_id, steps, irreversible, hive_backups, true)
}

/// [`create_undo_script`]; `verified` false: some step comes from a file that
/// could have been changed, so the script's hash is not recorded.
pub fn write_undo_script(
    state_dir: &Path,
    run_id: &str,
    steps: &[String],
    irreversible: &[String],
    hive_backups: &[PathBuf],
    verified: bool,
) -> std::io::Result<PathBuf> {
    let text = undo_script_text(
        state_dir,
        run_id,
        &crate::audit::hostname(),
        &crate::audit::utc_now_iso(),
        steps,
        irreversible,
        hive_backups,
    );
    let path = undo_script_path(state_dir, run_id);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    // Hashed from memory, never read back from the folder.
    let raw = undo_script_bytes(&text);
    replace_file(&path, &raw)?;
    if verified {
        record_sha256(run_id, &crate::integrity::sha256_hex(&raw));
    }
    Ok(path)
}

/// Beside it first: a full disk must not cost the steps already saved.
fn replace_file(path: &Path, data: &[u8]) -> std::io::Result<()> {
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".tmp");
    let tmp = PathBuf::from(tmp);
    let write = || {
        let mut file = std::fs::File::create(&tmp)?;
        file.write_all(data)?;
        file.sync_all()?;
        drop(file);
        for _ in 0..2 {
            match std::fs::rename(&tmp, path) {
                // A scanner or an editor can hold the old file open for a moment; a folder there stays.
                Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied && !path.is_dir() => {
                    std::thread::sleep(std::time::Duration::from_millis(100));
                }
                done => return done,
            }
        }
        std::fs::rename(&tmp, path)
    };
    write().inspect_err(|_| {
        let _ = std::fs::remove_file(&tmp);
    })
}

/// undo.ps1's bytes exactly as Python's `write_text(..., encoding="utf-8-sig")`
/// writes `text`: a BOM, and text mode turns every "\n" into the OS line
/// separator - CRLF on Windows (also inside a step), LF elsewhere.
pub fn undo_script_bytes(text: &str) -> Vec<u8> {
    let text = if cfg!(windows) { text.replace('\n', "\r\n") } else { text.to_owned() };
    [b"\xef\xbb\xbf".as_slice(), text.as_bytes()].concat()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn op_list() -> Vec<Op> {
        crate::ops::parse_ops(
            &crate::value::parse_yaml(
                "- reg_set: {path: 'HKCU\\Software\\Pf\\New', name: V, type: DWord, value: 1}\n\
                 - service_start_type: {name: Svc, start_type: disabled}\n\
                 - task_state: {path: '\\Pf\\T', enabled: false}\n",
            )
            .unwrap(),
        )
        .unwrap()
    }

    fn state(version: i64, extra: &str) -> Value {
        pyjson::loads(&format!(
            r#"{{"version": {version}, "action": "a", "sid": "S-1-5-21-1-2-3-1001", "user": "PC\\u", "entries": [
            {{"i": 0, "op": "reg_set", "key": "HKCU\\Software\\Pf\\New", "name": "V", "existed": false, "missing_from": "HKCU\\Software\\Pf"{extra}}},
            {{"i": 1, "op": "service_start_type", "name": "Svc", "existed": true, "start": 2, "delayed": true}},
            {{"i": 2, "op": "task_state", "path": "\\Pf\\T", "existed": true, "enabled": true}}]}}"#
        ))
        .unwrap()
    }

    #[test]
    fn prior_keys_differing_only_in_case_are_refused() {
        let prior = pyjson::loads(r#"{"Name": "a", "name": "b"}"#).unwrap();
        assert!(clean_prior(Some(&prior)).unwrap_err().0.contains("twice"));
        let fine = pyjson::loads(r#"{"Name": "a", "Value": 1}"#).unwrap();
        assert_eq!(clean_prior(Some(&fine)).unwrap().len(), 2);
    }

    #[test]
    fn only_what_create_undo_script_writes_is_shown() {
        let dir = std::env::temp_dir().join(format!("pfx-undo-check-{}", std::process::id()));
        let path = write_undo_script(&dir, "r1", &["Write-Output undo".into()], &[], &[], false).unwrap();
        let data = read_capped_regular_file(&path, MAX_UNDO_SCRIPT).unwrap();
        let text = check_undo_script(&data, "r1").unwrap();
        assert!(text.starts_with("# PortableFix undo script"));
        assert!(check_undo_script(&data, "r2").is_err(), "another run's script");
        assert!(check_undo_script(&data[3..], "r1").is_err(), "no BOM");
        let mut esc = data.clone();
        esc.extend_from_slice(b"Write-Output '\x1b]0;fake title\x07'\n");
        assert!(check_undo_script(&esc, "r1").unwrap_err().contains("U+001B"));
        for (bad, code) in [("x\rfake OK\n", "U+000D"), ("'\u{202E}gnp.exe'\n", "U+202E"), ("a\u{FEFF}b\n", "U+FEFF")] {
            let mut d = data.clone();
            d.extend_from_slice(bad.as_bytes());
            assert!(check_undo_script(&d, "r1").unwrap_err().contains(code), "{bad:?}");
        }
        let mut crlf = data.clone();
        crlf.extend_from_slice(b"Write-Output ok\r\n");
        assert!(check_undo_script(&crlf, "r1").is_ok(), "CRLF is what Python writes on Windows");
        assert!(check_undo_script(b"\xef\xbb\xbf# PortableFix undo script\n# run_id: r1\n\xff", "r1").is_err());
        assert!(read_capped_regular_file(&path, 10).unwrap_err().contains("more than"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn version_2_writes_to_the_named_hive_and_removes_created_keys() {
        let script = ops_undo_script("a", &op_list(), &state(2, ""), Some("C:\\s.json")).unwrap();
        assert!(script.starts_with("# a: restores the state captured just before it ran (C:\\s.json)\n& {"));
        assert!(
            script.contains("sc.exe')\" config 'Svc' start= delayed-auto")
                || script.contains("config 'Svc' start= delayed-auto")
        );
        assert!(script.contains("Enable-ScheduledTask -TaskPath '\\Pf\\' -TaskName 'T'"));
        assert!(script.contains("Registry::HKEY_USERS\\S-1-5-21-1-2-3-1001\\Software\\Pf\\New"));
        let new = script.find("Removed key HKCU\\Software\\Pf\\New").unwrap();
        let parent = script.find("Removed key HKCU\\Software\\Pf (").unwrap();
        assert!(new < parent, "deepest first");
        assert!(script.contains("pfHivesOpen 'S-1-5-21-1-2-3-1001' @('S-1-5-21-1-2-3-1001')"));
    }

    #[test]
    fn version_1_keeps_the_same_user_check() {
        let script = ops_undo_script("a", &op_list(), &state(1, ""), None).unwrap();
        assert!(script.contains("$pfSame = ([string]([Security.Principal.WindowsIdentity]::GetCurrent().User.Value) -eq 'S-1-5-21-1-2-3-1001')"));
        assert!(script.contains("Registry::HKEY_CURRENT_USER\\Software\\Pf\\New"));
    }

    #[test]
    fn a_state_that_does_not_match_the_catalog_is_refused() {
        let wrong_action = ops_undo_script("b", &op_list(), &state(2, ""), None).unwrap_err();
        assert_eq!(wrong_action.0, "state file belongs to 'a', not 'b'");
        let bad_from = ops_undo_script("a", &op_list(), &state(2, "").clone(), None);
        assert!(bad_from.is_ok());
        let mut s = state(2, "");
        if let Value::Map(e) = &mut s {
            e[0].1 = Value::Int(3);
        }
        assert_eq!(ops_undo_script("a", &op_list(), &s, None).unwrap_err().0, "unknown state file format");
        let tampered = pyjson::loads(
            &pyjson::dumps(&state(2, ""), false)
                .replace("\"key\": \"HKCU\\\\Software\\\\Pf\\\\New\"", "\"key\": \"HKLM\\\\X\""),
        )
        .unwrap();
        assert_eq!(ops_undo_script("a", &op_list(), &tampered, None).unwrap_err().0, "entry 0 is for another value");
    }

    #[test]
    fn restored_values_are_validated_by_type() {
        assert_eq!(restored_value("DWord", Some(&Value::Int(-1))).unwrap(), RegValue::Int(4294967295));
        assert_eq!(restored_value("DWord", Some(&Value::Bool(true))).unwrap_err().0, "invalid DWord True");
        assert_eq!(restored_value("Binary", Some(&Value::Int(5))).unwrap(), RegValue::Bytes(vec![5]));
        assert_eq!(restored_value("Binary", Some(&Value::Int(300))).unwrap_err().0, "invalid Binary [300]");
        assert_eq!(
            restored_value("MultiString", Some(&Value::Str("x".into()))).unwrap(),
            RegValue::Multi(vec!["x".into()])
        );
        assert_eq!(show("MultiString", &RegValue::Multi(vec!["ž\"".into()])), "[\"ž\\\"\"] (MultiString)");
    }

    #[test]
    fn item_steps_carry_only_selected_validated_records() {
        let payloads = vec![pyjson::loads(
            r#"{"undo": [{"id": "A", "prior": {"src": "user", "n": 5, "big": 18446744073709551615, "on": true, "x": null}}, {"id": "B"}, {"id": "A"}, {"id": "C", "prior": {"bad-key": 1}}, {"id": "Z"}]}"#,
        )
        .unwrap()];
        let records = undo_records(&payloads, &["A".into(), "B".into(), "C".into()]);
        assert_eq!(records.iter().map(|(i, _)| i.as_str()).collect::<Vec<_>>(), ["A", "B"]);
        let step = item_undo_step("act", "Restore-It", "A", &records[0].1, "").unwrap();
        assert_eq!(
            step,
            "# act: item A\n& { $ErrorActionPreference = 'Stop'; $__pfItem = 'A'; $__pfPrior = @{ src = 'user'; n = 5; big = ([decimal]'18446744073709551615'); on = $true; x = $null }; try { Restore-It } catch { $script:__pfUndoFailed++; Write-Output ('FAILED to restore ' + $__pfItem + ' (' + [string]$_.FullyQualifiedErrorId + '): ' + $_.Exception.Message) } }"
        );
    }

    #[test]
    fn undo_ps1_has_no_raw_typographic_quote() {
        // PowerShell ends a '...' literal at U+2018..U+201B too: captured values
        // holding one must reach undo.ps1 through ps_str's base64 form only.
        const QUOTES: [char; 4] = ['\u{2018}', '\u{2019}', '\u{201a}', '\u{201b}'];
        let prior = "D\u{2018}Arcy \u{2019}x\u{201a} $(throw 'no') \u{201b}";
        let op_list = crate::ops::parse_ops(
            &crate::value::parse_yaml(
                "- reg_set: {path: 'HKLM\\SOFTWARE\\Pf', name: S, type: String, value: new}\n\
                 - reg_set: {path: 'HKLM\\SOFTWARE\\Pf', name: M, type: MultiString, value: [new]}\n",
            )
            .unwrap(),
        )
        .unwrap();
        let entry = |i: usize, name: &str, kind: &str, value: Value| {
            Value::Map(
                [
                    ("i", Value::Int(i as i128)),
                    ("op", Value::Str("reg_set".into())),
                    ("key", Value::Str("HKLM\\SOFTWARE\\Pf".into())),
                    ("name", Value::Str(name.into())),
                    ("existed", Value::Bool(true)),
                    ("kind", Value::Str(kind.into())),
                    ("value", value),
                ]
                .into_iter()
                .map(|(k, v)| (Value::Str(k.into()), v))
                .collect(),
            )
        };
        let state = Value::Map(vec![
            (Value::Str("version".into()), Value::Int(2)),
            (Value::Str("action".into()), Value::Str("a1".into())),
            (Value::Str("sid".into()), Value::Str("S-1-5-21-1-2-3-1001".into())),
            (Value::Str("user".into()), Value::Str("PC\\u".into())),
            (
                Value::Str("entries".into()),
                Value::Seq(vec![
                    entry(0, "S", "String", Value::Str(prior.into())),
                    entry(
                        1,
                        "M",
                        "MultiString",
                        Value::Seq(vec![Value::Str(prior.into()), Value::Str("plain".into())]),
                    ),
                ]),
            ),
        ]);
        let item_prior = [("path".to_owned(), Value::Str(prior.into())), ("n".to_owned(), Value::Int(1))];
        let steps = [
            ops_undo_script("a1", &op_list, &state, None).unwrap(),
            item_undo_step("a2", "Restore-It", "item1", &item_prior, "").unwrap(),
        ];
        let text = undo_script_text(Path::new("C:\\S"), "R1", "PC", "T", &steps, &[], &[]);
        let bytes = String::from_utf8(undo_script_bytes(&text)).unwrap();
        assert!(bytes.contains("FromBase64String"));
        let bad: Vec<&str> = bytes.lines().filter(|l| l.contains(QUOTES)).collect();
        assert!(bad.is_empty(), "raw typographic quote in undo.ps1: {bad:?}");
    }

    #[test]
    fn undo_ps1_layout() {
        let text = undo_script_text(
            Path::new("C:\\S"),
            "R1",
            "PC",
            "T",
            &["step $env:ProgramData\\PortableFix".into()],
            &["[MODERATE] X (x) -\nexit 1".into()],
            &[],
        );
        assert!(text.contains(
            "# NOT reversible - ran in this run but has no rollback available:\n#   - [MODERATE] X (x) - exit 1\n"
        ));
        // The paths come first: the folder step already calls cmdlets.
        let at = |s: &str| text.find(s).unwrap_or_else(|| panic!("{s}"));
        assert!(at("$env:PATH = ") < at("# Secure the backup folder before importing from it:\n"));
        assert!(text.contains(
            "# undo step 1 of 1\n& { try {\nstep $env:ProgramData\\PortableFix\n} catch { $script:__pfUndoFailed++; "
        ));
        assert!(text.ends_with(
            "ran without a failure.'\n$env:PATH = $__pfOldPath; $env:PSModulePath = $__pfOldModules; \
             $env:SystemRoot, $env:windir, $env:SystemDrive, $env:ProgramData = $__pfOldEnv; exit 0\n"
        ));
        assert!(undo_script_text(Path::new("C:\\S"), "R1", "PC", "T", &[], &[], &[])
            .ends_with("# No reversible changes were made in this run.\n"));
    }

    #[test]
    fn a_state_file_changed_after_the_run_is_refused() {
        let path = std::env::temp_dir().join(format!("pfx-ops-state-{}.json", std::process::id()));
        std::fs::write(&path, "{}").unwrap();
        let payload = |hash: &str| pyjson::loads(&format!("{{\"ops_state_sha256\": \"{hash}\"}}")).unwrap();
        let hash = crate::integrity::sha256_hex(b"{}").to_uppercase();
        let step = |payloads: &[Value]| {
            ops_undo_step("a1", &op_list(), Some(&path), saved_state_sha256(payloads).as_deref()).unwrap_err().0
        };
        let changed = "was changed after the run saved it";
        assert!(!step(&[payload(&hash)]).contains(changed), "the right file gets as far as its content");
        // The first record counts: a later one may hold text read from the PC.
        assert!(step(&[payload(&"0".repeat(64)), payload(&hash)]).contains(changed));
        assert_eq!(saved_state_sha256(&[payload("x"), payload(&hash)]), None);
        assert!(step(&[]).contains("the run printed no SHA-256 of it"));
        std::fs::remove_file(&path).unwrap();
    }

    /// A full disk or a held file: what was saved before stays.
    #[test]
    fn a_failed_write_keeps_the_previous_undo_ps1() {
        let dir = std::env::temp_dir().join(format!("pfx-undo-keep-{}", std::process::id()));
        let write = |step: &str| write_undo_script(&dir, "R1", &[step.to_owned()], &[], &[], false);
        let path = write("'first'").unwrap();
        let before = std::fs::read(&path).unwrap();
        let tmp = path.with_file_name("undo.ps1.tmp");
        std::fs::create_dir(&tmp).unwrap();
        assert!(write("'second'").is_err());
        assert_eq!(std::fs::read(&path).unwrap(), before);
        std::fs::remove_dir(&tmp).unwrap();
        write("'second'").unwrap();
        assert!(std::fs::read(&path).unwrap() != before && !tmp.exists());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn undo_ps1_file_has_a_bom_and_the_os_line_separator() {
        let dir = std::env::temp_dir().join(format!("pfx-undo-{}", std::process::id()));
        let path = write_undo_script(&dir, "R1", &["a\nb".into()], &[], &[], false).unwrap();
        let raw = std::fs::read(&path).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(raw.starts_with(b"\xef\xbb\xbf"));
        let text = String::from_utf8(raw[3..].to_vec()).unwrap();
        let eol = if cfg!(windows) { "\r\n" } else { "\n" };
        assert!(text.contains(&format!("try {{{eol}a{eol}b{eol}}} catch")), "{text:?}");
        assert_eq!(text.matches('\n').count(), text.matches(eol).count());
    }
}

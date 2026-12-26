//! Declarative operations (`portablefix/ops.py`, research G10): parsing,
//! validation and the generated command / DRY-RUN preview / state check.
//! The undo step generated from the captured state file is in [`crate::undo`].
//!
//! Security: every path and name is checked against the same strict
//! character sets as Python (no wildcard, quote, `$` or backtick), and every
//! value reaches PowerShell only through [`ps_str`] or a typed literal.

use crate::pyjson::repr;
use crate::pystr::{is_control, py_len};
use crate::resources::ps_text;
use crate::value::Value;
use base64::Engine;
use serde::Serialize;

pub const STATE_VARIABLE: &str = "$__pfOpsState";
pub const STATE_VERSION: u32 = 2;
pub const DEFAULT_VALUE_NAME: &str = "(default)";
/// The generated command travels as one `-Command` argument.
pub const MAX_COMMAND_CHARS: usize = 28000;
pub(crate) const REG_TYPES: [&str; 6] = ["String", "ExpandString", "MultiString", "Binary", "DWord", "QWord"];
const START_TYPES: [(&str, u8, bool); 4] =
    [("automatic", 2, false), ("automatic_delayed", 2, true), ("manual", 3, false), ("disabled", 4, false)];
pub(crate) const SERVICES_KEY: &str = r"Registry::HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\";

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(untagged)]
pub enum RegValue {
    Int(u64),
    Str(String),
    Multi(Vec<String>),
    Bytes(Vec<u8>),
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub enum Op {
    #[serde(rename = "reg_set")]
    RegSet {
        path: String,
        name: String,
        #[serde(rename = "type")]
        reg_type: String,
        value: RegValue,
    },
    #[serde(rename = "reg_delete")]
    RegDelete { path: String, name: String },
    #[serde(rename = "service_start_type")]
    ServiceStartType { name: String, start_type: String },
    #[serde(rename = "task_state")]
    TaskState { path: String, enabled: bool },
}

impl Op {
    pub(crate) fn kind(&self) -> &'static str {
        match self {
            Op::RegSet { .. } => "reg_set",
            Op::RegDelete { .. } => "reg_delete",
            Op::ServiceStartType { .. } => "service_start_type",
            Op::TaskState { .. } => "task_state",
        }
    }

    pub(crate) fn reg_path(&self) -> Option<&str> {
        match self {
            Op::RegSet { path, .. } | Op::RegDelete { path, .. } => Some(path),
            _ => None,
        }
    }
}

// --- PowerShell literals ------------------------------------------------------

/// PowerShell's tokenizer treats these like `'`.
const PS_QUOTE_LIKE: [char; 4] = ['\u{2018}', '\u{2019}', '\u{201a}', '\u{201b}'];

/// A PowerShell expression for exactly `value`, never interpolated: a
/// single-quoted literal with `''` escaping, or base64 of the UTF-8 bytes
/// for anything a one-line single-quoted string cannot carry verbatim.
pub fn ps_str(value: &str) -> String {
    if value.chars().any(|c| is_control(c) || PS_QUOTE_LIKE.contains(&c)) {
        let encoded = base64::engine::general_purpose::STANDARD.encode(value.as_bytes());
        return format!("([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')))");
    }
    format!("'{}'", value.replace('\'', "''"))
}

pub(crate) fn ps_bool(value: bool) -> &'static str {
    if value {
        "$true"
    } else {
        "$false"
    }
}

/// The registry APIs take DWord/QWord as signed; 0xFFFFFFFF is -1.
fn signed(value: u64, bits: u32) -> i128 {
    let v = i128::from(value);
    if v >= 1i128 << (bits - 1) {
        v - (1i128 << bits)
    } else {
        v
    }
}

pub(crate) fn ps_value(reg_type: &str, value: &RegValue) -> String {
    match (reg_type, value) {
        ("DWord", RegValue::Int(v)) => format!("([int32]'{}')", signed(*v, 32)),
        ("QWord", RegValue::Int(v)) => format!("([int64]'{}')", signed(*v, 64)),
        (_, RegValue::Bytes(b)) => {
            let items: Vec<String> = b.iter().map(u8::to_string).collect();
            format!("([byte[]]@({}))", items.join(","))
        }
        (_, RegValue::Multi(m)) => {
            let items: Vec<String> = m.iter().map(|s| ps_str(s)).collect();
            format!("([string[]]@({}))", items.join(","))
        }
        (_, RegValue::Str(s)) => ps_str(s),
        (_, RegValue::Int(v)) => v.to_string(),
    }
}

// --- parsing and validation ---------------------------------------------------

fn no_control(text: &str) -> bool {
    !text.chars().any(is_control)
}

/// `[A-Za-z0-9_.{}()\-](?:[A-Za-z0-9 _.{}()\-]{0,max_mid}[A-Za-z0-9_.{}()\-])?`
fn is_name_segment(s: &str, max_mid: usize) -> bool {
    let edge = |c: char| c.is_ascii_alphanumeric() || "_.{}()-".contains(c);
    let chars: Vec<char> = s.chars().collect();
    match chars.len() {
        0 => false,
        1 => edge(chars[0]),
        n => {
            n <= max_mid + 2
                && edge(chars[0])
                && edge(chars[n - 1])
                && chars[1..n - 1].iter().all(|&c| c == ' ' || edge(c))
        }
    }
}

pub(crate) fn is_reg_path(path: &str) -> bool {
    let mut parts = path.split('\\');
    let hive_ok = matches!(parts.next(), Some("HKLM" | "HKCU" | "HKU" | "HKCR"));
    let segments: Vec<&str> = parts.collect();
    hive_ok && (1..=32).contains(&segments.len()) && segments.iter().all(|s| is_name_segment(s, 253))
}

fn is_task_path(path: &str) -> bool {
    let Some(rest) = path.strip_prefix('\\') else {
        return false;
    };
    let segments: Vec<&str> = rest.split('\\').collect();
    (1..=17).contains(&segments.len()) && segments.iter().all(|s| is_name_segment(s, 230))
}

fn is_service_name(name: &str) -> bool {
    (1..=80).contains(&name.len()) && name.chars().all(|c| c.is_ascii_alphanumeric() || "_.-".contains(c))
}

fn check_reg_path(v: &Value) -> Result<String, String> {
    match v.as_str() {
        Some(p) if is_reg_path(p) => Ok(p.to_owned()),
        _ => Err(format!(
            "invalid registry path {} (expected HKLM|HKCU|HKU|HKCR\\<key>\\..., key names of letters, digits, \
             space and _ . - {{ }} ( ) only)",
            repr(v)
        )),
    }
}

fn check_value_name(v: &Value) -> Result<String, String> {
    match v.as_str() {
        Some(n) if n == DEFAULT_VALUE_NAME || is_name_segment(n, 253) => Ok(n.to_owned()),
        _ => Err(format!(
            "invalid value name {} (letters, digits, space and _ . - {{ }} ( ) only, or '{DEFAULT_VALUE_NAME}' \
             for the key's default value)",
            repr(v)
        )),
    }
}

fn check_line(v: &Value) -> Option<String> {
    v.as_str().filter(|s| no_control(s) && py_len(s) <= 4096).map(str::to_owned)
}

fn check_reg_value(reg_type: &str, v: &Value) -> Result<RegValue, String> {
    let bad = |what: &str| format!("invalid {reg_type} value {} ({what})", repr(v));
    match reg_type {
        "DWord" | "QWord" => {
            let max: i128 = if reg_type == "DWord" { u32::MAX.into() } else { u64::MAX.into() };
            match v.as_int() {
                Some(i) if (0..=max).contains(&i) => Ok(RegValue::Int(i as u64)),
                _ => Err(bad(&format!("expected an integer 0..{max}"))),
            }
        }
        "String" | "ExpandString" => check_line(v).map(RegValue::Str).ok_or_else(|| bad("expected one line of text")),
        "MultiString" => match v {
            Value::Seq(items) if items.len() <= 256 => items
                .iter()
                .map(|s| check_line(s).ok_or(()))
                .collect::<Result<Vec<_>, _>>()
                .map(RegValue::Multi)
                .map_err(|_| bad("expected a list of one-line strings")),
            _ => Err(bad("expected a list of one-line strings")),
        },
        _ => match v {
            Value::Seq(items) if items.len() <= 4096 => items
                .iter()
                .map(|b| b.as_int().and_then(|i| u8::try_from(i).ok()).ok_or(()))
                .collect::<Result<Vec<_>, _>>()
                .map(RegValue::Bytes)
                .map_err(|_| bad("expected a list of bytes 0..255")),
            _ => Err(bad("expected a list of bytes 0..255")),
        },
    }
}

fn fields<'a>(kind: &str, spec: &'a Value, required: &[&str]) -> Result<&'a Value, String> {
    let Value::Map(entries) = spec else {
        return Err(format!("{kind} must be a mapping with {}", required.join(", ")));
    };
    let missing: Vec<&str> = required.iter().copied().filter(|f| spec.get(f).is_none()).collect();
    if !missing.is_empty() {
        return Err(format!("{kind} is missing {}", missing.join(", ")));
    }
    let mut unknown: Vec<String> = entries
        .iter()
        .filter(|(k, _)| !matches!(k, Value::Str(s) if required.contains(&s.as_str())))
        .map(|(k, _)| k.as_str().map_or_else(|| repr(k), str::to_owned))
        .collect();
    unknown.sort();
    if !unknown.is_empty() {
        return Err(format!("{kind} has unknown field(s) {}", unknown.join(", ")));
    }
    Ok(spec)
}

fn parse_op(raw: &Value) -> Result<Op, String> {
    let kinds = "reg_set, reg_delete, service_start_type, task_state";
    let (kind, spec) = match raw {
        Value::Map(entries) if entries.len() == 1 => (&entries[0].0, &entries[0].1),
        _ => return Err(format!("each op must be a mapping with exactly one of {kinds}, got {}", repr(raw))),
    };
    let field = |name: &str| spec.get(name).expect("checked by fields()");
    match kind.as_str() {
        Some("reg_set") => {
            fields("reg_set", spec, &["path", "name", "type", "value"])?;
            let reg_type = field("type")
                .as_str()
                .and_then(|t| REG_TYPES.iter().find(|r| r.to_lowercase() == t.to_lowercase()))
                .ok_or_else(|| {
                    format!("invalid registry type {} (expected one of {})", repr(field("type")), REG_TYPES.join(", "))
                })?;
            Ok(Op::RegSet {
                path: check_reg_path(field("path"))?,
                name: check_value_name(field("name"))?,
                reg_type: (*reg_type).to_owned(),
                value: check_reg_value(reg_type, field("value"))?,
            })
        }
        Some("reg_delete") => {
            fields("reg_delete", spec, &["path", "name"])?;
            Ok(Op::RegDelete { path: check_reg_path(field("path"))?, name: check_value_name(field("name"))? })
        }
        Some("service_start_type") => {
            fields("service_start_type", spec, &["name", "start_type"])?;
            let name = field("name").as_str().filter(|n| is_service_name(n)).ok_or_else(|| {
                format!("invalid service name {} (letters, digits and _ . - only)", repr(field("name")))
            })?;
            let start_type =
                field("start_type").as_str().filter(|s| START_TYPES.iter().any(|t| t.0 == *s)).ok_or_else(|| {
                    let known = START_TYPES.iter().map(|t| t.0).collect::<Vec<_>>().join(", ");
                    format!("invalid start_type {} (expected one of {known})", repr(field("start_type")))
                })?;
            Ok(Op::ServiceStartType { name: name.to_owned(), start_type: start_type.to_owned() })
        }
        Some("task_state") => {
            fields("task_state", spec, &["path", "enabled"])?;
            let path = field("path").as_str().filter(|p| is_task_path(p)).ok_or_else(|| {
                format!(
                    "invalid task path {} (expected \\Folder\\TaskName; letters, digits, space and _ . - {{ }} ( ) only)",
                    repr(field("path"))
                )
            })?;
            let Value::Bool(enabled) = field("enabled") else {
                return Err(format!("invalid enabled {} (expected true or false)", repr(field("enabled"))));
            };
            Ok(Op::TaskState { path: path.to_owned(), enabled: *enabled })
        }
        _ => Err(format!("unknown op {} (expected one of {kinds})", repr(kind))),
    }
}

pub fn parse_ops(raw: &Value) -> Result<Vec<Op>, String> {
    let Value::Seq(entries) = raw else {
        return Err("'ops' must be a non-empty list".into());
    };
    if entries.is_empty() {
        return Err("'ops' must be a non-empty list".into());
    }
    entries.iter().enumerate().map(|(i, e)| parse_op(e).map_err(|err| format!("op {}: {err}", i + 1))).collect()
}

pub fn check_message(message: Option<&Value>) -> Result<String, String> {
    match message {
        None | Some(Value::Null) => Ok(String::new()),
        Some(Value::Str(s)) if no_control(s) && py_len(s) <= 500 => Ok(s.clone()),
        Some(v) => Err(format!("invalid ops_message {} (expected one line of text)", repr(v))),
    }
}

// --- paths ----------------------------------------------------------------------

const CLASSES: &str = r"software\classes";

/// ("" or "_Classes", the rest below that hive) for a path below HKCU.
pub(crate) fn user_rest(rest: &str) -> (&'static str, &str) {
    let lower = rest.to_lowercase();
    if lower == CLASSES {
        ("_Classes", "")
    } else if lower.starts_with(&format!("{CLASSES}\\")) {
        ("_Classes", &rest[CLASSES.len() + 1..])
    } else {
        ("", rest)
    }
}

pub(crate) fn hive_name(hive: &str) -> &'static str {
    match hive {
        "HKLM" => "HKEY_LOCAL_MACHINE",
        "HKCU" => "HKEY_CURRENT_USER",
        "HKU" => "HKEY_USERS",
        _ => "HKEY_CLASSES_ROOT",
    }
}

/// The provider path expression; HKCU is built at run time on `$pfHK` / `$pfHKC`.
fn ps_path(path: &str) -> String {
    let (hive, rest) = path.split_once('\\').unwrap_or((path, ""));
    if hive != "HKCU" {
        return ps_str(&format!("Registry::{}\\{rest}", hive_name(hive)));
    }
    let (suffix, below) = user_rest(rest);
    let root = if suffix.is_empty() { "$pfHK" } else { "$pfHKC" };
    if below.is_empty() {
        root.to_owned()
    } else {
        format!("({root} + {})", ps_str(&format!("\\{below}")))
    }
}

/// Parent keys of `path`, nearest first, never the bare hive.
pub(crate) fn ancestors(path: &str) -> Vec<String> {
    let parts: Vec<&str> = path.split('\\').collect();
    (2..parts.len()).rev().map(|end| parts[..end].join("\\")).collect()
}

pub(crate) fn uses_hkcu(op_list: &[Op]) -> bool {
    op_list.iter().filter_map(Op::reg_path).any(|p| p.starts_with("HKCU\\"))
}

pub(crate) fn uses_classes(op_list: &[Op]) -> bool {
    op_list.iter().filter_map(Op::reg_path).any(|p| p.starts_with("HKCU\\") && !user_rest(&p[5..]).0.is_empty())
}

// --- generated PowerShell -------------------------------------------------------

fn ps_op(op: &Op) -> String {
    let fields: Vec<String> = match op {
        Op::RegSet { path, name, .. } | Op::RegDelete { path, name } => {
            let anc: Vec<String> =
                ancestors(path).iter().map(|a| format!("@{{ p = {}; d = {} }}", ps_path(a), ps_str(a))).collect();
            let mut f = vec![
                format!("t = '{}'", op.kind()),
                format!("d = {}", ps_str(path)),
                format!("p = {}", ps_path(path)),
                format!("n = {}", ps_str(name)),
                format!("vn = {}", ps_str(if name == DEFAULT_VALUE_NAME { "" } else { name })),
                format!("anc = @({})", anc.join(",")),
            ];
            if let Op::RegSet { reg_type, value, .. } = op {
                f.push(format!("k = '{reg_type}'"));
                f.push(format!("v = {}", ps_value(reg_type, value)));
            }
            f
        }
        Op::ServiceStartType { name, start_type } => {
            let &(_, start, delayed) = START_TYPES.iter().find(|t| t.0 == start_type).expect("validated");
            let sc = match (delayed, start) {
                (true, _) => "delayed-auto",
                (_, 2) => "auto",
                (_, 3) => "demand",
                _ => "disabled",
            };
            vec![
                "t = 'service_start_type'".into(),
                format!("n = {}", ps_str(name)),
                format!("p = {}", ps_str(&format!("{SERVICES_KEY}{name}"))),
                format!("st = {start}"),
                format!("dl = {}", ps_bool(delayed)),
                format!("sc = '{sc}'"),
            ]
        }
        Op::TaskState { path, enabled } => {
            let (folder, name) = path.rsplit_once('\\').expect("validated");
            vec![
                "t = 'task_state'".into(),
                format!("d = {}", ps_str(path)),
                format!("tp = {}", ps_str(&format!("{folder}\\"))),
                format!("tn = {}", ps_str(name)),
                format!("en = {}", ps_bool(*enabled)),
            ]
        }
    };
    format!("@{{ {} }}", fields.join("; "))
}

fn ops_list(op_list: &[Op]) -> String {
    let items: Vec<String> = op_list.iter().map(ps_op).collect();
    format!("$pfOps = @({})", items.join(", "))
}

pub(crate) const IDENTITY: &str = "[Security.Principal.WindowsIdentity]::GetCurrent()";
const NO_SID_FALLBACK: &str = r"$pfHK = 'Registry::HKEY_CURRENT_USER'; $pfHKC = $pfHK + '\Software\Classes'";
const ANNOUNCE: &str = "if ($pfSid) { Write-Output ('HKCU = registry hive of ' + $pfName + ' (' + $pfSid + ')' + \
    $(if ($pfLoadedHives.Count) { ' - not signed in, loaded from the profile for this run.' } else { '.' })) }";

/// `$pfSid` / `$pfName` / `$pfHK` / `$pfHKC`: whose hive HKCU ops use.
fn user_hive(op_list: &[Op], on_no_sid: &str, on_fail: &str, load: bool) -> Vec<String> {
    let need = if uses_classes(op_list) { "@($pfSid, ($pfSid + '_Classes'))" } else { "@($pfSid)" };
    let open_hives =
        if load { format!("pfHivesOpen $pfSid {need} $pfLoadedHives") } else { format!("pfHivesLoaded {need}") };
    let mut out = ps_text().ops_hive_funcs.clone();
    out.push(format!(
        "$pfId = $null; try {{ $pfId = {IDENTITY} }} catch {{ }}; $pfSid = $null; $pfName = ''; \
         if ($__pfUserSid) {{ $pfSid = [string]$__pfUserSid; $pfName = $pfSid; \
         try {{ $pfName = [string](New-Object Security.Principal.SecurityIdentifier($pfSid)).Translate([Security.Principal.NTAccount]).Value }} catch {{ }} }} \
         elseif ($pfId) {{ $pfSid = [string]$pfId.User.Value }}; \
         if ($pfId -and $pfSid -and ([string]$pfId.User.Value -eq $pfSid)) {{ $pfName = [string]$pfId.Name }}"
    ));
    out.push("$pfLoadedHives = New-Object System.Collections.ArrayList".into());
    out.push(format!(
        "if ($pfSid) {{ $pfHK = 'Registry::HKEY_USERS\\' + $pfSid; $pfHKC = $pfHK + '_Classes'; \
         try {{ {open_hives} }} catch {{ $pfE = $_; pfHivesClose $pfLoadedHives; {on_fail} }} }} else {{ {on_no_sid} }}"
    ));
    out
}

fn hive_fail(nothing_changed: &str) -> String {
    format!(
        "Write-Output ('The registry hive of ' + $pfName + ' (' + $pfSid + ') is not loaded and could not be loaded ' \
         + (pfErr $pfE) + '. {nothing_changed}'); exit 1"
    )
}

/// head + body; with HKCU ops the hive is opened between them and body runs
/// in try/finally, so a hive the script loaded is unloaded on every exit.
fn with_user_hive(
    op_list: &[Op],
    head: Vec<String>,
    body: Vec<String>,
    on_no_sid: &str,
    on_fail: &str,
    load: bool,
) -> String {
    if !uses_hkcu(op_list) {
        return [head, body].concat().join("; ");
    }
    let head = [head, user_hive(op_list, on_no_sid, on_fail, load)].concat();
    format!("{}; try {{ {} }} finally {{ pfHivesClose $pfLoadedHives }}", head.join("; "), body.join("; "))
}

fn capture_all(nothing_changed: &str) -> String {
    format!(
        "$pfEntries = New-Object System.Collections.ArrayList; \
         try {{ for ($i = 0; $i -lt $pfOps.Count; $i++) {{ [void]$pfEntries.Add((pfCap $pfOps[$i] $i)) }} }} \
         catch {{ Write-Output ('Could not read the current state ' + (pfErr $_) + '. {nothing_changed}'); exit 1 }}"
    )
}

fn engine() -> Vec<String> {
    ps_text().ops_engine.clone()
}

/// The action's command: capture everything, save it, then apply.
pub fn apply_script(action_id: &str, op_list: &[Op], message: &str) -> String {
    let hkcu = uses_hkcu(op_list);
    let mut head = vec![format!(
        "if (-not {STATE_VARIABLE}) {{ Write-Output 'No state file was given, so the previous values could not be \
         recorded for undo. Nothing was changed.'; exit 1 }}"
    )];
    head.extend(engine());
    head.extend(ps_text().ops_apply.iter().cloned());
    let mut body = Vec::new();
    if hkcu {
        body.push(ANNOUNCE.to_owned());
    }
    body.push(ops_list(op_list));
    body.push(capture_all("Nothing was changed."));
    let who = if hkcu { "$pfName; sid = $pfSid; hive = $pfHK" } else { "$null; sid = $null; hive = $null" };
    let sv = STATE_VARIABLE;
    body.push(format!(
        "try {{ Remove-TypeData -TypeName System.Array -EA SilentlyContinue; \
         [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName({sv})); \
         $pfJson = ConvertTo-Json -Depth 6 -InputObject ([ordered]@{{ version = {STATE_VERSION}; action = {}; \
         user = {who}; entries = @($pfEntries) }}); \
         [IO.File]::WriteAllText({sv}, $pfJson, (New-Object Text.UTF8Encoding($false))) }} \
         catch {{ Write-Output ('Could not save the previous state to ' + {sv} + ' ' + (pfErr $_) + '. Nothing was changed.'); exit 1 }}",
        ps_str(action_id)
    ));
    // The Python app compares this hash with the file it reads back; pfx only strips the line.
    body.push(
        "Write-Output ('PFJSON:' + (ConvertTo-Json -Compress -InputObject @{ ops_state_sha256 = \
         ([BitConverter]::ToString((New-Object Security.Cryptography.SHA256CryptoServiceProvider).ComputeHash(\
         (New-Object Text.UTF8Encoding($false)).GetBytes($pfJson))) -replace '-') }))"
            .to_owned(),
    );
    body.push(format!(
        "for ($i = 0; $i -lt $pfOps.Count; $i++) {{ $o = $pfOps[$i]; $e = $null; $pl = $null; \
         try {{ $e = pfCap $o $i; $pl = pfPlan $o $e; if ($null -ne $pl) {{ pfApply $o $e }} }} \
         catch {{ Write-Output ('FAILED: ' + (pfWhat $o) + ' ' + (pfErr $_)); \
         Write-Output ('The previous state is saved in ' + {sv} + ' - undo.ps1 restores what was changed so far.'); exit 1 }}; \
         if ($null -eq $pl) {{ Write-Output (pfSkip $o $e); continue }}; \
         $created = ''; if (($o.t -eq 'reg_set') -and $e.missing_from) {{ $created = ' (created key ' + $e.missing_from + ')' }}; \
         Write-Output ((pfWhat $o) + ': ' + $pl[0] + ' -> ' + $pl[1] + $created) }}"
    ));
    if !message.is_empty() {
        body.push(format!("Write-Output {}", ps_str(message)));
    }
    body.push(format!("Write-Output ('Previous state saved to ' + {sv} + ' - undo.ps1 restores exactly this state.')"));
    let no_sid = "Write-Output 'Could not identify the user PortableFix runs as - HKCU values could not be tied to a \
                  user. Nothing was changed.'; exit 1";
    with_user_hive(op_list, head, body, no_sid, &hive_fail("Nothing was changed."), true)
}

/// (command, preview_command) for the loader.
pub fn build(action_id: &str, op_list: &[Op], message: &str) -> Result<(String, String), String> {
    let command = apply_script(action_id, op_list, message);
    if py_len(&command) > MAX_COMMAND_CHARS {
        return Err(format!(
            "{} ops make a {}-character command (at most {MAX_COMMAND_CHARS}) - split them into several actions",
            op_list.len(),
            py_len(&command)
        ));
    }
    Ok((command, preview_script(op_list)))
}

/// The DRY-RUN preview: the same capture, printed, nothing written.
pub fn preview_script(op_list: &[Op]) -> String {
    let mut body = Vec::new();
    if uses_hkcu(op_list) {
        body.push(ANNOUNCE.to_owned());
    }
    body.push(ops_list(op_list));
    body.push(capture_all("Nothing would be changed."));
    body.push(
        "for ($i = 0; $i -lt $pfOps.Count; $i++) { $o = $pfOps[$i]; $e = $pfEntries[$i]; $pl = pfPlan $o $e; \
         if ($null -eq $pl) { Write-Output ('Would skip: ' + (pfSkip $o $e)); continue }; \
         $created = ''; if (($o.t -eq 'reg_set') -and $e.missing_from) { $created = ' (would create key ' + $e.missing_from + ')' }; \
         Write-Output ('Would change ' + (pfWhat $o) + ' from ' + $pl[0] + ' to ' + $pl[1] + $created) }"
            .into(),
    );
    body.push(
        "Write-Output 'The current values would be saved first, so undo.ps1 could restore exactly this state.'".into(),
    );
    let on_fail =
        "Write-Output ('Could not read the registry hive of ' + $pfName + ' (' + $pfSid + '): ' + (pfErr $pfE) + \
                   '. Nothing would be changed; the real run loads it.'); exit 1";
    with_user_hive(op_list, engine(), body, NO_SID_FALLBACK, on_fail, false)
}

/// The generated "already applied?" check (research G09).
pub fn check_script(op_list: &[Op]) -> String {
    let body = vec![
        ops_list(op_list),
        "$pfEntries = New-Object System.Collections.ArrayList; \
         try { for ($i = 0; $i -lt $pfOps.Count; $i++) { [void]$pfEntries.Add((pfCap $pfOps[$i] $i)) } } \
         catch { Write-Output ('Could not read the current state ' + (pfErr $_)); Write-Output 'UNKNOWN'; exit 0 }"
            .into(),
        "$pfTodo = 0; for ($i = 0; $i -lt $pfOps.Count; $i++) { if ($null -ne (pfPlan $pfOps[$i] $pfEntries[$i])) { $pfTodo++ } }; \
         if ($pfTodo -eq 0) { Write-Output 'APPLIED' } else { Write-Output 'NOT_APPLIED' }"
            .into(),
    ];
    let on_fail = "Write-Output ('Could not read the registry hive of ' + $pfSid + ' ' + (pfErr $pfE)); Write-Output 'UNKNOWN'; exit 0";
    with_user_hive(op_list, engine(), body, NO_SID_FALLBACK, on_fail, false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::value::parse_yaml;

    fn ops(yaml: &str) -> Result<Vec<Op>, String> {
        parse_ops(&parse_yaml(yaml).unwrap())
    }

    #[test]
    fn ps_str_never_lets_a_quote_end_the_literal() {
        assert_eq!(ps_str("it's"), "'it''s'");
        assert_eq!(ps_str("$env:x `n"), "'$env:x `n'");
        // Typographic quotes end a PowerShell string too: base64 instead.
        assert!(ps_str("D\u{2019}Arcy").starts_with("([Text.Encoding]::UTF8.GetString("));
        assert!(ps_str("a\nb").contains("FromBase64String('YQpi')"));
        assert!(ps_str("\x7f").contains("FromBase64String"));
    }

    #[test]
    fn registry_paths_reject_wildcards_quotes_and_odd_hives() {
        for bad in [
            "HKLM\\SOFTWARE\\*",
            "HKLM\\a'b",
            "HKLM\\$x",
            "HKLM\\a`b",
            "HKLM\\",
            "HKLM",
            "HKXX\\A",
            "HKLM\\A\\\\B",
            "HKLM\\ A",
            "HKLM\\A\n",
            "HKLM\\A[1]",
        ] {
            assert!(!is_reg_path(bad), "{bad:?} accepted");
        }
        assert!(is_reg_path("HKCU\\Software\\{GUID}\\Windows NT\\x.y-z_(1)"));
        assert!(!is_reg_path(&format!("HKLM{}", "\\A".repeat(33))));
        assert!(is_reg_path(&format!("HKLM\\{}", "a".repeat(255))));
        assert!(!is_reg_path(&format!("HKLM\\{}", "a".repeat(256))));
    }

    #[test]
    fn op_validation_matches_python_rules() {
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: dword, value: 4294967295}").is_ok());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: DWord, value: 4294967296}").is_err());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: DWord, value: true}").is_err());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: Binary, value: [0, 256]}").is_err());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: String, value: \"a\\nb\"}").is_err());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: Link, value: x}").is_err());
        assert!(ops("- reg_set: {path: 'HKLM\\X', name: V, type: String, value: x, extra: 1}").is_err());
        assert!(ops("- reg_delete: {path: 'HKLM\\X'}").is_err());
        assert!(ops("- service_start_type: {name: 'a b', start_type: manual}").is_err());
        assert!(ops("- service_start_type: {name: ab, start_type: boot}").is_err());
        assert!(ops("- task_state: {path: 'NoSlash', enabled: true}").is_err());
        assert!(ops("- task_state: {path: '\\A\\B', enabled: 'false'}").is_err());
        assert!(ops("- reg_set: {}\n  reg_delete: {}").is_err());
        assert!(ops("[]").is_err());
    }

    #[test]
    fn dword_and_qword_are_written_signed() {
        assert_eq!(ps_value("DWord", &RegValue::Int(0xFFFF_FFFF)), "([int32]'-1')");
        assert_eq!(ps_value("DWord", &RegValue::Int(5)), "([int32]'5')");
        assert_eq!(ps_value("QWord", &RegValue::Int(u64::MAX)), "([int64]'-1')");
    }

    #[test]
    fn hkcu_classes_maps_to_the_classes_hive() {
        assert_eq!(ps_path(r"HKCU\Software\Classes"), "$pfHKC");
        assert_eq!(ps_path(r"HKCU\Software\Classes\x"), r"($pfHKC + '\x')");
        assert_eq!(ps_path(r"HKCU\Software\X"), r"($pfHK + '\Software\X')");
        assert_eq!(ps_path(r"HKLM\Software\X"), r"'Registry::HKEY_LOCAL_MACHINE\Software\X'");
        assert_eq!(ancestors(r"HKLM\A\B\C"), [r"HKLM\A\B", r"HKLM\A"]);
    }
}

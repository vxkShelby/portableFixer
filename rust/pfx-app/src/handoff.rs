//! `portablefix/handoff.py`: one ZIP with everything about a single run - its
//! report, audit log, undo script, scanner logs and, on request, Windows' own
//! diagnostic reports. Without the Qt thread around it.
//!
//! Only files of that run go in: never the settings, another run's logs, or
//! anything that resolves outside the state folder. With [`Options::redact`]
//! PortableFix's own files are masked for the client (undo.ps1 is then for
//! reading only); the Windows reports are not, and the README says so.

use crate::json;
use crate::preflight::built_in_argv;
use crate::report::html::render_report_html;
use base64::engine::{general_purpose::STANDARD, Engine};
use pfx_core::exec::{run_bounded, CancelHandle, RunError, MAX_CAPTURED_BYTES};
use pfx_core::integrity::sha256_hex;
use pfx_core::ops::ps_str;
use pfx_core::plan::win_join;
use pfx_core::ps_helpers::helpers_for;
use pfx_core::pyjson::{dumps_indented_unicode, repr};
use pfx_core::pystr::strip;
use pfx_core::redaction::{self, redact_data, redact_text};
use pfx_core::value::Value;
use pfx_core::{audit, temp};
use std::fs::{self, File};
use std::hash::{BuildHasher, RandomState};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, DateTime, ZipWriter};

const REPORT_HTML: &str = "report.html";
const REPORT_JSON: &str = "report.json";
const AUDIT_LOG: &str = "audit_log.jsonl";
const UNDO: &str = "undo.ps1";
const README: &str = "README.txt";
const SCANNERS_DIR: &str = "scanners";
const DIAG_DIR: &str = "diagnostics";
pub const MAX_SCANNER_LOG_BYTES: u64 = 10 * 1024 * 1024;
/// A bigger report is left out rather than bloating the package.
const MAX_DIAG_FILE_BYTES: u64 = 200 * 1024 * 1024;

const README_TEXT: &str = r#"PortableFix - balík pre klienta / client package
=================================================

Počítač / Computer: {hostname}
Beh / Run ID:       {run_id}

SLOVENSKY
---------
Tento balík obsahuje záznam o servisnom zásahu nástrojom PortableFix na
vyššie uvedenom počítači.

  report.html      Prehľadný report - otvorte v prehliadači. Obsahuje
                   zoznam vykonaných akcií, ich výsledok a stav systému
                   pred a po zásahu.
  report.json      Ten istý report v strojovo čitateľnej podobe (pre
                   archiváciu alebo ďalšie spracovanie).
  audit_log.jsonl  Podrobný auditný záznam - každý príkaz, jeho výstup,
                   návratový kód a potvrdenia technika, v poradí vykonania.
  undo.ps1         (len ak bol vytvorený) Skript, ktorý vráti vratné
                   zmeny z tohto behu.
  diagnostics/     (len ak ho technik pribalil) Vstavané reporty Windows
                   o stave počítača - obsahujú osobné údaje, pozri
                   diagnostics/README.txt.
  scanners/        (len ak bežal skener z M24) Pôvodné logy skenerov
                   (AdwCleaner, Microsoft Safety Scanner, KVRT).

Ako bezpečne použiť undo.ps1:
  1. Spúšťajte ho IBA na tom istom počítači ({hostname}) - na inom PC
     môže napáchať škodu.
  2. Najprv si ho otvorte v Poznámkovom bloku a skontrolujte obsah.
     Časť "NOT reversible" vypisuje zmeny, ktoré vrátiť nejde.
  3. Spustite ho v PowerShelli ako správca:
       powershell -ExecutionPolicy Bypass -File .\undo.ps1
  4. Vracia len zmeny z tohto jedného behu. Ak sa odvtedy robili ďalšie
     zásahy, poraďte sa najskôr s technikom.
  5. Ak si nie ste istí, nespúšťajte ho - kontaktujte technika.

ENGLISH
-------
This package records a service visit made with PortableFix on the
computer named above.

  report.html      Human-readable report - open it in a web browser. Lists
                   the actions that ran, their results and the system state
                   before and after.
  report.json      The same report in machine-readable form (for archiving
                   or further processing).
  audit_log.jsonl  Detailed audit trail - every command, its output, exit
                   code and the technician's confirmations, in order.
  undo.ps1         (only if one was created) Script that reverts the
                   reversible changes made in this run.
  diagnostics/     (only if the technician included it) Windows' built-in
                   reports on the state of the PC - they contain personal
                   data, see diagnostics/README.txt.
  scanners/        (only if an M24 scanner ran) The scanners' raw logs
                   (AdwCleaner, Microsoft Safety Scanner, KVRT).

How to use undo.ps1 safely:
  1. Run it ONLY on the same computer ({hostname}) - on another PC it
     can do damage.
  2. Open it in Notepad first and review it. The "NOT reversible"
     section lists changes that cannot be rolled back.
  3. Run it from PowerShell as Administrator:
       powershell -ExecutionPolicy Bypass -File .\undo.ps1
  4. It only reverts changes from this one run. If more work was done on
     the PC since, ask the technician first.
  5. If in doubt, do not run it - contact the technician.
"#;

const REDACTED_README_NOTE: &str = r#"
REDIGOVANÉ PRE KLIENTA / REDACTED FOR THE CLIENT
------------------------------------------------
V súboroch report.html, report.json, audit_log.jsonl a v logoch skenerov sú mená používateľov
v cestách, IP a MAC adresy, sériové čísla, časti licenčných kľúčov a názvy
Wi-Fi sietí nahradené značkami ako <user>, <ip> alebo <serial>, názov
počítača značkou <pc>. Údaje, ktoré technik zadal (technik, klient,
poznámka), zostali. V undo.ps1 sú rovnaké údaje a SID účtov skryté aj
v príkazoch, preto je táto kópia len na čítanie a nespustí sa. Postup
vyššie platí pre pôvodný undo.ps1, ktorý má technik.
Vstavané reporty Windows v priečinku diagnostics/ (ak je pribalený)
redigované nie sú.

In report.html, report.json, audit_log.jsonl and the scanner logs, user names in paths, IP
and MAC addresses, serial numbers, product-key fragments and Wi-Fi network
names are replaced by markers such as <user>, <ip> or <serial>, and the
computer name by <pc>. What the technician entered (technician, client,
note) stays. In undo.ps1 the same data and account SIDs are masked in the
commands too, so this copy is for reading only and does not run. The steps
above are for the original undo.ps1, which the technician has.
Windows' built-in reports in the diagnostics/ folder (if included) are not
redacted.
"#;

/// The first line of a masked undo.ps1.
const UNDO_COPY_STOP: &str = "throw 'This copy is for reading only: names and account SIDs in it are masked. The technician has the original undo.ps1.'";

/// Added when a scanner log or undo.ps1 could not be read as text, and so not masked.
const LEFT_OUT_README_NOTE: &str = r#"
Vynechané súbory / Files left out:
{files}
Tieto súbory nie sú čitateľný text, preto v nich nebolo možné skryť
mená. Pôvodné súbory má technik.
These files are not readable text, so names in them could not be
masked. The technician has the originals.
"#;

/// In a report's argv: the path of the file it writes itself.
const OUT: &str = "{out}";
/// Critical and Error events of the last 7 days, by numeric level: the same on
/// every Windows display language.
const EVENT_QUERY: &str = "/q:*[System[(Level=1 or Level=2) and TimeCreated[timediff(@SystemTime) <= 604800000]]]";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Requires {
    Battery,
    Winget,
}

#[derive(Debug, Clone, Copy)]
pub struct DiagnosticSpec {
    /// File name inside diagnostics/.
    pub arcname: &'static str,
    pub argv: &'static [&'static str],
    pub timeout_sec: u64,
    /// The command prints the report (kept as raw bytes); else it writes [`OUT`].
    pub stdout_report: bool,
    pub sk: &'static str,
    pub en: &'static str,
    pub requires: Option<Requires>,
}

/// Quick and most useful first, msinfo32 (a minute or more) last.
pub const DIAGNOSTIC_REPORTS: [DiagnosticSpec; 9] = [
    DiagnosticSpec {
        arcname: "systeminfo.csv",
        argv: &["systeminfo", "/fo", "csv"],
        timeout_sec: 120,
        stdout_report: true,
        sk: "systeminfo – verzia Windows, hardvér, hotfixy, sieťové karty, doména, registrovaný vlastník.",
        en: "systeminfo - Windows version, hardware, hotfixes, network cards, domain, registered owner.",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "ipconfig.txt",
        argv: &["ipconfig", "/all"],
        timeout_sec: 60,
        stdout_report: true,
        sk: "ipconfig /all – IP adresy, MAC adresy, DNS servery, DHCP, názov počítača.",
        en: "ipconfig /all - IP and MAC addresses, DNS servers, DHCP, computer name.",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "driverquery.csv",
        argv: &["driverquery", "/v", "/fo", "csv"],
        timeout_sec: 120,
        stdout_report: true,
        sk: "driverquery /v – nainštalované ovládače, ich stav a cesty k súborom.",
        en: "driverquery /v - installed drivers, their state and file paths.",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "System-errors-7d.evtx",
        argv: &["wevtutil", "epl", "System", OUT, EVENT_QUERY, "/ow:true"],
        timeout_sec: 180,
        stdout_report: false,
        sk: "Kritické udalosti a chyby z denníka System za posledných 7 dní (otvorte v Zobrazovači udalostí).",
        en: "Critical and error events from the System log, last 7 days (open in Event Viewer).",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "Application-errors-7d.evtx",
        argv: &["wevtutil", "epl", "Application", OUT, EVENT_QUERY, "/ow:true"],
        timeout_sec: 180,
        stdout_report: false,
        sk: "Kritické udalosti a chyby z denníka Application za posledných 7 dní – môžu obsahovať názvy súborov a používateľov.",
        en: "Critical and error events from the Application log, last 7 days - may contain file and user names.",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "battery-report.html",
        argv: &["powercfg", "/batteryreport", "/output", OUT],
        timeout_sec: 120,
        stdout_report: false,
        sk: "powercfg /batteryreport – kapacita a opotrebenie batérie, história nabíjania (len notebooky).",
        en: "powercfg /batteryreport - battery capacity and wear, charge history (laptops only).",
        requires: Some(Requires::Battery),
    },
    DiagnosticSpec {
        arcname: "winget-export.json",
        argv: &["winget", "export", "-o", OUT, "--include-versions", "--accept-source-agreements"],
        timeout_sec: 180,
        stdout_report: false,
        sk: "winget export – zoznam aplikácií, ktoré pozná winget/Store, aj s verziami.",
        en: "winget export - list of installed applications known to winget/Store, with versions.",
        requires: Some(Requires::Winget),
    },
    DiagnosticSpec {
        arcname: "dxdiag.txt",
        argv: &["dxdiag", "/t", OUT],
        timeout_sec: 180,
        stdout_report: false,
        sk: "dxdiag /t – grafika, zvuk, monitory, ovládače DirectX.",
        en: "dxdiag /t - graphics, sound, displays, DirectX drivers.",
        requires: None,
    },
    DiagnosticSpec {
        arcname: "msinfo32.nfo",
        argv: &["msinfo32", "/nfo", OUT, "/categories", "+all-loadedmodules"],
        timeout_sec: 300,
        stdout_report: false,
        sk: "msinfo32 /nfo – úplné Systémové informácie (otvorte v msinfo32): hardvér, ovládače, služby, spustené programy, premenné prostredia.",
        en: "msinfo32 /nfo - full System Information (open in msinfo32): hardware, drivers, services, running programs, environment variables.",
        requires: None,
    },
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Status {
    Ok,
    Skipped,
    Failed,
    Timeout,
}

#[derive(Debug, Clone)]
pub struct DiagnosticResult {
    pub arcname: &'static str,
    pub status: Status,
    /// Short and language-neutral: "exit 5", "300 s", "no battery".
    pub detail: String,
}

#[derive(Debug)]
pub enum HandoffError {
    /// An unsafe computer name or run id, or a run without files.
    Refused(String),
    Io(io::Error),
    /// Cancelled while the diagnostics ran; no package was written.
    Cancelled,
}

impl From<io::Error> for HandoffError {
    fn from(error: io::Error) -> Self {
        HandoffError::Io(error)
    }
}

/// The names of this PC and of the people who use it, to be masked.
#[derive(Debug, Clone, Default)]
pub struct LocalNames {
    pub hosts: Vec<String>,
    pub people: Vec<String>,
}

impl LocalNames {
    /// `local_hostnames`, `local_profile_names` and `local_account_names`.
    /// Refuses when the accounts cannot be read: Python then masks less and
    /// tells nobody.
    pub fn read() -> io::Result<LocalNames> {
        let mut people = redaction::local_profile_names(None);
        people.extend(redaction::local_account_names().ok_or_else(|| {
            io::Error::other("the account names of this PC could not be read, so they could not be masked")
        })?);
        Ok(LocalNames { hosts: redaction::local_hostnames(), people })
    }
}

#[derive(Clone, Copy, Default)]
pub struct Options<'a> {
    /// The Windows reports to add ([`DIAGNOSTIC_REPORTS`]: minutes); empty: none.
    pub diagnostics: &'a [DiagnosticSpec],
    /// Whether the run was a DRY-RUN (said in diagnostics/README.txt).
    pub dry_run: bool,
    /// "Redact for the client": the names to mask.
    pub redact: Option<&'a LocalNames>,
}

/// (index from 1, total, report file name).
pub type Progress<'a> = &'a mut dyn FnMut(usize, usize, &str);

// --- Which files ------------------------------------------------------------------

/// A redacted package goes to the client: no computer name in its file name.
pub fn default_package_name(hostname: &str, run_id: &str, redact: bool) -> String {
    format!("PortableFix_{}_{run_id}.zip", if redact { "pc" } else { hostname })
}

/// `_check_name`: refuses what could name another folder.
fn check_name(value: &str, what: &str) -> Result<(), HandoffError> {
    let unsafe_char = |c: char| r#"\/:*?"<>|"#.contains(c) || c < ' ';
    if value.is_empty()
        || value == "."
        || value.contains("..")
        || value.contains(unsafe_char)
        || value != strip(value)
        || value.chars().count() > 200
    {
        return Err(HandoffError::Refused(format!("unsafe {what}: {value:?}")));
    }
    Ok(())
}

/// `_inside`: the resolved regular file, None for a link, anything else, or
/// a file outside `root`.
fn inside(path: &Path, root: &Path) -> Option<PathBuf> {
    if !fs::symlink_metadata(path).ok()?.is_file() {
        return None;
    }
    temp::resolve(path).filter(|resolved| resolved.starts_with(root))
}

/// The raw scanner logs, `scanners/<job>/logs/*` - never the tools' own data
/// folders - as (name in the package, path).
fn scanner_logs(scanners: &Path) -> Vec<(String, PathBuf)> {
    let list = |dir: &Path| -> Vec<(String, PathBuf)> {
        let entries = fs::read_dir(dir).into_iter().flatten().flatten();
        let mut found: Vec<_> = entries.map(|e| (e.file_name().to_string_lossy().into_owned(), e.path())).collect();
        found.sort_by_cached_key(|(name, _)| name.to_lowercase());
        found
    };
    if !fs::symlink_metadata(scanners).is_ok_and(|m| m.is_dir()) {
        return Vec::new();
    }
    let mut logs = Vec::new();
    for (job, dir) in list(scanners) {
        for (name, path) in list(&dir.join("logs")) {
            if fs::metadata(&path).is_ok_and(|m| m.len() <= MAX_SCANNER_LOG_BYTES) {
                logs.push((format!("{SCANNERS_DIR}/{job}/{name}"), path));
            }
        }
    }
    logs
}

/// (name in the package, resolved file) of every file of the run that exists
/// and is safe to include.
pub fn package_sources(state_dir: &Path, hostname: &str, run_id: &str) -> Result<Vec<(String, PathBuf)>, HandoffError> {
    check_name(hostname, "hostname")?;
    check_name(run_id, "run_id")?;
    let root = temp::resolve(state_dir).ok_or_else(|| io::Error::from(io::ErrorKind::NotFound))?;
    let reports = root.join("Reports");
    let backups = root.join("Backups").join(run_id);
    let mut candidates = vec![
        (REPORT_HTML.to_owned(), reports.join(format!("{hostname}_{run_id}.html"))),
        (REPORT_JSON.to_owned(), reports.join(format!("{hostname}_{run_id}.json"))),
        (AUDIT_LOG.to_owned(), audit::audit_log_path(&root, run_id)),
        (UNDO.to_owned(), backups.join("undo.ps1")),
    ];
    candidates.extend(scanner_logs(&backups.join(SCANNERS_DIR)));
    // An action the window ran through `pfx engine` has a run id of its own.
    let log = inside(&audit::audit_log_path(&root, run_id), &root).and_then(|path| fs::read(path).ok());
    let mut seen = Vec::new();
    for entry in audit_entries(&log.unwrap_or_default()).iter().flatten() {
        // The log lies on the stick: only a plain folder name. A run of pfx itself names its own id.
        let Some(run) = entry.get("engine_run").and_then(Value::as_str) else { continue };
        if run == run_id || check_name(run, "run_id").is_err() || seen.iter().any(|s| s == run) {
            continue;
        }
        seen.push(run.to_owned());
        let logs = scanner_logs(&root.join("Backups").join(run).join(SCANNERS_DIR));
        let named = |name: String| name.replacen(SCANNERS_DIR, &format!("{SCANNERS_DIR}/{run}"), 1);
        candidates.extend(logs.into_iter().map(|(name, path)| (named(name), path)));
    }
    Ok(candidates.into_iter().filter_map(|(name, path)| Some((name, inside(&path, &root)?))).collect())
}

// --- Redaction --------------------------------------------------------------------

/// Python's `str(value)`.
fn py_str(value: &Value) -> String {
    value.as_str().map_or_else(|| repr(value), str::to_owned)
}

fn refs(items: &[String]) -> Vec<&str> {
    items.iter().map(String::as_str).collect()
}

fn field_mut<'a>(value: &'a mut Value, key: &str) -> Option<&'a mut Value> {
    let Value::Map(entries) = value else { return None };
    entries.iter_mut().find(|(k, _)| k.as_str() == Some(key)).map(|(_, v)| v)
}

/// `dict[key] = value`.
fn set_field(data: &mut Value, key: &str, value: Value) {
    match field_mut(data, key) {
        Some(field) => *field = value,
        None => {
            if let Value::Map(entries) = data {
                entries.push((Value::Str(key.to_owned()), value));
            }
        }
    }
}

/// `str(...)` of every value of a mapping.
fn values(value: Option<&Value>) -> Vec<String> {
    match value {
        Some(Value::Map(entries)) => entries.iter().map(|(_, v)| py_str(v)).collect(),
        _ => Vec::new(),
    }
}

/// `report.rehash_device_ids`: a device id is the hash of a serial number;
/// hashed again per run, it matches no serial and no other package.
fn rehash_device_ids(metrics: Option<&mut Value>, run_id: Option<&Value>) {
    let Some(Value::Seq(metrics)) = metrics else { return };
    let run_id = run_id.map(py_str).unwrap_or_default();
    for metric in metrics {
        if let Some(Value::Str(device)) = field_mut(metric, "device") {
            *device = sha256_hex(format!("client:{run_id}:{device}").as_bytes())[..16].to_owned();
        }
    }
}

/// `report.redact_report_data`; `people` is Python's `mask`, `hosts` its
/// `local_hostnames()`.
pub fn redact_report_data(data: &Value, people: &[String], hosts: &[String]) -> Value {
    let mut data = data.clone();
    let mut keep = values(data.get("job"));
    let mut hosts = hosts.to_vec();
    hosts.extend(data.get("hostname").filter(|v| v.is_truthy()).map(py_str));
    let mut people = people.to_vec();
    if let Some(user) = data.get("target_user").and_then(|t| t.get("user")).filter(|v| v.is_truthy()) {
        people.extend(redaction::account_names(&[&py_str(user)]));
    }
    // The technician's branding and who took the PC back were entered on
    // purpose, and a masked logo would be a broken image.
    let branding = match &mut data {
        Value::Map(entries) => {
            entries.iter().position(|(k, _)| k.as_str() == Some("branding")).map(|i| entries.remove(i).1)
        }
        _ => None,
    };
    if let Some(Value::Map(brand)) = &branding {
        let text = brand.iter().filter(|(k, _)| !matches!(k.as_str(), Some("logo" | "logo_mime")));
        keep.extend(text.map(|(_, v)| py_str(v)));
    }
    let handed_to = data.get("outtake").and_then(|o| o.get("handed_to")).filter(|v| v.is_truthy()).cloned();
    keep.extend(handed_to.as_ref().map(py_str));
    let mut redacted = redact_data(&data, &refs(&keep), &refs(&people), &refs(&hosts));
    if let Some(brand) = branding.filter(|b| *b != Value::Null) {
        set_field(&mut redacted, "branding", brand);
    }
    if let (Some(name), Some(field)) =
        (handed_to, field_mut(&mut redacted, "outtake").and_then(|o| field_mut(o, "handed_to")))
    {
        *field = name;
    }
    let run_id = data.get("run_id");
    if let Some(Value::Seq(actions)) = field_mut(&mut redacted, "actions") {
        actions.iter_mut().for_each(|action| rehash_device_ids(field_mut(action, "metrics"), run_id));
    }
    rehash_device_ids(field_mut(&mut redacted, "trends"), run_id);
    set_field(&mut redacted, "redacted", Value::Bool(true));
    redacted
}

/// `_unescape_json_text`: `\uXXXX` in JSON that is masked as text. Half a
/// surrogate pair becomes U+FFFD.
fn unescape_json_text(text: &str) -> String {
    let mut units: Vec<u16> = Vec::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find(r"\u") {
        units.extend(rest[..at].encode_utf16());
        rest = &rest[at + 2..];
        match rest.get(..4).filter(|hex| hex.bytes().all(|b| b.is_ascii_hexdigit())) {
            Some(hex) => {
                units.push(u16::from_str_radix(hex, 16).expect("four hex digits"));
                rest = &rest[4..];
            }
            None => units.extend(r"\u".encode_utf16()),
        }
    }
    units.extend(rest.encode_utf16());
    String::from_utf16_lossy(&units)
}

/// Python's text mode.
fn newlines(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// `_decode_scanner_log`: the text of a scanner log, None unless it is surely
/// UTF-8 or UTF-16: in text decoded wrongly, or in part, no pattern matches
/// and names stay readable. So no legacy code page either.
fn decode_scanner_log(data: &[u8]) -> Option<String> {
    let (little, data) = match data {
        [0xff, 0xfe, rest @ ..] => (true, rest),
        [0xfe, 0xff, rest @ ..] => (false, rest),
        _ if data.contains(&0) => {
            // No byte order mark: the NULs of Latin letters are the second
            // bytes in little endian, the first ones in big endian.
            let nuls = |at: usize| data.iter().skip(at).step_by(2).filter(|b| **b == 0).count();
            let (first, second) = (nuls(0), nuls(1));
            if first.max(second) * 4 < data.len() / 2 {
                return None;
            }
            (second > first, data)
        }
        _ => {
            let text = std::str::from_utf8(data).ok()?;
            return Some(newlines(text.strip_prefix('\u{feff}').unwrap_or(text)));
        }
    };
    let (pairs, []) = data.as_chunks::<2>() else { return None };
    // A NUL as the low byte: shifted by a byte, or the other byte order.
    // (Also a real U+xx00, as in some emoji: left out rather than guessed.)
    // Two ASCII characters in one unit: 8-bit text in between, even after a
    // byte order mark. U+20xx-27xx (… • ™ ─) is real text: read as 8-bit,
    // its high byte is a space or a mark, never a letter or digit of a name.
    let low = usize::from(!little);
    if pairs.iter().any(|pair| {
        !(0x20..=0x27).contains(&pair[1 - low]) && (pair[low] == 0 || pair.iter().all(|b| (32..127).contains(b)))
    }) {
        return None;
    }
    let unit = if little { u16::from_le_bytes } else { u16::from_be_bytes };
    let units: Vec<u16> = pairs.iter().map(|pair| unit(*pair)).collect();
    String::from_utf16(&units).ok().map(|text| newlines(&text))
}

/// The lines of an audit log (`bytes.splitlines`), parsed; Err: a line that is
/// not JSON (a torn write), or a bare JSON string, which Python takes for one.
fn audit_entries(data: &[u8]) -> Vec<Result<Value, String>> {
    if data.is_empty() {
        return Vec::new();
    }
    let text = newlines(&String::from_utf8_lossy(data));
    let text = text.strip_suffix('\n').unwrap_or(&text);
    let parse = |line: &str| match json::loads(line) {
        Ok(Value::Str(text)) => Err(text),
        Ok(value) => Ok(value),
        Err(_) => Err(line.to_owned()),
    };
    text.split('\n').map(parse).collect()
}

/// `_redacted_audit_log`: one call for the whole log, so what one entry names
/// by key is masked in every other entry too.
fn redacted_audit_log(entries: Vec<Result<Value, String>>, keep: &[&str], people: &[&str], hosts: &[&str]) -> String {
    let parsed = Value::Seq(entries.iter().flatten().cloned().collect());
    let Value::Seq(redacted) = redact_data(&parsed, keep, people, hosts) else { unreachable!("a list stays a list") };
    let mut redacted = redacted.into_iter();
    let mut out = String::new();
    for entry in entries {
        match entry {
            Err(text) => out.push_str(&redact_text(&unescape_json_text(&text), keep, people, hosts)),
            Ok(_) => {
                let mut entry = redacted.next().expect("as many as went in");
                let run_id = entry.get("run_id").cloned();
                rehash_device_ids(field_mut(&mut entry, "metrics"), run_id.as_ref());
                out.push_str(&json::dumps(&entry));
            }
        }
        out.push('\n');
    }
    out
}

/// The placeholders as they must appear in HTML source.
fn escape_placeholders(mut html: String) -> String {
    use redaction::{DOMAIN, DUID, EMAIL, IP, KEY, KEY_ID, MAC, PC, SERIAL, SID, SSID, USER};
    for name in [USER, IP, MAC, SERIAL, KEY, SSID, DOMAIN, EMAIL, SID, KEY_ID, PC, DUID] {
        html = html.replace(name, &name.replace('<', "&lt;").replace('>', "&gt;"));
    }
    html
}

/// `_decode_undo_script`: None unless it is UTF-8, as the app writes it.
fn decode_undo_script(data: Vec<u8>) -> Option<String> {
    String::from_utf8(data).ok().filter(|text| !text.contains('\0'))
}

/// The user's name between two fixed parts of a message, on one line.
fn mask_user(line: &str, before: &str, after: &str) -> String {
    let masked = line.split_once(before).and_then(|(head, rest)| {
        let (_, tail) = rest.split_once(after)?;
        Some(format!("{head}{before}{}{after}{tail}", redaction::USER))
    });
    masked.unwrap_or_else(|| line.to_owned())
}

/// `_redacted_undo_script`: masked like the other files, commands too. It then
/// starts with a stop: run, it could write a masked path back into the registry.
fn redacted_undo_script(text: &str, keep: &[&str], people: &[&str], hosts: &[&str]) -> String {
    // How `ps_str` writes a text with a typographic quote (O’Brien).
    const BEFORE: &str = "([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('";
    const AFTER: &str = "')))";
    let mut parts = text.strip_prefix('\u{feff}').unwrap_or(text).split(BEFORE);
    let mut plain = parts.next().unwrap_or("").to_owned();
    for part in parts {
        let decoded = part
            .split_once(AFTER)
            .and_then(|(encoded, rest)| Some((String::from_utf8(STANDARD.decode(encoded).ok()?).ok()?, rest)));
        match decoded {
            Some((value, rest)) => plain += &format!("'{}'{rest}", value.replace('\'', "''")),
            None => plain.extend([BEFORE, part]),
        }
    }
    // Names redact_text cannot know: a computer name too short for it ("PC")
    // and the account in the "Skipped the HKCU values" message (`ops.undo_script`).
    let line = |line: &str| {
        if line.starts_with("# computer: ") {
            return format!("# computer: {}{}", redaction::PC, if line.ends_with('\r') { "\r" } else { "" });
        }
        mask_user(&mask_user(line, "Skipped the HKCU values of ", " (S-1-"), "Run undo.ps1 as ", ".' }")
    };
    let text = plain.split('\n').map(line).collect::<Vec<_>>().join("\n");
    format!("\u{feff}{UNDO_COPY_STOP}\r\n{}", redact_text(&text, keep, people, hosts))
}

fn write_redacted_sources(
    package: &mut Package,
    sources: &[(String, PathBuf)],
    hostname: &str,
    run_id: &str,
    names: &LocalNames,
    logs: &ScannerLogs,
) -> io::Result<()> {
    let source = |name: &str| sources.iter().find(|(arcname, _)| arcname == name).map(|(_, path)| path);
    let report = source(REPORT_JSON)
        .and_then(|path| String::from_utf8(fs::read(path).ok()?).ok())
        .and_then(|text| json::loads(&text).ok())
        .filter(|data| matches!(data, Value::Map(_)));
    let log = source(AUDIT_LOG).map(fs::read).transpose()?.map(|data| audit_entries(&data)).unwrap_or_default();

    // What the technician typed in stays readable; the computer name does not.
    let keep = values(report.as_ref().and_then(|data| data.get("job")));
    let mut hosts = names.hosts.clone();
    hosts.push(hostname.to_owned());
    let mut people = names.people.clone();
    // Every target user on record: an AzureAD or renamed account need not
    // match its profile folder.
    let targets: Vec<&str> = log.iter().flatten().filter_map(|e| e.get("target_user")?.as_str()).collect();
    people.extend(redaction::account_names(&targets));

    let report = report.map(|data| redact_report_data(&data, &people, &names.hosts));
    let (keep, people, hosts) = (refs(&keep), refs(&people), refs(&hosts));
    let masked = |text: &str| redact_text(text, &keep, &people, &hosts);
    let mut log = Some(log);
    for (name, path) in sources {
        let read = || Ok::<_, io::Error>(newlines(&String::from_utf8_lossy(&fs::read(path)?)));
        let text = match (name.as_str(), &report) {
            (REPORT_JSON, Some(report)) => dumps_indented_unicode(report),
            (REPORT_JSON, None) => masked(&unescape_json_text(&read()?)),
            // No whole report: the saved page is masked as text.
            (REPORT_HTML, _) => match report.as_ref().and_then(render_report_html) {
                Some(html) => html,
                None => escape_placeholders(masked(&read()?)),
            },
            (AUDIT_LOG, _) => redacted_audit_log(log.take().unwrap_or_default(), &keep, &people, &hosts),
            // Scanner logs and undo.ps1; one that is no text is named in README.txt.
            _ => match logs.iter().find(|(log, _)| log == name) {
                Some((_, Some(text))) if name == UNDO => {
                    // Its report path names the PC in front of "_", where a whole word does not end.
                    let report = format!("{hostname}_{run_id}");
                    redacted_undo_script(text, &keep, &people, &[&hosts[..], &[report.as_str()]].concat())
                }
                Some((_, Some(text))) => masked(text),
                _ => continue,
            },
        };
        package.bytes(name, text.as_bytes())?;
    }
    Ok(())
}

// --- Windows diagnostics ----------------------------------------------------------

/// None: Windows cannot tell; the report is then simply tried.
fn has_battery() -> Option<bool> {
    #[cfg(windows)]
    return pfx_core::win::power_status().filter(|(_, flag, _)| *flag != 255).map(|(_, flag, _)| flag != 128);
    #[cfg(not(windows))]
    None
}

/// `paths.system_tool`: never a bare name, which would also be looked up in
/// the working folder (the stick's root).
fn system_tool(name: &str) -> String {
    #[cfg(windows)]
    if let Some(system32) = pfx_core::win::system_directory() {
        return win_join(&system32, &[&format!("{name}.exe")]);
    }
    win_join(r"C:\Windows\System32", &[&format!("{name}.exe")])
}

const NO_WINGET: &str = "PF_NO_WINGET";

/// winget through the catalog's own lookup: elevated, it starts only an App
/// Installer package that nobody but administrators can change.
fn winget_argv(args: &[String]) -> Option<Vec<String>> {
    let args: Vec<String> = args.iter().map(|arg| ps_str(arg)).collect();
    let script = format!(
        "$wg = Get-PfWinget; if ($wg -notlike '*.exe') {{ '{NO_WINGET}'; exit 0 }}; \
         & $wg {} | Out-Null; exit $LASTEXITCODE",
        args.join(" ")
    );
    built_in_argv(&(helpers_for(&script) + &script))
}

fn run_report(spec: &DiagnosticSpec, target: &Path, cancel: &CancelHandle) -> Result<(Status, String), HandoffError> {
    let failed = |why: &str| Ok((Status::Failed, why.to_owned()));
    if spec.requires == Some(Requires::Battery) && has_battery() == Some(false) {
        return Ok((Status::Skipped, "no battery".into()));
    }
    let target_text = target.to_string_lossy();
    let mut argv: Vec<String> = spec
        .argv
        .iter()
        .map(|arg| if *arg == OUT { target_text.clone().into_owned() } else { (*arg).into() })
        .collect();
    if spec.requires == Some(Requires::Winget) {
        let Some(winget) = winget_argv(&argv[1..]) else { return failed("not started") };
        argv = winget;
    } else {
        argv[0] = system_tool(&argv[0]);
    }
    let ended = match run_bounded(&argv, Duration::from_secs(spec.timeout_sec), cancel) {
        Ok(ended) if ended.cancelled => return Err(HandoffError::Cancelled),
        Ok(ended) => ended,
        // A half-written report would look complete: collect_diagnostics drops it.
        Err(RunError::TimedOut(_)) => return Ok((Status::Timeout, format!("{} s", spec.timeout_sec))),
        Err(RunError::NotStarted(_)) => return failed("not started"),
    };
    if spec.requires == Some(Requires::Winget) && ended.stdout.starts_with(NO_WINGET.as_bytes()) {
        return Ok((Status::Skipped, "winget not found or not safe to start".into()));
    }
    if spec.stdout_report {
        // run_bounded keeps no more than this: never a report cut without a word.
        if ended.stdout.len() >= MAX_CAPTURED_BYTES {
            return Ok((Status::Skipped, format!("{} MB", MAX_CAPTURED_BYTES >> 20)));
        }
        if fs::write(target, &ended.stdout).is_err() {
            return failed("not saved");
        }
    }
    let size = fs::symlink_metadata(target).ok().filter(|m| m.is_file()).map_or(0, |m| m.len());
    let exit = format!("exit {}", ended.exit_code);
    // Never the printed text, which is localized. winget exits non-zero when a
    // package has no source and still writes the list: kept, the code noted.
    if size == 0 || (ended.exit_code != 0 && spec.stdout_report) {
        return Ok((Status::Failed, exit));
    }
    if size > MAX_DIAG_FILE_BYTES {
        return Ok((Status::Skipped, format!("{} MB", size >> 20)));
    }
    Ok((Status::Ok, if ended.exit_code == 0 { String::new() } else { exit }))
}

/// Writes every report into `work_dir`, one result each. A report that fails
/// is only noted.
pub fn collect_diagnostics(
    work_dir: &Path,
    reports: &[DiagnosticSpec],
    cancel: &CancelHandle,
    progress: Progress,
) -> Result<Vec<DiagnosticResult>, HandoffError> {
    let mut results = Vec::new();
    for (index, spec) in reports.iter().enumerate() {
        if cancel.is_cancelled() {
            return Err(HandoffError::Cancelled);
        }
        progress(index + 1, reports.len(), spec.arcname);
        let target = work_dir.join(spec.arcname);
        let (status, detail) = run_report(spec, &target, cancel)?;
        if status != Status::Ok {
            // Often not there; a killed process may still hold it, and the folder goes anyway.
            let _ = fs::remove_file(&target);
        }
        results.push(DiagnosticResult { arcname: spec.arcname, status, detail });
    }
    Ok(results)
}

/// diagnostics/README.txt: the personal-data warning, what each file holds
/// and what happened to every report.
pub fn diagnostics_readme(
    results: &[DiagnosticResult],
    hostname: &str,
    run_id: &str,
    created: &str,
    dry_run: bool,
    redacted: bool,
) -> String {
    let width = results.iter().map(|r| r.arcname.len()).max().unwrap_or(0);
    let rows = |slovak: bool| -> String {
        let mut rows = String::new();
        for result in results {
            let (sk, en) = match result.status {
                Status::Ok => ("zahrnuté", "included"),
                Status::Skipped => ("vynechané", "skipped"),
                Status::Failed => ("zlyhalo", "failed"),
                Status::Timeout => ("vypršal čas", "timed out"),
            };
            let detail = if result.detail.is_empty() { String::new() } else { format!(" ({})", result.detail) };
            rows += &format!("  {:width$}  [{}{detail}]\n", result.arcname, if slovak { sk } else { en });
            if let Some(spec) = DIAGNOSTIC_REPORTS.iter().find(|spec| spec.arcname == result.arcname) {
                rows += &format!("  {:width$}  {}\n", "", if slovak { spec.sk } else { spec.en });
            }
        }
        rows
    };
    let note = |wanted: bool, text: &'static str| if wanted { text } else { "" };
    [
        DIAG_README_HEAD,
        &format!("Počítač / Computer:   {hostname}\nBeh / Run ID:         {run_id}\nVytvorené / Created:  {created}\n"),
        DIAG_README_SK,
        note(dry_run, DIAG_README_DRY_RUN_SK),
        note(redacted, DIAG_README_REDACTED_SK),
        "\n",
        &rows(true),
        DIAG_README_EN,
        note(dry_run, DIAG_README_DRY_RUN_EN),
        note(redacted, DIAG_README_REDACTED_EN),
        "\n",
        &rows(false),
    ]
    .concat()
}

const DIAG_README_HEAD: &str = r#"PortableFix - diagnostika Windows / Windows diagnostics
=======================================================

"#;
const DIAG_README_SK: &str = r#"
SLOVENSKY
---------
Tieto súbory vytvorili vstavané nástroje Windows v čase uloženia balíka.
POZOR: nič v nich nebolo anonymizované. Obsahujú osobné a citlivé údaje:
názov počítača, mená používateľov a cesty k ich priečinkom, sieťové
nastavenia (IP a MAC adresy, DNS, Wi-Fi), zoznam programov a udalosti
systému. Balík odovzdajte len klientovi alebo osobe, ktorej to klient
dovolil.
Textové súbory (.txt, .csv) sú uložené presne tak, ako ich Windows
vypísal (kódová stránka konzoly) - diakritika sa v inom editore môže
zobraziť nesprávne.
"#;
const DIAG_README_DRY_RUN_SK: &str = r#"Beh bol v režime DRY-RUN (nič sa neopravovalo). Diagnostika sa aj tak
zozbierala, lebo tieto príkazy systém iba čítajú.
"#;
const DIAG_README_REDACTED_SK: &str = r#"Nastavenie „Redigovať pre klienta“ tieto súbory NEMENÍ - redigované sú
len report a auditný záznam v koreni balíka.
"#;
const DIAG_README_EN: &str = r#"
ENGLISH
-------
These files were produced by Windows' built-in tools when the package
was saved.
WARNING: nothing in them was anonymized. They contain personal and
sensitive data: the computer name, user names and their folder paths,
network configuration (IP and MAC addresses, DNS, Wi-Fi), the list of
programs and system events. Hand the package only to the client or to
someone the client allowed.
Text files (.txt, .csv) are stored exactly as Windows printed them (the
console code page) - accented letters may look wrong in another editor.
"#;
const DIAG_README_DRY_RUN_EN: &str = r#"The run was a DRY-RUN (nothing was repaired). Diagnostics were still
collected because these commands only read the system.
"#;
const DIAG_README_REDACTED_EN: &str = r#"The "Redact for the client" setting does NOT change these files - only
the report and the audit log at the top of the package are redacted.
"#;

// --- The package ------------------------------------------------------------------

struct Package {
    zip: ZipWriter<File>,
    options: SimpleFileOptions,
}

/// The scanner logs and undo.ps1 of a redacted package by name; None: not readable as text.
type ScannerLogs = Vec<(String, Option<String>)>;

impl Package {
    fn bytes(&mut self, name: &str, data: &[u8]) -> io::Result<()> {
        self.zip.start_file(name, self.options)?;
        self.zip.write_all(data)
    }

    /// CRLF and a byte order mark: most likely opened in Notepad.
    fn text(&mut self, name: &str, text: &str) -> io::Result<()> {
        self.bytes(name, format!("\u{feff}{}", text.replace('\n', "\r\n")).as_bytes())
    }

    fn file(&mut self, name: &str, source: &Path) -> io::Result<()> {
        let mut source = File::open(source)?;
        self.zip.start_file(name, self.options)?;
        io::copy(&mut source, &mut self.zip).map(drop)
    }
}

/// The local time: year, month, day, hour, minute, second.
fn now() -> [u16; 6] {
    let unix = std::time::UNIX_EPOCH.elapsed().map_or(0, |t| t.as_secs() as i64);
    #[cfg(windows)]
    let unix = pfx_core::win::local_time(unix).unwrap_or(unix);
    let text = audit::iso_utc(unix, 0);
    let mut parts = text.split(['-', 'T', ':', '+']).map(|part| part.parse().unwrap_or(0));
    std::array::from_fn(|_| parts.next().unwrap_or(0))
}

/// tempfile's random part; [`RandomState`] is seeded from the OS's random source.
fn unique() -> String {
    format!("{:016x}", RandomState::new().hash_one(std::process::id()))
}

/// `tempfile.mkdtemp`. As administrator in Windows' own temp folder: the user
/// could swap a folder in their %TEMP% for a link while the tools write to it.
fn private_temp_dir() -> io::Result<PathBuf> {
    let name = format!("pf-diag-{}", unique());
    #[cfg(windows)]
    {
        let user_temp = || temp::resolve(&temp::raw_temp_dir());
        let elevated = pfx_core::win::is_elevated();
        let root = if elevated { temp::windows_temp_root() } else { user_temp() };
        let dir = root.ok_or_else(|| io::Error::from(io::ErrorKind::NotFound))?.join(name);
        pfx_core::win::create_private_dir(&dir)?;
        Ok(dir)
    }
    #[cfg(not(windows))]
    {
        let dir = temp::raw_temp_dir().join(name);
        fs::create_dir(&dir)?;
        Ok(dir)
    }
}

/// Writes the package to `dest`, through a file beside it that is renamed at
/// the end: a full or pulled-out stick never leaves half a package.
pub fn build_handoff_zip(
    state_dir: &Path,
    hostname: &str,
    run_id: &str,
    dest: &Path,
    options: &Options,
    cancel: &CancelHandle,
    progress: Progress,
) -> Result<(), HandoffError> {
    let sources = package_sources(state_dir, hostname, run_id)?;
    if sources.is_empty() {
        return Err(HandoffError::Refused(format!("no files found for run {run_id:?}")));
    }
    let folder = dest.parent().unwrap_or(Path::new(""));
    fs::create_dir_all(folder)?;
    let work_dir = if options.diagnostics.is_empty() { None } else { Some(private_temp_dir()?) };
    let built = (|| {
        let diagnostics = match &work_dir {
            Some(dir) => Some((dir.as_path(), collect_diagnostics(dir, options.diagnostics, cancel, progress)?)),
            None => None,
        };
        let part = folder.join(format!(".handoff-{}.tmp", unique()));
        let file = File::create_new(&part)?;
        let written = write_package(file, &sources, hostname, run_id, options, diagnostics.as_ref())
            .and_then(|()| fs::rename(&part, dest));
        if written.is_err() {
            let _ = fs::remove_file(&part);
        }
        Ok(written?)
    })();
    if let Some(dir) = work_dir {
        // A killed report may still hold its file; a leftover in the temp folder is harmless.
        let _ = fs::remove_dir_all(dir);
    }
    built
}

fn write_package(
    file: File,
    sources: &[(String, PathBuf)],
    hostname: &str,
    run_id: &str,
    options: &Options,
    diagnostics: Option<&(&Path, Vec<DiagnosticResult>)>,
) -> io::Result<()> {
    let [year, month, day, hour, minute, second] = now();
    let modified = DateTime::from_date_and_time(year, month as u8, day as u8, hour as u8, minute as u8, second as u8);
    let mut package = Package {
        zip: ZipWriter::new(file),
        options: SimpleFileOptions::default()
            .compression_method(CompressionMethod::Deflated)
            .last_modified_time(modified.unwrap_or_default()),
    };
    // The client copy names no computer.
    let shown = if options.redact.is_some() { redaction::PC } else { hostname };
    let readme: Vec<String> = README_TEXT.split("{hostname}").map(|part| part.replace("{run_id}", run_id)).collect();
    let mut readme = readme.join(shown);
    let mut logs = ScannerLogs::new();
    if options.redact.is_some() {
        readme += REDACTED_README_NOTE;
        for (name, path) in sources.iter().filter(|(name, _)| name.starts_with("scanners/")) {
            logs.push((name.clone(), decode_scanner_log(&fs::read(path)?)));
        }
        if let Some((name, path)) = sources.iter().find(|(name, _)| name == UNDO) {
            logs.push((name.clone(), decode_undo_script(fs::read(path)?)));
        }
        let left_out: Vec<_> = logs.iter().filter(|(_, text)| text.is_none()).map(|(n, _)| format!("  {n}")).collect();
        if !left_out.is_empty() {
            readme += &LEFT_OUT_README_NOTE.replace("{files}", &left_out.join("\n"));
        }
    }
    package.text(README, &readme)?;
    match &options.redact {
        Some(redact) => write_redacted_sources(&mut package, sources, hostname, run_id, redact, &logs)?,
        None => sources.iter().try_for_each(|(name, path)| package.file(name, path))?,
    }
    if let Some((dir, results)) = diagnostics {
        let created = format!("{year:04}-{month:02}-{day:02} {hour:02}:{minute:02}");
        let text = diagnostics_readme(results, shown, run_id, &created, options.dry_run, options.redact.is_some());
        package.text(&format!("{DIAG_DIR}/{README}"), &text)?;
        for result in results.iter().filter(|r| r.status == Status::Ok) {
            package.file(&format!("{DIAG_DIR}/{}", result.arcname), &dir.join(result.arcname))?;
        }
    }
    package.zip.finish()?.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    const RUN: &str = "20260924T100000-abcd1234";

    /// A made-up run in a new folder: `<folder>/state`.
    fn run_folder() -> PathBuf {
        let folder = std::env::temp_dir().join(format!("pfx-handoff-{}", unique()));
        for (file, text) in [
            (format!("Reports/PC-1_{RUN}.html"), "<html>PC-1</html>"),
            (format!("Logs/{RUN}.jsonl"), "{\"output\": \"x\"}\n"),
            ("Data/settings.json".to_owned(), "{}"),
        ] {
            let path = folder.join("state").join(file);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, text).unwrap();
        }
        folder
    }

    fn files_in(folder: &Path) -> Vec<String> {
        let mut names: Vec<_> =
            fs::read_dir(folder).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
        names.sort();
        names
    }

    fn build(folder: &Path, run_id: &str, options: &Options, cancel: &CancelHandle) -> Result<(), HandoffError> {
        let (state, dest) = (folder.join("state"), folder.join("out.zip"));
        build_handoff_zip(&state, "PC-1", run_id, &dest, options, cancel, &mut |_, _, _| {})
    }

    #[test]
    fn the_scanner_logs_of_the_engines_runs_are_found_by_the_audit_log() {
        let folder = run_folder();
        let state = folder.join("state");
        for run in [RUN, "engine-1", "other"] {
            let logs = state.join("Backups").join(run).join("scanners/kvrt_scan/logs");
            fs::create_dir_all(&logs).unwrap();
            fs::write(logs.join("scan.log"), run).unwrap();
        }
        let line = |run: &str| format!("{{\"engine_run\": \"{run}\"}}\n");
        let log =
            [line("engine-1"), line(RUN), line("../Backups/other"), "torn\n".to_owned(), line("engine-1")].concat();
        fs::write(state.join(format!("Logs/{RUN}.jsonl")), log).unwrap();
        let names: Vec<_> = package_sources(&state, "PC-1", RUN).unwrap().into_iter().map(|(name, _)| name).collect();
        assert_eq!(names[2..], ["scanners/kvrt_scan/scan.log", "scanners/engine-1/kvrt_scan/scan.log"]);
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_link_out_of_the_state_folder_is_not_followed() {
        let folder = run_folder();
        fs::write(folder.join(format!("PC-1_{RUN}.html")), "outside").unwrap();
        let reports = folder.join("state").join("Reports");
        fs::remove_dir_all(&reports).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&folder, &reports).unwrap();
        // Needs the right to make links: the CI runner has it.
        #[cfg(windows)]
        let Ok(()) = std::os::windows::fs::symlink_dir(&folder, &reports) else {
            return;
        };
        let names: Vec<_> = package_sources(&folder.join("state"), "PC-1", RUN).unwrap();
        assert_eq!(names.iter().map(|(name, _)| name.as_str()).collect::<Vec<_>>(), [AUDIT_LOG]);
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_failure_leaves_the_old_package_and_no_other_file() {
        let folder = run_folder();
        fs::write(folder.join("out.zip"), "old").unwrap();
        let cancel = CancelHandle::default();
        cancel.cancel();
        let options = Options { diagnostics: &DIAGNOSTIC_REPORTS, ..Options::default() };
        assert!(matches!(build(&folder, RUN, &options, &cancel), Err(HandoffError::Cancelled)));
        assert!(matches!(build(&folder, "other", &options, &cancel), Err(HandoffError::Refused(_))));
        assert_eq!(fs::read(folder.join("out.zip")).unwrap(), b"old");

        // Renaming onto a folder fails after the package was written.
        fs::remove_file(folder.join("out.zip")).unwrap();
        fs::create_dir_all(folder.join("out.zip").join("x")).unwrap();
        let cancel = CancelHandle::default();
        assert!(matches!(build(&folder, RUN, &Options::default(), &cancel), Err(HandoffError::Io(_))));
        assert_eq!(files_in(&folder), ["out.zip", "state"]);
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_masked_undo_script_names_nobody_and_does_not_run() {
        let quoted = ps_str("C:\\Users\\O\u{2019}Brien\\x");
        let script = format!(
            "\u{feff}# computer: PC\r\nCopy-Item {quoted} 'C:\\Users\\Ján Kováč\\x'\r\n\
             'HKU\\S-1-5-21-1-2-3-1001_Classes' 'C:\\Users\\Public\\x'\r\n"
        );
        let expected = format!(
            "\u{feff}{UNDO_COPY_STOP}\r\n# computer: <pc>\r\nCopy-Item 'C:\\Users\\<user>\\x' 'C:\\Users\\<user>\\x'\r\n\
             'HKU\\S-1-5-21-<sid>-1001_Classes' 'C:\\Users\\Public\\x'\r\n"
        );
        assert_eq!(redacted_undo_script(&script, &[], &[], &[]), expected);
    }

    #[cfg(windows)]
    #[test]
    fn the_folder_of_the_diagnostics_is_private() {
        let dir = private_temp_dir().unwrap();
        fs::write(dir.join("x"), "x").unwrap();
        let argv = [system_tool("icacls"), dir.to_str().unwrap().to_owned()];
        let answer = run_bounded(&argv, Duration::from_secs(30), &CancelHandle::default()).unwrap();
        let acl = String::from_utf8_lossy(&answer.stdout).into_owned();
        // Three entries, none inherited: system, administrators, owner.
        assert_eq!(acl.matches("(OI)(CI)(F)").count(), 3, "{acl}");
        assert!(!acl.contains("(I)"), "{acl}");
        fs::remove_dir_all(dir).unwrap();
    }
}

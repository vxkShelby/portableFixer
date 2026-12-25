//! `portablefix/preflight.py`, `disk_health.py` (the parser is in
//! [`pfx_core::output`]) and `panel_safety.py`: what is checked before a real
//! batch, and before the uninstaller and winget panels touch a program.
//!
//! A probe answers None when it cannot tell. As in Python that blocks
//! nothing (a check that fails on some odd machine must not lock the
//! technician out), but it is never taken for a good answer either: every
//! probe that was asked and gave none is named in [`PreflightResult::unknown`].

use crate::state::Env;
use pfx_core::exec::{self, CancelHandle, RunError, RunOptions, RunResult};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::output::{parse_verdicts, DiskVerdict};
use pfx_core::plan::{prepare_plan, ExecutionPlan, RunContext, POWERSHELL_FLAGS};
use pfx_core::pystr::strip;
use pfx_core::value::Value;
use std::path::Path;
use std::sync::OnceLock;
use std::time::Duration;

const GB: u64 = 1 << 30;
pub const MIN_FREE_BYTES: u64 = 5 * GB;
pub const LOW_FREE_BYTES: u64 = 10 * GB;
pub const BATTERY_BLOCK_PERCENT: u8 = 30;
const LONG_INACTIVITY_SEC: u64 = 600;
const LONG_HARD_CAP_SEC: u64 = 3600;

/// Pending-reboot sources (registry flags, never localized text).
pub const REBOOT_CBS: &str = "cbs";
pub const REBOOT_WU: &str = "wu";
pub const REBOOT_FILE_RENAME: &str = "file_rename";

// --- What a batch is about to do ---------------------------------------------

/// `changes_system`, which is also `needs_restore_point`: DESTRUCTIVE always,
/// else the action's own `changes_system`, else everything above SAFE.
pub fn changes_system(action: &ActionDef) -> bool {
    action.risk == RiskLevel::Destructive || action.changes_system.unwrap_or(action.risk != RiskLevel::Safe)
}

pub fn is_long_action(action: &ActionDef) -> bool {
    action.inactivity_timeout_sec.unwrap_or(0) >= LONG_INACTIVITY_SEC
        || action.hard_cap_sec.unwrap_or(0) >= LONG_HARD_CAP_SEC
}

/// Decides which findings matter; the fields are explained in `preflight.py`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct BatchProfile {
    pub changes_system: bool,
    pub needs_admin: bool,
    pub long_or_reboot: bool,
    pub servicing: bool,
    pub stresses_disk: bool,
    pub needs_internet: usize,
    pub bitlocker_sensitive: usize,
}

pub fn profile_for<'a>(items: impl IntoIterator<Item = (&'a ModuleDef, &'a ActionDef)>) -> BatchProfile {
    let mut profile = BatchProfile::default();
    for (module, action) in items {
        let risky = action.risk != RiskLevel::Safe;
        let reboot = action.risk == RiskLevel::RequiresReboot;
        // A restore point needs admin too, also for a SAFE action that asks for one.
        let changes = risky || changes_system(action);
        profile.changes_system |= changes;
        profile.needs_admin |= changes;
        profile.long_or_reboot |= reboot || (risky && is_long_action(action));
        profile.servicing |= reboot || (risky && module.category == "REPAIR");
        profile.stresses_disk |= action.stresses_disk;
        profile.needs_internet += usize::from(action.needs_internet);
        profile.bitlocker_sensitive += usize::from(action.bitlocker_sensitive);
    }
    profile
}

// --- The check ---------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PowerStatus {
    pub on_battery: Option<bool>,
    pub percent: Option<u8>,
}

type Probe<'a, T> = Box<dyn Fn() -> Option<T> + 'a>;

/// Each probe gives None when it cannot tell; the default ones never can.
pub struct Probes<'a> {
    pub power: Probe<'a, PowerStatus>,
    /// REBOOT_* codes; empty = no reboot pending.
    pub pending_reboot: Probe<'a, Vec<String>>,
    pub system_free_bytes: Probe<'a, u64>,
    /// Not `pfx_core::win::is_elevated`: that one answers "elevated" when it cannot tell.
    pub is_admin: Probe<'a, bool>,
    /// Names (already translated) of PortableFix jobs changing the system right now.
    pub busy_tasks: Probe<'a, Vec<String>>,
    /// Asked only for a batch that stresses a disk.
    pub disk_health: Probe<'a, Vec<DiskVerdict>>,
    /// Asked only when an action needs it, as is `bitlocker_on`.
    pub internet: Probe<'a, bool>,
    pub bitlocker_on: Probe<'a, bool>,
}

impl Default for Probes<'_> {
    fn default() -> Self {
        Probes {
            power: Box::new(|| None),
            pending_reboot: Box::new(|| None),
            system_free_bytes: Box::new(|| None),
            is_admin: Box::new(|| None),
            busy_tasks: Box::new(|| None),
            disk_health: Box::new(|| None),
            internet: Box::new(|| None),
            bitlocker_on: Box::new(|| None),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Severity {
    Blocker,
    Warning,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Issue {
    pub code: &'static str,
    pub severity: Severity,
    pub params: Vec<(&'static str, Value)>,
    /// False (another job is busy): no one can confirm past it.
    pub overridable: bool,
}

/// `i18n.translate`.
pub(crate) fn translate<'a>(key: &'a str, language: &str) -> &'a str {
    static TEXTS: OnceLock<Value> = OnceLock::new();
    let texts = TEXTS.get_or_init(|| {
        pfx_core::pyjson::loads(include_str!("../resources/i18n.json"))
            .expect("resources/i18n.json is embedded at build time and valid")
    });
    texts.get(language).or_else(|| texts.get("sk")).and_then(|t| t.get(key)).and_then(Value::as_str).unwrap_or(key)
}

impl Issue {
    fn new(code: &'static str, severity: Severity, params: Vec<(&'static str, Value)>) -> Issue {
        Issue { code, severity, params, overridable: true }
    }

    pub fn text(&self, language: &str) -> String {
        let shown = |value: &Value| match value {
            Value::Str(s) => s.clone(),
            Value::Int(i) => i.to_string(),
            // Slovak writes a decimal comma.
            Value::Float(f) => format!("{f:.1}").replace('.', if language == "sk" { "," } else { "." }),
            Value::Seq(sources) => sources
                .iter()
                .filter_map(Value::as_str)
                .map(|s| translate(&format!("preflight_reboot_{s}"), language).to_owned())
                .collect::<Vec<_>>()
                .join(", "),
            other => other.describe(),
        };
        let key = format!("preflight_{}", self.code);
        // One pass over the template: a "{" inside a value is only text.
        let mut pieces = translate(&key, language).split('{');
        let mut text = pieces.next().unwrap_or_default().to_owned();
        for piece in pieces {
            let (name, rest) = piece.split_once('}').unwrap_or((piece, ""));
            if let Some((_, value)) = self.params.iter().find(|(n, _)| *n == name) {
                text += &shown(value);
            }
            text += rest;
        }
        text
    }
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct PreflightResult {
    pub issues: Vec<Issue>,
    /// The [`Probes`] fields that were asked and could not tell: "no issues"
    /// with a name in here is not "healthy" (Python keeps no such list).
    pub unknown: Vec<&'static str>,
}

impl PreflightResult {
    fn of(&self, severity: Severity) -> impl Iterator<Item = &Issue> {
        self.issues.iter().filter(move |i| i.severity == severity)
    }

    pub fn blockers(&self) -> impl Iterator<Item = &Issue> {
        self.of(Severity::Blocker)
    }

    pub fn warnings(&self) -> impl Iterator<Item = &Issue> {
        self.of(Severity::Warning)
    }

    pub fn hard_blocked(&self) -> bool {
        self.blockers().any(|i| !i.overridable)
    }

    /// The audit log's line, the same as Python's: codes, not translated text.
    pub fn summary(&self) -> String {
        if self.issues.is_empty() {
            return "Pre-flight: no blockers, no warnings.".into();
        }
        let codes = |severity| {
            let codes: Vec<&str> = self.of(severity).map(|i| i.code).collect();
            if codes.is_empty() {
                "none".to_owned()
            } else {
                codes.join(", ")
            }
        };
        format!("Pre-flight: blockers: {}; warnings: {}.", codes(Severity::Blocker), codes(Severity::Warning))
    }
}

pub fn run_preflight(profile: &BatchProfile, probes: &Probes) -> PreflightResult {
    use Severity::{Blocker, Warning};

    fn ask<T>(probe: &Probe<T>, name: &'static str, unknown: &mut Vec<&'static str>) -> Option<T> {
        let answer = probe();
        if answer.is_none() {
            unknown.push(name);
        }
        answer
    }
    let count = |n: usize| vec![("count", Value::Int(n as i128))];

    let (mut issues, mut unknown) = (Vec::new(), Vec::new());
    if profile.stresses_disk {
        let disks = gate_disks((probes.disk_health)().unwrap_or_default());
        let status = worst(&disks);
        // Blockers, not warnings: chkdsk /r or a defrag can finish such a disk off.
        match status {
            "FAILING" | "WARNING" => {
                let shown: Vec<String> = disks.iter().filter(|d| d.status == status).map(describe).collect();
                let code = if status == "FAILING" { "disk_failing" } else { "disk_warning" };
                issues.push(Issue::new(code, Blocker, vec![("disks", Value::Str(shown.join("; ")))]));
            }
            "OK" => {}
            _ => unknown.push("disk_health"),
        }
    }
    if profile.needs_internet > 0 && ask(&probes.internet, "internet", &mut unknown) == Some(false) {
        issues.push(Issue::new("offline", Warning, count(profile.needs_internet)));
    }
    if profile.bitlocker_sensitive > 0 && ask(&probes.bitlocker_on, "bitlocker_on", &mut unknown) == Some(true) {
        issues.push(Issue::new("bitlocker_on", Warning, count(profile.bitlocker_sensitive)));
    }
    if !profile.changes_system {
        return PreflightResult { issues, unknown };
    }

    let busy = ask(&probes.busy_tasks, "busy_tasks", &mut unknown).unwrap_or_default();
    if !busy.is_empty() {
        let tasks = vec![("tasks", Value::Str(busy.join(", ")))];
        issues.push(Issue { overridable: false, ..Issue::new("busy", Blocker, tasks) });
    }

    if profile.needs_admin && ask(&probes.is_admin, "is_admin", &mut unknown) == Some(false) {
        issues.push(Issue::new("no_admin", Blocker, vec![]));
    }

    let reboot = ask(&probes.pending_reboot, "pending_reboot", &mut unknown).unwrap_or_default();
    if !reboot.is_empty() {
        // A file rename alone often survives several reboots: it never blocks.
        let serious = reboot.iter().any(|s| s == REBOOT_CBS || s == REBOOT_WU);
        let severity = if serious && profile.servicing { Blocker } else { Warning };
        let sources = Value::Seq(reboot.into_iter().map(Value::Str).collect());
        issues.push(Issue::new("pending_reboot", severity, vec![("sources", sources)]));
    }

    if let Some(free) = ask(&probes.system_free_bytes, "system_free_bytes", &mut unknown) {
        // Python's round(x, 1).
        let gb = format!("{:.1}", free as f64 / GB as f64).parse().unwrap_or_default();
        let free_gb = ("free_gb", Value::Float(gb));
        if free < MIN_FREE_BYTES {
            let min_gb = ("min_gb", Value::Int(i128::from(MIN_FREE_BYTES / GB)));
            issues.push(Issue::new("low_disk", Blocker, vec![free_gb, min_gb]));
        } else if free < LOW_FREE_BYTES {
            issues.push(Issue::new("disk_tight", Warning, vec![free_gb]));
        }
    }

    match (probes.power)() {
        Some(PowerStatus { on_battery: Some(true), percent }) => match percent {
            Some(p) if profile.long_or_reboot && p < BATTERY_BLOCK_PERCENT => {
                let int = |n: u8| Value::Int(i128::from(n));
                let params = vec![("percent", int(p)), ("min", int(BATTERY_BLOCK_PERCENT))];
                issues.push(Issue::new("battery_low", Blocker, params));
            }
            _ => {
                let shown = percent.map_or_else(|| "?".into(), |p| p.to_string());
                issues.push(Issue::new("on_battery", Warning, vec![("percent", Value::Str(shown))]));
            }
        },
        Some(PowerStatus { on_battery: Some(false), .. }) => {}
        _ => unknown.push("power"),
    }
    PreflightResult { issues, unknown }
}

// --- Disk health (disk_health.py) --------------------------------------------

/// A failure prediction the script could not tie to a physical disk.
const UNMAPPED_DISK: &str = "?";

/// `DiskVerdict.describe`: disk number, model and rule codes, in no language.
pub fn describe(verdict: &DiskVerdict) -> String {
    let why = if verdict.reasons.is_empty() { "-".to_owned() } else { verdict.reasons.join(", ") };
    let label = if verdict.disk == UNMAPPED_DISK { "?".to_owned() } else { format!("#{}", verdict.disk) };
    format!("{label} {} ({}: {why})", verdict.name, verdict.status).replace("  ", " ")
}

/// The worst status; UNKNOWN for no disk at all. OK only when every disk says so.
pub fn worst(disks: &[DiskVerdict]) -> &'static str {
    let any = |status: &str| disks.iter().any(|d| d.status == status);
    if any("FAILING") {
        "FAILING"
    } else if any("WARNING") {
        "WARNING"
    } else if !disks.is_empty() && disks.iter().all(|d| d.status == "OK") {
        "OK"
    } else {
        "UNKNOWN"
    }
}

/// The disks a disk-stressing batch touches: the system disk and what could
/// not be mapped (it may be the system disk), or all when none is marked.
pub fn gate_disks(mut verdicts: Vec<DiskVerdict>) -> Vec<DiskVerdict> {
    if verdicts.iter().any(|v| v.system) {
        verdicts.retain(|v| v.system || v.disk == UNMAPPED_DISK);
    }
    verdicts
}

const VERDICT_FILE: &str = "Modules/m03_disk/actions.yaml";
const VERDICT_ACTION: &str = "disk_health_verdict";
/// `disk_health.PROBE_TIMEOUT_SEC`. The two WMI/COM probes get it too
/// (Python: 4 s): here each of them has to start a PowerShell first.
const PROBE_TIMEOUT: Duration = Duration::from_secs(20);

/// `disk_health.catalog_command`: the SAFE action of m03. With `keys` the
/// parsed bytes must be the ones the signed manifest lists.
fn verdict_plan(app_dir: &Path, keys: Option<&[[u8; 32]]>) -> Option<ExecutionPlan> {
    let module = match keys {
        Some(keys) => pfx_core::catalog::load_signed_module(app_dir, VERDICT_FILE, keys)?,
        None => {
            let text = std::fs::read_to_string(app_dir.join(VERDICT_FILE)).ok()?;
            pfx_core::catalog::load_module(VERDICT_FILE, &text).ok()?
        }
    };
    let action = module.actions.iter().find(|a| a.id == VERDICT_ACTION)?;
    // The action's risk and origin go along: exec::run refuses anything
    // above SAFE and, in an elevated process, an unsigned command.
    let ctx = RunContext {
        app_dir: "",
        state_dir: "",
        run_id: "",
        target_user: None,
        temp_protect: None,
        item_ids: &[],
        scanners_lib: None,
    };
    prepare_plan(action, false, &ctx).ok()
}

/// The output of a read-only plan; None when it was refused, did not start,
/// ran too long, or may be incomplete (a missing line could be the bad disk).
fn answer(plan: &ExecutionPlan) -> Option<String> {
    let opts = RunOptions { inactivity: Some(PROBE_TIMEOUT), hard_cap: Some(PROBE_TIMEOUT), ..RunOptions::default() };
    let outcome = exec::run(plan, &opts, &CancelHandle::default(), &mut |_| {});
    (outcome.exit_code >= 0 && !outcome.pipe_held).then(|| outcome.captured_output.join("\n"))
}

/// The command line of a script built into the program; None without PowerShell.
pub(crate) fn built_in_argv(script: &str) -> Option<Vec<String>> {
    let mut argv = vec![exec::powershell_executable()?];
    argv.extend(POWERSHELL_FLAGS.map(String::from));
    argv.extend([
        "-Command".to_owned(),
        format!("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); {script}"),
    ]);
    Some(argv)
}

/// Runs a read-only script built into the program, also in an elevated process.
pub(crate) fn run_built_in(script: &str, timeout: Duration) -> RunResult {
    let argv = built_in_argv(script).ok_or_else(|| RunError::NotStarted("no PowerShell".into()))?;
    exec::run_bounded(&argv, timeout, &CancelHandle::default())
}

/// The stdout of a probe script; None when it did not start or ran too long.
fn built_in_answer(script: &str) -> Option<String> {
    let ended = run_built_in(script, PROBE_TIMEOUT).ok()?;
    Some(String::from_utf8_lossy(&ended.stdout).into_owned())
}

/// `disk_health.probe`. A release build runs only the signed command, as the
/// packaged Python app does, whatever the settings allow.
pub fn disk_verdicts(app_dir: &Path) -> Option<Vec<DiskVerdict>> {
    let keys = pfx_core::integrity::release_keys();
    let plan = verdict_plan(app_dir, (!cfg!(debug_assertions)).then_some(keys.as_slice()))?;
    Some(parse_verdicts(&answer(&plan)?)).filter(|verdicts| !verdicts.is_empty())
}

// --- Windows probes ----------------------------------------------------------

/// `_windows_internet`: the Network List Manager's own verdict, no traffic of ours.
const INTERNET_PS: &str = "$n = [Activator]::CreateInstance([Type]::GetTypeFromCLSID(\
    'DCB00C01-570F-4A9B-8D69-199FDBA5723B')); \"PFX=$($n.IsConnectedToInternet)\"";

/// The value of the one `PFX=` line, None for no line or several.
fn marked(output: &str) -> Option<&str> {
    let mut values = output.lines().filter_map(|line| strip(line).strip_prefix("PFX="));
    values.next().filter(|_| values.next().is_none())
}

fn parse_internet(output: &str) -> Option<bool> {
    match marked(output)? {
        "True" => Some(true),
        "False" => Some(false),
        _ => None,
    }
}

/// ProtectionStatus: 0 off, 1 on, 2 unknown.
fn parse_bitlocker(output: &str) -> Option<bool> {
    match marked(output)? {
        "0" => Some(false),
        "1" => Some(true),
        _ => None,
    }
}

pub fn internet() -> Option<bool> {
    parse_internet(&built_in_answer(INTERNET_PS)?)
}

/// `_windows_bitlocker_on` for a drive like "C:". Without administrator
/// rights WMI refuses and the answer is unknown.
pub fn bitlocker_on(drive: &str) -> Option<bool> {
    if !matches!(drive.as_bytes(), [letter, b':'] if letter.is_ascii_alphabetic()) {
        return None; // it goes into the WQL text
    }
    let script = format!(
        "$v = Get-CimInstance -Namespace root/CIMV2/Security/MicrosoftVolumeEncryption -ClassName \
         Win32_EncryptableVolume -Filter \"DriveLetter='{drive}'\" -EA Stop | Select-Object -First 1; \
         \"PFX=$($v.ProtectionStatus)\""
    );
    parse_bitlocker(&built_in_answer(&script)?)
}

/// What `_windows_power` makes of ACLineStatus, BatteryFlag and
/// BatteryLifePercent. Flag 128 = no battery: never "on battery" then.
pub fn power_from(ac_line: u8, battery_flag: u8, percent: u8) -> PowerStatus {
    match (battery_flag, ac_line) {
        (128, _) => PowerStatus { on_battery: Some(false), percent: None },
        (_, 0 | 1) => PowerStatus { on_battery: Some(ac_line == 0), percent: (percent != 255).then_some(percent) },
        _ => PowerStatus { on_battery: None, percent: None },
    }
}

/// `system_probes`: the real probes. The caller gives what only it knows.
#[cfg(windows)]
pub fn system_probes<'a>(
    app_dir: &'a Path,
    is_admin: impl Fn() -> Option<bool> + 'a,
    busy_tasks: impl Fn() -> Option<Vec<String>> + 'a,
) -> Probes<'a> {
    use pfx_core::win;

    /// The drive of the Windows folder, not %SystemDrive%, which can be set to another one.
    fn drive() -> Option<String> {
        Some(win::windows_directory()?.get(..2)?.to_owned())
    }
    Probes {
        power: Box::new(|| win::power_status().map(|(ac, flag, percent)| power_from(ac, flag, percent))),
        pending_reboot: Box::new(pending_reboot),
        system_free_bytes: Box::new(|| win::free_bytes(&format!("{}\\", drive()?))),
        is_admin: Box::new(is_admin),
        busy_tasks: Box::new(busy_tasks),
        disk_health: Box::new(|| disk_verdicts(app_dir)),
        internet: Box::new(internet),
        bitlocker_on: Box::new(|| bitlocker_on(&drive()?)),
    }
}

/// `_windows_pending_reboot`: None as soon as one of the three cannot be read.
#[cfg(windows)]
fn pending_reboot() -> Option<Vec<String>> {
    use pfx_core::win::{registry_key_exists, registry_multi_text, Hive::LocalMachine};
    const CURRENT_VERSION: &str = r"SOFTWARE\Microsoft\Windows\CurrentVersion";
    let found = [
        (REBOOT_CBS, format!(r"{CURRENT_VERSION}\Component Based Servicing\RebootPending")),
        (REBOOT_WU, format!(r"{CURRENT_VERSION}\WindowsUpdate\Auto Update\RebootRequired")),
    ];
    let mut sources = Vec::new();
    for (source, key) in found {
        if registry_key_exists(LocalMachine, &key)? {
            sources.push(source.to_owned());
        }
    }
    let session_manager = r"SYSTEM\CurrentControlSet\Control\Session Manager";
    let renames = registry_multi_text(LocalMachine, session_manager, "PendingFileRenameOperations")?;
    if renames.iter().any(|path| !strip(path).is_empty()) {
        sources.push(REBOOT_FILE_RENAME.to_owned());
    }
    Some(sources)
}

// --- Uninstaller and winget panels (panel_safety.py) -------------------------

/// The fields of `uninstaller.InstalledProgram` used here; "" = missing.
#[derive(Debug, Clone, Default)]
pub struct Program {
    pub name: String,
    pub publisher: String,
    pub install_location: String,
    pub display_icon: String,
    pub registry_path: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunningProcess {
    pub pid: u32,
    pub image: String,
}

impl RunningProcess {
    pub fn exe_name(&self) -> &str {
        base_name(&self.image)
    }
}

/// How much of a path is its drive or share, with the "\" after it.
fn root_len(path: &str) -> usize {
    let is_sep = |c: char| c == '\\' || c == '/';
    let mut chars = path.chars();
    match (chars.next(), chars.next()) {
        (Some(a), Some(b)) if is_sep(a) && is_sep(b) => {
            // \\server\share\
            path[2..].match_indices(is_sep).nth(1).map_or(path.len(), |(at, _)| at + 3)
        }
        (Some(a), _) if is_sep(a) => 1,
        (Some(a), Some(':')) => a.len_utf8() + 1 + usize::from(chars.next().is_some_and(is_sep)),
        _ => 0,
    }
}

/// `ntpath.basename`.
fn base_name(path: &str) -> &str {
    path[root_len(path)..].rsplit(['\\', '/']).next().unwrap_or_default()
}

/// `_norm_dir`: `ntpath.normcase(ntpath.normpath(...))` without quotes and
/// end separators; "" for no path.
fn norm_dir(path: &str) -> String {
    // Windows' simple mapping, one character to one.
    fn lower(c: char) -> char {
        let mut lower = c.to_lowercase();
        lower.next().filter(|_| lower.next().is_none()).unwrap_or(c)
    }
    let text = strip(path).trim_matches('"').trim_end_matches(['\\', '/']).replace('/', "\\");
    if text.is_empty() {
        return text;
    }
    let (root, rest) = text.split_at(root_len(&text));
    let mut parts: Vec<&str> = Vec::new();
    for part in rest.split('\\') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|p| *p != "..") => {
                parts.pop();
            }
            ".." if root.ends_with('\\') => {}
            _ => parts.push(part),
        }
    }
    let normal = root.to_owned() + &parts.join("\\");
    if normal.is_empty() {
        return ".".into();
    }
    normal.chars().map(lower).collect()
}

/// `child` is `parent` or below it (both from [`norm_dir`]).
fn within(child: &str, parent: &str) -> bool {
    !parent.is_empty() && child.strip_prefix(parent).is_some_and(|rest| rest.is_empty() || rest.starts_with('\\'))
}

fn env_dirs(env: Env, names: &[&str]) -> Vec<String> {
    names
        .iter()
        .filter_map(|name| env(name))
        .map(|dir| norm_dir(&dir.to_string_lossy()))
        .filter(|dir| !dir.is_empty())
        .collect()
}

fn under_windows(norm: &str, env: Env) -> bool {
    env_dirs(env, &["SystemRoot", "WINDIR"]).iter().any(|dir| within(norm, dir))
}

/// A folder too broad to stand for one program: a drive root, Windows and
/// all below it, Program Files, ProgramData, the profile folders.
pub fn is_generic_dir(path: &str, env: Env) -> bool {
    const SHARED: [&str; 9] = [
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
        "ProgramData",
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "CommonProgramFiles",
        "CommonProgramFiles(x86)",
    ];
    let norm = norm_dir(path);
    norm.is_empty()
        || matches!(norm.as_bytes(), [b'a'..=b'z', b':'])
        || under_windows(&norm, env)
        || env_dirs(env, &SHARED).contains(&norm)
}

/// Why PortableFix must not uninstall the program, None when it may. The
/// list is short on purpose; `panel_safety.py` says what is not on it.
pub fn protected_reason(program: &Program, app_dir: &str, env: Env) -> Option<&'static str> {
    let name = strip(&program.name).to_lowercase();
    let publisher = strip(&program.publisher).to_lowercase();
    let key = base_name(&program.registry_path).to_lowercase();
    let location = norm_dir(&program.install_location);

    if name.starts_with("portablefix") || (within(&norm_dir(app_dir), &location) && !is_generic_dir(&location, env)) {
        return Some("self");
    }
    let components =
        ["microsoft store", "app installer", "windows package manager", "windows security", "windows defender"];
    if components.contains(&name.as_str()) {
        return Some("windows_component");
    }
    // NVIDIA translates its names, not its key names.
    if key.ends_with("_display.driver") {
        return Some("gpu_driver");
    }
    if key.ends_with("_hdaudio.driver") {
        return Some("audio_driver");
    }
    let amd = publisher.starts_with("advanced micro devices") || publisher.starts_with("amd");
    let intel = publisher.starts_with("intel");
    // r"graphics.*driver"
    let graphics_driver =
        || name.split('\n').any(|line| line.split_once("graphics").is_some_and(|(_, rest)| rest.contains("driver")));
    if (amd && (name.contains("amd software") || name.contains("radeon"))) || (intel && graphics_driver()) {
        return Some("gpu_driver");
    }
    if publisher.starts_with("realtek") && name.contains("audio") {
        return Some("audio_driver");
    }
    if (intel || amd) && name.contains("chipset") {
        return Some("chipset_driver");
    }
    (name.starts_with("microsoft edge webview2") || key == "microsoft edgewebview").then_some("runtime")
}

/// (install folder, main exe) to compare running processes with; "" when
/// unknown or too generic to be trusted.
pub fn program_paths(program: &Program, env: Env) -> (String, String) {
    let mut location = norm_dir(&program.install_location);
    if is_generic_dir(&location, env) {
        location.clear();
    }
    // "C:\...\app.exe,0" without the icon index.
    let icon = program.display_icon.rsplit_once(',').map_or(program.display_icon.as_str(), |(path, _)| path);
    let icon = strip(icon).trim_matches('"');
    let mut exe = if icon.to_lowercase().ends_with(".exe") { norm_dir(icon) } else { String::new() };
    // explorer.exe or msiexec.exe as an icon says nothing about the program.
    if under_windows(&exe, env) {
        exe.clear();
    }
    (location, exe)
}

pub fn running_matches<'a>(
    program: &Program,
    processes: &'a [RunningProcess],
    env: Env,
    own_pid: u32,
) -> Vec<&'a RunningProcess> {
    let (location, exe) = program_paths(program, env);
    processes
        .iter()
        .filter(|p| p.pid != own_pid)
        .filter(|p| {
            let image = norm_dir(&p.image);
            !image.is_empty() && (image == exe || within(&image, &location))
        })
        .collect()
}

/// Every process whose image path can be read. None when Windows gave no
/// list, which Python shows as an empty one: that is not "nothing runs".
#[cfg(windows)]
pub fn list_processes() -> Option<Vec<RunningProcess>> {
    Some(pfx_core::win::process_images()?.into_iter().map(|(pid, image)| RunningProcess { pid, image }).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn everything() -> BatchProfile {
        BatchProfile {
            changes_system: true,
            needs_admin: true,
            long_or_reboot: true,
            servicing: true,
            stresses_disk: true,
            needs_internet: 1,
            bitlocker_sensitive: 1,
        }
    }

    #[test]
    fn a_probe_without_an_answer_is_named_not_healthy() {
        let result = run_preflight(&everything(), &Probes::default());
        assert!(result.issues.is_empty());
        let all = [
            "disk_health",
            "internet",
            "bitlocker_on",
            "busy_tasks",
            "is_admin",
            "pending_reboot",
            "system_free_bytes",
            "power",
        ];
        assert_eq!(result.unknown, all);
    }

    #[test]
    fn only_an_exact_answer_counts() {
        assert_eq!((parse_internet("PFX=True\r"), parse_internet("noise\nPFX=False")), (Some(true), Some(false)));
        assert_eq!((parse_bitlocker("PFX=0"), parse_bitlocker("PFX=1")), (Some(false), Some(true)));
        for bad in ["", "True", "0", "PFX=", "PFX=2", "PFX=true", "PFX=0 1", "PFX=0\nPFX=1", "PFX=True\nPFX=True"] {
            assert_eq!((parse_internet(bad), parse_bitlocker(bad)), (None, None), "{bad:?}");
        }
        for drive in ["", "C", "CC:", "C:\\", "1:", "C:' OR 1=1"] {
            assert_eq!(bitlocker_on(drive), None, "{drive:?}");
        }
    }

    #[test]
    fn the_disk_probe_needs_the_signed_command() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let plan = verdict_plan(&root, None).expect("m03 has the verdict action");
        assert_eq!(plan.risk(), Some(RiskLevel::Safe));
        assert!(plan.args().unwrap().last().unwrap().contains("VERDICT: disk="));
        // The checkout has no signed Data/SHA256SUMS.
        assert_eq!(verdict_plan(&root, Some(&pfx_core::integrity::release_keys())), None);
        assert_eq!(verdict_plan(&root.join("rust"), None), None);
    }

    /// The hosted runner is elevated: the disk probe of this unsigned
    /// checkout is refused there, and must then be unknown, not fine.
    #[cfg(windows)]
    #[test]
    fn the_real_probes_answer_or_are_unknown() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let probes = system_probes(&root, || Some(true), || Some(vec![]));
        assert!((probes.system_free_bytes)().is_some_and(|free| free > 0));
        assert!((probes.pending_reboot)().is_some());
        assert!((probes.power)().is_some());
        let result = run_preflight(&everything(), &probes);
        println!("{} unknown: {:?}", result.summary(), result.unknown);
        if pfx_core::win::is_elevated() {
            assert!(result.unknown.contains(&"disk_health"), "{:?}", result.unknown);
        }
        assert!(!result.unknown.contains(&"internet"), "{:?}", result.unknown);

        let own = std::process::id();
        let image = std::env::current_exe().unwrap();
        let processes = list_processes().unwrap();
        let this = processes.iter().find(|p| p.pid == own).unwrap();
        assert_eq!(norm_dir(&this.image), norm_dir(image.to_str().unwrap()));
        assert_eq!(this.exe_name(), image.file_name().unwrap().to_str().unwrap());
        let program = Program { display_icon: format!("\"{}\",0", image.display()), ..Program::default() };
        let env: Env = &|name| std::env::var_os(name);
        assert!(running_matches(&program, &processes, env, 0).contains(&this));
        assert!(!running_matches(&program, &processes, env, own).contains(&this));
    }
}

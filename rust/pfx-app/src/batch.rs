//! `cli._Run`: one preset run unattended, with the same gates, the same audit
//! lines, the same undo.ps1 and the same report.
//!
//! Stricter than Python, on purpose:
//! * a real batch that stresses a disk is refused when the disks' health
//!   could not be read, and one that services Windows when it could not be
//!   read whether a restart is pending (Python goes on);
//! * a real action starts only when an `action_started` entry could be written;
//!   above SAFE that entry also holds the risk the caller accepted;
//! * Ctrl+C ends the whole batch, with everything done until then on record;
//! * a repeated action of a preset saved in the settings runs once: its second
//!   run would overwrite the state the first one's undo needs;
//! * a masked report for the client is not written when the account names of
//!   this PC could not be read (Python masks less).

use crate::batch_resume::{check_item_ids, KeepAwake};
use crate::handoff::LocalNames;
use crate::json;
use crate::preflight::{changes_system, profile_for, run_preflight, Probes, Severity};
use crate::report::data::ReportInput;
use crate::report::html::generate_report;
use crate::safety::{self, HiveBackupResult, RestorePointResult};
use crate::settings::{Settings, PRESETS};
use crate::state::{open_error, python_file};
use pfx_core::audit::{self, AuditEntry};
use pfx_core::exec::{CancelHandle, RunOptions, RunOutcome};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::plan::{self, ExecutionPlan, RunContext, TargetUser};
use pfx_core::pyjson::repr;
use pfx_core::target::Detected;
use pfx_core::value::Value;
use pfx_core::{integrity, output, temp, undo};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime};

pub const EXIT_OK: u8 = 0;
pub const EXIT_ERROR: u8 = 1;
pub const EXIT_WARNING: u8 = 2;
pub const EXIT_REBOOT_PENDING: u8 = 4;

const MAX_PRESET_ACTIONS: usize = 500;
/// `action_service.ITEMS_LIST_INACTIVITY_SEC`, `ITEMS_LIST_HARD_CAP_SEC`.
const ITEMS_LIST_INACTIVITY: Duration = Duration::from_secs(120);
const ITEMS_LIST_HARD_CAP: Duration = Duration::from_secs(600);

fn text(s: &str) -> Value {
    Value::Str(s.to_owned())
}

// --- Presets -----------------------------------------------------------------

#[derive(Debug, Clone, PartialEq)]
pub struct Preset {
    pub name: String,
    pub action_ids: Vec<String>,
    /// Action id -> the items it works on.
    pub items: Vec<(String, Vec<String>)>,
}

fn unique(ids: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = std::collections::HashSet::new();
    ids.into_iter().filter(|id| seen.insert(id.clone())).collect()
}

/// `_clean_ids`.
fn clean_ids(raw: Option<&Value>, what: &str) -> Result<Vec<String>, String> {
    let ids: Option<Vec<String>> = match raw {
        Some(Value::Seq(ids)) => {
            ids.iter().map(|id| id.as_str().filter(|id| !id.is_empty()).map(str::to_owned)).collect()
        }
        _ => None,
    };
    let ids = ids.ok_or(format!("{what} must be a list of ids"))?;
    if ids.len() > MAX_PRESET_ACTIONS {
        return Err(format!("{what}: at most {MAX_PRESET_ACTIONS}"));
    }
    Ok(unique(ids))
}

/// `load_preset`: a built-in preset, one saved in the settings, or a JSON file.
/// Names first: a file called quick_clean in the current folder must not
/// replace the built-in preset.
pub fn load_preset(value: &str, settings: &Settings) -> Result<Preset, String> {
    let built_in =
        PRESETS.iter().find(|(name, _)| *name == value).map(|(_, ids)| ids.iter().map(|id| (*id).to_owned()).collect());
    let saved = || settings.custom_presets.iter().find(|(name, _)| name == value).map(|(_, ids)| ids.clone());
    if let Some(ids) = built_in.or_else(saved) {
        return Ok(Preset { name: value.to_owned(), action_ids: unique(ids), items: Vec::new() });
    }
    if value.to_lowercase().ends_with(".json") || value.contains(['/', '\\']) {
        let path = python_file(value);
        let raw = std::fs::read(&path)
            .map_err(|e| open_error(&e, &path))
            .and_then(|bytes| String::from_utf8(bytes).map_err(|e| e.to_string()))
            .and_then(|content| json::loads(&content))
            .map_err(|e| format!("cannot read preset file {value}: {e}"))?;
        if !matches!(raw, Value::Map(_)) {
            return Err(format!("{value}: a preset file is a JSON object"));
        }
        let mut items = Vec::new();
        match raw.get("items").filter(|items| items.is_truthy()) {
            None => {}
            Some(Value::Map(entries)) => {
                for (id, picks) in entries {
                    let picks = check_item_ids(picks).map_err(|e| format!("{value}: {e}"))?;
                    items.push((id.as_str().unwrap_or_default().to_owned(), picks));
                }
            }
            Some(_) => return Err(format!("{value}: \"items\" must map action ids to item ids")),
        }
        let stem = || path.file_stem().unwrap_or_default().to_string_lossy().into_owned();
        return Ok(Preset {
            name: raw.get("name").and_then(Value::as_str).map_or_else(stem, str::to_owned),
            action_ids: clean_ids(raw.get("actions"), &format!("{value}: \"actions\""))?,
            items,
        });
    }
    let saved = settings.custom_presets.iter().map(|(name, _)| name.as_str());
    let known: Vec<&str> = PRESETS.iter().map(|(name, _)| *name).chain(saved).collect();
    Err(format!("unknown preset {} (known: {})", repr(&text(value)), known.join(", ")))
}

// --- The run -----------------------------------------------------------------

pub type Exec<'a> = Box<dyn Fn(&ExecutionPlan, &RunOptions, &CancelHandle, &mut dyn FnMut(&str)) -> RunOutcome + 'a>;
pub type Snapshot<'a> = Box<dyn Fn(Option<&Value>) -> Value + 'a>;

/// What the run touches outside its state folder - replaced in the tests.
pub struct Deps<'a> {
    /// For the audit log.
    pub elevated: bool,
    pub target: Detected,
    pub probes: Probes<'a>,
    /// Given the description.
    pub create_restore_point: Box<dyn Fn(&str) -> RestorePointResult + 'a>,
    /// Given the folder.
    pub save_hives: Box<dyn Fn(&Path) -> HiveBackupResult + 'a>,
    /// [`pfx_core::exec::run`], which has its own gate (signed catalog, accepted risk).
    pub exec: Exec<'a>,
    pub cancel: CancelHandle,
    /// `snapshot.take_snapshot`, given the last known state of each checked action.
    pub take_snapshot: Snapshot<'a>,
    /// For the report: `paths.os_version_text`.
    pub os: String,
}

impl<'a> Deps<'a> {
    #[cfg(windows)]
    pub fn system(app_dir: &'a Path, cancel: CancelHandle) -> Deps<'a> {
        use crate::sysinfo;
        use pfx_core::{exec, target, win};
        // `elevation.is_admin`: not known is no.
        let is_admin = win::is_admin().unwrap_or(false);
        let (for_restore_point, for_hives) = (cancel.clone(), cancel.clone());
        Deps {
            elevated: win::is_elevated(),
            target: target::detect(&win::Win32Api),
            probes: crate::preflight::system_probes(app_dir, move || Some(is_admin), || Some(Vec::new())),
            create_restore_point: Box::new(move |description| {
                safety::create_restore_point(description, |argv, timeout| {
                    exec::run_bounded(argv, timeout, &for_restore_point)
                })
            }),
            save_hives: Box::new(move |dest| {
                safety::save_hives(dest, |argv, timeout| exec::run_bounded(argv, timeout, &for_hives))
            }),
            exec: Box::new(exec::run),
            cancel,
            take_snapshot: Box::new(|checks| {
                sysinfo::take_snapshot(&|name| std::env::var_os(name), checks, &sysinfo::Budgets::default())
            }),
            os: sysinfo::os_version_text(),
        }
    }
}

pub struct Options<'a> {
    pub preset: &'a Preset,
    pub modules: &'a [ModuleDef],
    pub app_dir: &'a Path,
    pub state_dir: &'a Path,
    pub run_id: &'a str,
    pub language: &'a str,
    /// False: DRY-RUN.
    pub live: bool,
    /// `--accept-risk`; None: SAFE actions only.
    pub accept_risk: Option<RiskLevel>,
    /// Whose name, branding and masking the report has.
    pub settings: &'a Settings,
    /// `--job-client`, for the report.
    pub job_client: &'a str,
    /// The app's own folder is not writable (the report says so).
    pub storage_fallback: bool,
}

/// The exit code and what `--json` prints of the run.
#[derive(Debug, PartialEq)]
pub struct BatchResult {
    pub exit_code: u8,
    pub results: Vec<Value>,
    /// The latest state of each finding; None when nothing was run.
    pub findings: Option<Vec<Value>>,
    /// The page of the report, when it was written.
    pub report: Option<PathBuf>,
}

struct Run<'a, 'say> {
    opts: &'a Options<'a>,
    deps: &'a Deps<'a>,
    say: &'say mut dyn FnMut(&str),
    actions: HashMap<&'a str, (&'a ModuleDef, &'a ActionDef)>,
    target: Option<TargetUser>,
    selected: HashMap<String, Vec<String>>,
    undo_steps: Vec<String>,
    irreversible: Vec<String>,
    /// undo.ps1 could not be written.
    undo_lost: bool,
    hive_backups: Vec<PathBuf>,
    /// The verified copy of scanners.ps1, one per batch.
    scanners: Option<PathBuf>,
    results: Vec<Value>,
    findings: Vec<Value>,
    /// Action id -> its last known "already applied?" state.
    checks: Vec<(Value, Value)>,
    report: Option<PathBuf>,
    failed: bool,
    warned: bool,
    reboot_pending: bool,
}

/// `_Run(...).execute()`. A refused batch is a line and exit code 1.
pub fn run_batch(opts: &Options, deps: &Deps, say: &mut dyn FnMut(&str)) -> BatchResult {
    let mut run = Run {
        opts,
        deps,
        say,
        actions: opts.modules.iter().flat_map(|m| m.actions.iter().map(move |a| (a.id.as_str(), (m, a)))).collect(),
        target: deps.target.target(),
        selected: HashMap::new(),
        undo_steps: Vec::new(),
        irreversible: Vec::new(),
        undo_lost: false,
        hive_backups: Vec::new(),
        scanners: None,
        results: Vec::new(),
        findings: Vec::new(),
        checks: Vec::new(),
        report: None,
        failed: false,
        warned: false,
        reboot_pending: false,
    };
    let (exit_code, ran) = run.execute().unwrap_or_else(|why| {
        run.line(&why);
        (EXIT_ERROR, false)
    });
    if let Some(copy) = &run.scanners {
        let _ = std::fs::remove_file(copy);
    }
    BatchResult { exit_code, results: run.results, findings: ran.then_some(run.findings), report: run.report }
}

impl<'a> Run<'a, '_> {
    fn line(&mut self, line: &str) {
        (self.say)(&format!("[PortableFix] {line}"));
    }

    fn find(&self, action_id: &str) -> (&'a ModuleDef, &'a ActionDef) {
        self.actions[action_id]
    }

    fn interrupted(&self) -> bool {
        self.deps.cancel.is_cancelled()
    }

    fn append(&mut self, mut entry: AuditEntry) -> std::io::Result<()> {
        entry.dry_run = !self.opts.live;
        entry.run_id = self.opts.run_id.to_owned();
        entry.engine_run = self.opts.run_id.to_owned();
        entry.elevated = self.deps.elevated;
        entry.target_user = self.deps.target.target_user.clone();
        entry.target_user_sid = self.deps.target.target_sid.clone().unwrap_or_default();
        entry.target_user_status = self.deps.target.status.clone();
        audit::append_entry(self.opts.state_dir, self.opts.run_id, &entry)
    }

    fn log(&mut self, entry: AuditEntry) -> bool {
        let written = self.append(entry).is_ok();
        if !written {
            self.line("Could not write the audit log.");
            self.failed = true;
        }
        written
    }

    fn write_undo(&mut self) -> bool {
        let steps: Vec<String> = self.undo_steps.iter().rev().cloned().collect();
        let (state_dir, run_id) = (self.opts.state_dir, self.opts.run_id);
        if undo::create_undo_script(state_dir, run_id, &steps, &self.irreversible, &self.hive_backups).is_err() {
            self.line("Could not write undo.ps1.");
            self.failed = true;
            self.undo_lost = true;
        }
        !self.undo_lost
    }

    /// Without undo.ps1 nothing more may change the system.
    fn skip_without_undo(&mut self, module: &ModuleDef, action: &ActionDef) {
        let why =
            "Headless run: undo.ps1 could not be written, so the remaining actions that change the system were skipped.";
        self.log_skip("undo_decision", why, format!("{}/{}", module.module_id, action.id));
        self.line(why);
    }

    // --- before the batch ---

    fn plan_queue(&self) -> Result<Vec<String>, String> {
        let queue = &self.opts.preset.action_ids;
        let unknown: Vec<&str> = queue.iter().map(String::as_str).filter(|id| !self.actions.contains_key(id)).collect();
        if !unknown.is_empty() {
            return Err(format!("not in the catalog: {}", unknown.join(", ")));
        }
        let actions: Vec<&ActionDef> = queue.iter().map(|id| self.find(id).1).collect();
        let restarting: Vec<&str> = actions.iter().filter(|a| a.restarts_pc).map(|a| a.id.as_str()).collect();
        if !restarting.is_empty() {
            return Err(format!("restarts Windows, not run headless: {}", restarting.join(", ")));
        }
        if self.opts.live {
            let limit = self.opts.accept_risk.map_or(0, RiskLevel::rank);
            let over: Vec<String> = actions
                .iter()
                .filter(|a| a.risk.rank() > limit)
                .map(|a| format!("{} [{}]", a.id, a.risk.as_str()))
                .collect();
            if !over.is_empty() {
                let accepted = self.opts.accept_risk.map_or("not given, SAFE only", RiskLevel::as_str);
                return Err(format!("above the accepted risk (--accept-risk {accepted}): {}", over.join(", ")));
            }
        }
        Ok(queue.clone())
    }

    /// The ids the action lists now; None when they could not be read.
    fn list_items(&self, action: &ActionDef) -> Option<Vec<String>> {
        let listing = plan::items_plan(action, self.target.as_ref())?.ok()?;
        let opts = RunOptions {
            inactivity: Some(ITEMS_LIST_INACTIVITY),
            hard_cap: Some(ITEMS_LIST_HARD_CAP),
            ..Default::default()
        };
        let listed = (self.deps.exec)(&listing, &opts, &self.deps.cancel, &mut |_| {});
        (listed.exit_code == 0).then(|| plan::parse_item_ids(&listed.captured_output))
    }

    /// `choose_items`: the preset's items, limited to what is listed now. An
    /// action with nothing left to work on is skipped, never run on everything.
    fn choose_items(&mut self, queue: Vec<String>) -> Vec<String> {
        let mut result = Vec::new();
        for id in queue {
            let action = self.find(&id).1;
            if action.items_command.is_none() {
                result.push(id);
                continue;
            }
            if self.interrupted() {
                break;
            }
            let wanted = self.opts.preset.items.iter().find(|(of, _)| *of == id).map_or(&[][..], |(_, picks)| picks);
            if wanted.is_empty() {
                self.line(&format!("{id}: the preset picks no items - skipped."));
                self.warned = true;
                continue;
            }
            let Some(present) = self.list_items(action) else {
                self.line(&format!("{id}: the item list could not be read - skipped."));
                self.warned = true;
                continue;
            };
            let (chosen, gone): (Vec<String>, Vec<String>) =
                wanted.iter().cloned().partition(|item| present.contains(item));
            if !gone.is_empty() {
                self.line(&format!("{id}: not listed any more, skipped: {}", gone.join(", ")));
                self.warned = true;
            }
            if !chosen.is_empty() {
                self.selected.insert(id.clone(), chosen);
                result.push(id);
            }
        }
        result
    }

    /// `run_preflight`: an exit code when the batch must not start.
    fn refused_by_preflight(&mut self, queue: &[String]) -> Option<u8> {
        if !self.opts.live {
            return None;
        }
        let profile = profile_for(queue.iter().map(|id| self.find(id)));
        let result = run_preflight(&profile, &self.deps.probes);
        // Asked only for a batch that stresses a disk, which can finish off a
        // failing one: not known is not healthy.
        let disks_unknown = result.unknown.contains(&"disk_health");
        // DISM and SFC must not run on top of half-applied servicing.
        let restart_unknown = profile.servicing && result.unknown.contains(&"pending_reboot");
        let mut summary = result.summary();
        if disks_unknown {
            summary += " The health of the disks could not be read - refused.";
        }
        if restart_unknown {
            summary += " Whether a restart is pending could not be read - refused.";
        }
        let blocked = disks_unknown || restart_unknown || result.blockers().next().is_some();
        // A real run that leaves no record must not start.
        let logged = self.log(AuditEntry::new("_system", "preflight", "", Some(blocked.into()), &summary));
        for issue in &result.issues {
            let severity = if issue.severity == Severity::Blocker { "blocker" } else { "warning" };
            self.line(&format!("Pre-flight {severity}: {}", issue.text(self.opts.language)));
        }
        if disks_unknown {
            self.line("Pre-flight blocker: this preset stresses a disk and the health of the disks could not be read.");
        }
        if restart_unknown {
            self.line("Pre-flight blocker: this preset services Windows and it could not be read whether a restart is pending.");
        }
        self.warned |= result.warnings().next().is_some();
        let reboot = result.blockers().any(|issue| issue.code == "pending_reboot");
        (blocked || !logged).then_some(if reboot { EXIT_REBOOT_PENDING } else { EXIT_ERROR })
    }

    // --- the batch ---

    /// The one restore point before the first system change. False: it failed,
    /// and there is no one to ask, so what it guarded must not run.
    fn take_restore_point(&mut self, module: &ModuleDef, action: &ActionDef) -> bool {
        if !self.write_undo() {
            self.skip_without_undo(module, action);
            return false;
        }
        let description = format!("PortableFix {}", self.opts.run_id);
        let made = (self.deps.create_restore_point)(&description);
        let point = made.point.as_ref().filter(|_| made.success);
        let output = match (point, made.success) {
            (Some(point), _) => format!("System Restore Point created (#{}).", point.sequence_number),
            (None, true) => "System Restore Point created.".to_owned(),
            (None, false) => {
                format!("System Restore Point creation failed: {}", made.detail).trim_end_matches([':', ' ']).to_owned()
            }
        };
        let subject = format!("{}/{}", module.module_id, action.id);
        let command = format!("Checkpoint-Computer -Description '{description}'");
        self.log(AuditEntry {
            subject: subject.clone(),
            restore_point_sequence: point.map(|p| p.sequence_number),
            restore_point_created: point.map(|p| p.creation_time.clone()).unwrap_or_default(),
            ..AuditEntry::new("_system", "restore_point", &command, Some((!made.success).into()), &output)
        });
        self.line(&output);
        if !made.success {
            let why = "Headless run: no restore point, so the actions that needed one were skipped.";
            self.log_skip("restore_point_decision", why, subject);
        }
        made.success
    }

    fn log_skip(&mut self, event: &str, why: &str, subject: String) {
        let entry = AuditEntry::new("_system", event, "", Some(0), why);
        self.log(AuditEntry { subject, decision: "skip".into(), ..entry });
        self.warned = true;
    }

    /// The registry backup right before the first DESTRUCTIVE action, after
    /// the restore point. False: it failed, so none of them may run, or it is
    /// not in undo.ps1 (`undo_lost`), so no system change may.
    fn take_hive_backup(&mut self, module: &ModuleDef, action: &ActionDef) -> bool {
        let dest = safety::backup_dir(self.opts.state_dir, self.opts.run_id, SystemTime::now());
        self.line(&format!("Saving the registry hives to {} ...", dest.display()));
        let saved = (self.deps.save_hives)(&dest);
        let output = if saved.success {
            let files = safety::HIVES.map(|hive| format!("{hive}.hiv")).join(", ");
            format!("Registry hive backup saved: {} ({files}).", dest.display())
        } else if saved.detail.is_empty() {
            "Registry hive backup failed.".to_owned()
        } else {
            format!("Registry hive backup failed: {}", saved.detail)
        };
        let subject = format!("{}/{}", module.module_id, action.id);
        let command = safety::command_text(&dest);
        self.log(AuditEntry {
            subject: subject.clone(),
            ..AuditEntry::new("_system", "hive_backup", &command, Some((!saved.success).into()), &output)
        });
        self.line(&output);
        if saved.success {
            self.hive_backups.push(dest);
            if !self.write_undo() {
                self.skip_without_undo(module, action);
                return false;
            }
        } else {
            let why = "Headless run: no registry hive backup, so the DESTRUCTIVE actions were skipped.";
            self.log_skip("hive_backup_decision", why, subject);
        }
        saved.success
    }

    /// The plan of one action and its state check, with the files it needs written.
    fn prepare(
        &mut self,
        action: &ActionDef,
        item_ids: &[String],
    ) -> Result<(ExecutionPlan, Option<ExecutionPlan>), String> {
        let temp_protect = temp::temp_protection(&action.id, self.opts.app_dir)
            .map_err(|_| "refused - the app's own folder is the temp folder.")?
            .map(|child| child.display().to_string());
        let failed = |why: String| format!("could not prepare the run: {why}");
        let (app_dir, state_dir) = (self.opts.app_dir.display().to_string(), self.opts.state_dir.display().to_string());
        let mut ctx = RunContext {
            app_dir: &app_dir,
            state_dir: &state_dir,
            run_id: self.opts.run_id,
            target_user: self.target.as_ref(),
            temp_protect: temp_protect.as_deref(),
            item_ids,
            scanners_lib: None,
        };
        // S6 G4: of a signed catalog only the verified copy of scanners.ps1 runs.
        let mut scanners = None;
        if action.provenance.is_signed() && !plan::scanner_variables(action, &ctx).is_empty() {
            if self.scanners.is_none() {
                let folder =
                    temp::windows_temp_root().ok_or_else(|| failed("the Windows Temp folder was not found".into()))?;
                let copy = integrity::verified_scanners_copy(self.opts.app_dir, &integrity::release_keys(), &folder);
                self.scanners = Some(copy.map_err(failed)?);
            }
            scanners = self.scanners.as_ref().map(|copy| copy.display().to_string());
        }
        ctx.scanners_lib = scanners.as_deref();
        let mut prepared = plan::prepare_plan(action, !self.opts.live, &ctx).map_err(|e| failed(e.to_string()))?;
        if let Some(accepted) = self.opts.accept_risk.filter(|_| self.opts.live) {
            prepared = prepared.accept_risk(accepted);
        }
        if let Some(items) = &prepared.items {
            let path = Path::new(&items.path);
            path.parent()
                .map_or(Ok(()), std::fs::create_dir_all)
                .and_then(|()| std::fs::write(path, plan::items_file_text(&items.ids)))
                .map_err(|e| failed(e.to_string()))?;
        }
        let check = plan::check_plan(action, self.target.as_ref()).filter(|_| self.opts.live);
        Ok((prepared, check.transpose().map_err(|e| failed(e.to_string()))?))
    }

    /// `run_action`: the exit code and whether it was already applied; None
    /// when it was refused.
    fn run_action(&mut self, module: &ModuleDef, action: &ActionDef) -> Option<(i64, bool)> {
        let id = &action.id;
        let item_ids = self.selected.get(id).cloned().unwrap_or_default();
        let (prepared, check) = match self.prepare(action, &item_ids) {
            Ok(plans) => plans,
            Err(why) => {
                self.line(&format!("{id}: {why}"));
                self.failed = true;
                return None;
            }
        };
        if self.opts.live {
            // On record before anything changes (review M2), with the risk that was accepted.
            let note = format!("{id} started; its own entry follows when it ends.");
            let mut begun = AuditEntry::new("_system", "action_started", &prepared.display_command, None, &note);
            begun.subject = format!("{}/{id}", module.module_id);
            begun.risk = action.risk.as_str().into();
            if let Some(accepted) = self.opts.accept_risk.filter(|_| action.risk != RiskLevel::Safe) {
                begun.decision = "proceed".into();
                begun.warned = true;
                begun.warning_text = format!("--accept-risk {}", accepted.as_str());
            }
            if let Err(e) = self.append(begun) {
                self.line(&format!("{id}: refused - the audit log could not be written, nothing was changed: {e}"));
                self.failed = true;
                return None;
            }
        }
        let opts = RunOptions {
            inactivity: action.inactivity_timeout_sec.map(Duration::from_secs),
            hard_cap: action.hard_cap_sec.map(Duration::from_secs),
            check,
            ..Default::default()
        };
        let started = Instant::now();
        let ended = (self.deps.exec)(&prepared, &opts, &self.deps.cancel, &mut *self.say);
        let (code, skipped) = (ended.exit_code, ended.skipped_applied);
        let findings = output::findings(&ended.pfjson);
        self.log(AuditEntry {
            risk: action.risk.as_str().into(),
            decision: if skipped { "already_applied".into() } else { String::new() },
            items: item_ids.clone(),
            findings: findings.clone(),
            metrics: output::metrics(&ended.pfjson),
            duration_sec: Some(audit::round2(started.elapsed().as_secs_f64())),
            ..AuditEntry::new(
                &module.module_id,
                id,
                &prepared.display_command,
                Some(code),
                &ended.captured_output.join("\n"),
            )
        });
        for finding in findings {
            let field = |key| finding.get(key).and_then(Value::as_str).unwrap_or_default().to_owned();
            self.line(&format!("Finding {}: {} - {}", field("id"), field("severity"), field("msg_en")));
            self.findings.retain(|known| known.get("id") != finding.get("id"));
            self.findings.push(finding);
        }
        if let Some(state) = ended.check_state.filter(|_| code == 0) {
            match self.checks.iter_mut().find(|(of, _)| of.as_str() == Some(id)) {
                Some((_, known)) => *known = text(state),
                None => self.checks.push((text(id), text(state))),
            }
        }
        if self.opts.live && !skipped {
            let state_dir = self.opts.state_dir.display().to_string();
            let ops_state =
                (!action.ops.is_empty()).then(|| PathBuf::from(plan::ops_state_path(&state_dir, self.opts.run_id, id)));
            let run = undo::RunResult {
                exit_code: code,
                target_user: self.target.as_ref(),
                ops_state: ops_state.as_deref(),
                item_ids: &item_ids,
                payloads: &ended.pfjson,
            };
            let outcome = undo::undo_outcome(action, &run, self.opts.language);
            if !outcome.steps.is_empty() || !outcome.irreversible.is_empty() {
                self.undo_steps.extend(outcome.steps);
                self.irreversible.extend(Some(outcome.irreversible).filter(|line| !line.is_empty()));
                self.write_undo();
            }
        }
        let status = match (skipped, code) {
            (true, _) => "already applied - skipped".to_owned(),
            (false, 0) => "OK".to_owned(),
            _ => format!("FAILED (exit {code})"),
        };
        self.line(&format!("{id}: {status}"));
        self.results.push(Value::Map(vec![
            (text("id"), text(id)),
            (text("exit_code"), Value::Int(code.into())),
            (text("already_applied"), Value::Bool(skipped)),
        ]));
        Some((code, skipped))
    }

    fn write_report(&mut self, snapshot_before: &Value) {
        let checks = Value::Map(std::mem::take(&mut self.checks));
        let snapshot_after = (self.deps.take_snapshot)(Some(&checks));
        let settings = self.opts.settings;
        let entry = |key: &str, value: &str| (text(key), text(value));
        let client: String = self.opts.job_client.chars().take(120).collect();
        let job = Value::Map(vec![entry("technician", &settings.technician_name), entry("client", &client)]);
        let branding = Value::Map(vec![
            entry("company", &settings.branding_company),
            entry("company_id", &settings.branding_company_id),
            entry("contact", &settings.branding_contact),
            entry("logo", &settings.branding_logo),
        ]);
        let hostname = audit::hostname();
        let input = ReportInput {
            base_dir: self.opts.state_dir,
            run_id: self.opts.run_id,
            modules: self.opts.modules,
            language: self.opts.language,
            snapshot_before,
            snapshot_after: &snapshot_after,
            job: &job,
            storage_fallback: self.opts.storage_fallback,
            branding: &branding,
            app_version: crate::app_version(),
            hostname: &hostname,
            os: &self.deps.os,
            now: SystemTime::UNIX_EPOCH.elapsed().unwrap_or_default().as_micros() as i64,
        };
        let names = settings.redact_for_client.then(LocalNames::read).transpose().unwrap_or_else(|e| {
            self.line(&format!("Could not write the client's copy of the report: {e}"));
            self.failed = true;
            None
        });
        match generate_report(&input, names.as_ref()) {
            Ok((html, _)) => {
                self.line(&format!("Report: {}", html.display()));
                self.report = Some(html);
            }
            Err(e) => {
                self.line(&format!("Could not write the report: {e}"));
                self.failed = true;
            }
        }
    }

    /// The exit code, and whether the batch was started.
    fn execute(&mut self) -> Result<(u8, bool), String> {
        let queue = self.plan_queue()?;
        let mut queue = self.choose_items(queue);
        if self.interrupted() {
            return Err("Interrupted.".into());
        }
        if let Some(code) = self.refused_by_preflight(&queue) {
            self.line("Refused by the pre-flight check - nothing was run.");
            return Ok((code, false));
        }
        let _awake = KeepAwake::acquire();
        let started = Instant::now();
        let snapshot_before = (self.deps.take_snapshot)(None);
        let (mut restore_point_done, mut hive_backup_done) = (false, false);
        while !queue.is_empty() && !self.interrupted() {
            let id = queue.remove(0);
            let (module, action) = self.find(&id);
            if self.undo_lost && changes_system(action) {
                self.skip_without_undo(module, action);
                queue.retain(|id| !changes_system(self.find(id).1));
                continue;
            }
            if self.opts.live && !restore_point_done && changes_system(action) {
                restore_point_done = true;
                if !self.take_restore_point(module, action) {
                    queue.retain(|id| !changes_system(self.find(id).1));
                    continue;
                }
            }
            if self.opts.live && !hive_backup_done && action.risk == RiskLevel::Destructive && !self.interrupted() {
                hive_backup_done = true;
                if !self.take_hive_backup(module, action) {
                    queue.retain(|id| {
                        let action = self.find(id).1;
                        if self.undo_lost {
                            !changes_system(action)
                        } else {
                            action.risk != RiskLevel::Destructive
                        }
                    });
                    continue;
                }
            }
            if self.interrupted() {
                break;
            }
            self.line(&format!("{id} ..."));
            let Some((code, skipped)) = self.run_action(module, action) else { continue };
            if code != 0 {
                self.failed = true;
            } else if self.opts.live
                && !skipped
                && (action.restart_before_next || action.risk == RiskLevel::RequiresReboot)
            {
                self.reboot_pending = true;
                if action.restart_before_next && !queue.is_empty() {
                    // Research G03: the rest must not run before the restart.
                    let rest = queue.join(", ");
                    let note = format!("Headless run stopped for a restart after {id}; not run: {rest}.");
                    self.log(AuditEntry::new("_system", "restart_pending", "", Some(0), &note));
                    self.line(&format!("Restart needed after {id} - not run: {rest}"));
                    self.warned = true;
                    break;
                }
            }
        }
        let seconds = started.elapsed().as_secs_f64().round_ties_even() as u64;
        let duration = format!("{{\"seconds\": {seconds}}}");
        self.log(AuditEntry::new("_system", "batch_duration", "", Some(0), &duration));
        if self.interrupted() {
            return Err("Interrupted.".into());
        }
        self.write_report(&snapshot_before);
        // `health.problems`.
        let problem = self
            .findings
            .iter()
            .any(|finding| matches!(finding.get("severity").and_then(Value::as_str), Some("attention" | "critical")));
        let code = match (self.failed, self.reboot_pending, self.warned || problem) {
            (true, ..) => EXIT_ERROR,
            (_, true, _) => EXIT_REBOOT_PENDING,
            (_, _, true) => EXIT_WARNING,
            _ => EXIT_OK,
        };
        Ok((code, true))
    }
}

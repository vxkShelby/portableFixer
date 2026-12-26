//! `pfx` - PortableFix headless CLI (Rust port, phases 1 and 2a; not shipped).
//!
//!     pfx catalog [--root DIR] [--unverified]
//!     pfx plan <action-id> [--mode run|dry-run|check|items|undo] ...   (prints, runs nothing)
//!     pfx run <action-id> [--apply] [--user SID ...] [--item ID]... [--state-dir DIR]
//!     pfx check <action-id> [--user SID ...]
//!     pfx undo <run-id> [--state-dir DIR]
//!     pfx engine [--state-dir DIR]     (requests and replies as JSON lines, see engine.rs)
//!     pfx verify [--root DIR]
//!     pfx update-verify <release.json> <zip.sha256> --current VER [--file ZIP] [--stage DIR]
//!     pfx --preset | --export-preset | --visits | --purge-client-data | --list-actions | --symptom ...
//!         the command line of PortableFix.exe, every switch of it (pfx --help); see query.rs
//!
//! `run` is a DRY-RUN unless `--apply`, which applies SAFE actions only (a
//! higher risk is accepted only by `--preset` and by a request to the engine). An elevated process runs only a
//! verified catalog, dry-run and check included. Every run writes the audit log Python writes; a real run also
//! writes undo.ps1 like Python. Processes start only in `pfx_core::exec`.
//! The catalog is the signed one unless `--unverified`, and a release build
//! starts no PowerShell from an unverified catalog (review M1).
#![forbid(unsafe_code)]

use pfx_core::audit::{self, AuditEntry};
use pfx_core::catalog::{load_catalog, load_catalog_elevated};
use pfx_core::exec::{self, CancelHandle, RunOptions};
use pfx_core::integrity::{
    check_integrity, parse_manifest_version, release_keys, sha256_hex, undersized, verified_body, MANIFEST, TARGET_DIRS,
};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::plan::{self, RunContext, TargetUser, POWERSHELL_EXE};
use pfx_core::symptoms;
use pfx_core::update::{self, ReleaseCheck};
use pfx_core::value::Value;
use pfx_core::{output, redaction, undo};
use serde_json::json;
use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

#[cfg(windows)]
mod client_data;
mod engine;
#[cfg(windows)]
mod preset;
mod query;

const USAGE: &str = "usage:
  pfx catalog [--root DIR] [--unverified]
  pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID] [--profile PATH]
           [--admin-protection] [--item ID]... [--temp-protect PATH] [--state-dir DIR]
           [--run-id ID] [--root DIR] [--unverified] [--script]
  pfx run <action-id> [--apply] [--user SID [--profile PATH] [--admin-protection]] [--item ID]...
          [--state-dir DIR] [--language sk|en] [--redact] [--root DIR] [--unverified]
  pfx check <action-id> [--user SID [--profile PATH] [--admin-protection]] [--root DIR] [--unverified]
  pfx undo <run-id> [--state-dir DIR]
  pfx engine [--user SID [--profile PATH] [--admin-protection]] [--state-dir DIR] [--language sk|en]
             [--root DIR] [--unverified]
  pfx verify [--root DIR]
  pfx update-verify <release.json> <zip.sha256> --current VER [--file ZIP] [--stage DIR]
  pfx --preset <name|file.json> [--live] [--accept-risk MODERATE|DESTRUCTIVE] [--out DIR]
      [--job-client X] [--json] [--language sk|en] [--root DIR] [--unverified]
  pfx --export-preset <name> <file.json> [--root DIR]
  pfx --list-actions [--json] [--language sk|en] [--root DIR] [--unverified]
  pfx --symptom \"<text>\" [--json] [--language sk|en] [--root DIR] [--unverified]
  pfx --visits [--csv FILE] [--html FILE] [--since YYYY-MM-DD] [--out DIR] [--language sk|en] [--root DIR]
  pfx --purge-client-data [--older-than DAYS] [--pc NAME] [--yes] [--out DIR] [--root DIR]
  pfx --help                                  (the help of PortableFix.exe)

--root is the PortableFix folder (with Modules/ and Data/), default: the folder of pfx.exe,
or the one above it when pfx.exe is in App\\ (where PortableFix.exe is).
The catalog is verified: only modules that match the signed Data/SHA256SUMS load, from the
bytes that were hashed. --unverified loads every module, UserModules/ too (development); a
release build then only prints (catalog, plan) and runs nothing (--verified: the default).
plan prints the PowerShell a run would start; it never runs anything.
run is a DRY-RUN (the action's preview, if it has one) unless --apply. --apply runs only SAFE
actions. An elevated process refuses --unverified. Logs/, Backups/ go to --state-dir (default: --root).
--redact masks personal data in the lines shown (the audit log keeps the full record).
check prints APPLIED / NOT_APPLIED / UNKNOWN. undo shows a run's undo.ps1; it never runs it.
engine takes requests (run, check, items, preview, cancel) as JSON lines on its standard input and
answers as JSON lines, for the program that started it (rust/README.md, \"pfx engine\").
update-verify runs the updater's checks on files already on disk (no network, no download, no
swap): the GitHub release JSON, the signed PortableFix-Portable.zip.sha256, optionally the zip
(--file) and an extracted package folder (--stage, the folder holding App\\).
--preset runs a built-in or saved preset, or a preset file, as PortableFix.exe does: a DRY-RUN
unless --live, which refuses everything above SAFE that --accept-risk does not cover (MODERATE also
covers REQUIRES_REBOOT). A value is a file only when it ends in .json or contains \\ or /.
--list-actions and --symptom print what PortableFix.exe prints for them; they run nothing.
--visits and --purge-client-data do what they do in PortableFix.exe, on the Reports, Logs and Backups
of --out (default: --root). The purge only lists what it would delete unless --yes.";

#[derive(Default, Clone)]
struct Args {
    command: String,
    action: Option<String>,
    root: PathBuf,
    verified: bool,
    mode: String,
    user: Option<String>,
    profile: String,
    admin_protection: bool,
    items: Vec<String>,
    temp_protect: Option<String>,
    state_dir: Option<String>,
    run_id: String,
    script_only: bool,
    apply: bool,
    /// What the program that drives the engine accepted for this run; no switch sets it.
    accept_risk: Option<RiskLevel>,
    /// What it says about the two backups before an action above SAFE.
    restore_point: Option<engine::Backup>,
    hive_backup: Option<engine::Backup>,
    language: String,
    redact: bool,
    positional: Vec<String>,
    file: Option<PathBuf>,
    stage: Option<PathBuf>,
    current: Option<String>,
}

fn parse_args(mut argv: impl Iterator<Item = String>) -> Result<Args, String> {
    let mut args = Args {
        root: PathBuf::new(),
        verified: true,
        mode: "run".into(),
        run_id: "pfx-plan".into(),
        language: "en".into(),
        ..Default::default()
    };
    args.command = argv.next().ok_or("missing command")?;
    fn value(argv: &mut dyn Iterator<Item = String>, flag: &str) -> Result<String, String> {
        argv.next().ok_or(format!("{flag} needs a value"))
    }
    while let Some(arg) = argv.next() {
        match arg.as_str() {
            "--root" => args.root = PathBuf::from(value(&mut argv, &arg)?),
            "--verified" => args.verified = true,
            "--unverified" => args.verified = false,
            "--mode" => args.mode = value(&mut argv, &arg)?,
            "--user" => args.user = Some(value(&mut argv, &arg)?),
            "--profile" => args.profile = value(&mut argv, &arg)?,
            "--admin-protection" => args.admin_protection = true,
            "--item" => args.items.push(value(&mut argv, &arg)?),
            "--temp-protect" => args.temp_protect = Some(value(&mut argv, &arg)?),
            "--state-dir" => args.state_dir = Some(value(&mut argv, &arg)?),
            "--run-id" => args.run_id = value(&mut argv, &arg)?,
            "--script" => args.script_only = true,
            "--apply" => args.apply = true,
            "--redact" => args.redact = true,
            "--file" => args.file = Some(PathBuf::from(value(&mut argv, &arg)?)),
            "--stage" => args.stage = Some(PathBuf::from(value(&mut argv, &arg)?)),
            "--current" => args.current = Some(value(&mut argv, &arg)?),
            "--language" => match value(&mut argv, &arg)?.as_str() {
                l @ ("sk" | "en") => args.language = l.into(),
                other => return Err(format!("--language {other}: sk or en")),
            },
            flag if flag.starts_with('-') => return Err(format!("unknown option {flag}")),
            _ if args.action.is_none() && matches!(args.command.as_str(), "plan" | "run" | "check" | "undo") => {
                args.action = Some(arg)
            }
            _ if args.command == "update-verify" && args.positional.len() < 2 => args.positional.push(arg),
            _ => return Err(format!("unexpected argument {arg}")),
        }
    }
    args.root = absolute_root(args.root)?;
    if let Some(dir) = &args.state_dir {
        args.state_dir = Some(std::path::absolute(dir).map_err(|e| format!("--state-dir: {e}"))?.display().to_string());
    }
    Ok(args)
}

/// The PortableFix folder `exe` belongs to: above `App\`, as `paths.get_base_dir`
/// has it for PortableFix.exe, else pfx.exe's own folder.
fn default_root(exe: &Path) -> Option<PathBuf> {
    let folder = exe.parent()?;
    let in_app = folder.file_name().is_some_and(|name| name.eq_ignore_ascii_case("App"));
    Some(if in_app { folder.parent()? } else { folder }.to_path_buf())
}

/// Review M1/L5: the default comes from where pfx.exe really is (links
/// resolved, as in Python), never from the current folder, and every path is
/// absolute before it reaches a script. It only says where the catalog is
/// looked for; [`load_modules`] decides whether that one is trusted.
fn absolute_root(mut root: PathBuf) -> Result<PathBuf, String> {
    if root.as_os_str().is_empty() {
        let exe = std::env::current_exe().map_err(|e| format!("the folder of pfx.exe: {e}"))?;
        root = pfx_core::temp::resolve(&exe).and_then(|exe| default_root(&exe)).ok_or("the folder of pfx.exe")?;
    }
    let root = std::path::absolute(&root).map_err(|e| format!("--root: {e}"))?;
    if !is_elevated() {
        return Ok(root);
    }
    // One folder for the whole run: a link in the path cannot be turned elsewhere after the check.
    pfx_core::temp::resolve(&root).ok_or(format!("--root: {}", root.display()))
}

/// The modules, and why others did not load.
type Catalog = (Vec<ModuleDef>, Vec<String>);

/// The catalog a run may use: `module_engine.load_catalog`'s rule in an
/// elevated process, signed files only in any other, everything with --unverified.
fn load_modules(root: &Path, verified: bool) -> Catalog {
    if verified && is_elevated() {
        return load_catalog_elevated(root, query::saved_settings(root).allow_modified_modules, &release_keys());
    }
    load_catalog(root, verified, &release_keys())
}

/// stdout, without the panic println! raises on a closed pipe (`pfx catalog | head`).
fn out(text: &str) {
    let _ = writeln!(std::io::stdout().lock(), "{text}");
}

fn print_json(value: &serde_json::Value) {
    out(&serde_json::to_string_pretty(value).expect("serializable"));
}

fn catalog(args: &Args) -> ExitCode {
    let (modules, mut errors) = load_modules(&args.root, args.verified);
    let actions: HashMap<&str, &ActionDef> =
        modules.iter().flat_map(|m| &m.actions).map(|a| (a.id.as_str(), a)).collect();
    let (table, symptom_errors) =
        symptoms::load(&args.root.join("Modules").join(symptoms::SYMPTOMS_FILE), Some(&actions));
    errors.extend(symptom_errors);
    print_json(&json!({ "modules": modules, "symptoms": table.symptoms, "errors": errors }));
    if errors.is_empty() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

/// Why a catalog of another release is refused: its signature is good, but it
/// could be an older one, put on the stick for what it still allowed. (Its
/// files are read after this: the parent and the app folder's ACL guard that.)
fn other_version(root: &Path) -> Option<String> {
    let raw = std::fs::read(root.join(MANIFEST)).ok()?;
    let keys = release_keys();
    let body = String::from_utf8_lossy(verified_body(&raw, &keys)?).into_owned();
    version_refusal(parse_manifest_version(&body).as_deref())
}

fn version_refusal(signed: Option<&str>) -> Option<String> {
    let ours = pfx_app::app_version();
    let same = signed.is_some_and(|v| update::parse_version(v).is_ok_and(|v| Ok(v) == update::parse_version(ours)));
    (!same).then(|| format!("the signed manifest is of version {}, this is pfx {ours}", signed.unwrap_or("(none)")))
}

/// [`load_modules`] for a command that starts PowerShell.
fn runnable_catalog(args: &Args) -> Result<Catalog, String> {
    match exec_refusal(is_elevated(), args.verified) {
        Some(why) => Err(format!("refused: {why}")),
        None => Ok(load_modules(&args.root, args.verified)),
    }
}

/// The (module, action) `args.action` names.
fn find_action<'a>(args: &Args, (modules, errors): &'a Catalog) -> Result<(&'a ModuleDef, &'a ActionDef), String> {
    let action_id = args.action.as_deref().ok_or(format!("{} needs an action id", args.command))?;
    for module in modules {
        if let Some(action) = module.actions.iter().find(|a| a.id == action_id) {
            return Ok((module, action));
        }
    }
    Err(format!(
        "no action '{action_id}' in the catalog{}",
        if errors.is_empty() { "" } else { " (some modules did not load)" }
    ))
}

fn target_user(args: &Args) -> Result<Option<TargetUser>, String> {
    match &args.user {
        Some(sid) if plan::is_valid_sid(sid) => Ok(Some(TargetUser {
            sid: sid.clone(),
            profile: args.profile.clone(),
            admin_protection: args.admin_protection,
        })),
        Some(sid) => Err(format!("--user {sid:?} is not a SID (S-1-5-21-...)")),
        None => Ok(None),
    }
}

/// `--user` when given, else `target_user.detect()` (what `cli.py` does);
/// the second value is the audit's (name, status).
fn run_target(args: &Args) -> Result<(Option<TargetUser>, String, String), String> {
    if args.user.is_some() {
        return Ok((target_user(args)?, String::new(), String::new()));
    }
    #[cfg(windows)]
    {
        let found = pfx_core::target::detect(&pfx_core::win::Win32Api);
        Ok((found.target(), found.target_user.clone(), found.status))
    }
    #[cfg(not(windows))]
    Ok((None, String::new(), pfx_core::target::UNKNOWN.into()))
}

/// Ctrl+C cancels the run in progress (the tree ends, the cleanup runs, the
/// audit entry is written); `pfx run` and `check` run one action per process.
fn cancel_handle() -> CancelHandle {
    let cancel = CancelHandle::default();
    #[cfg(windows)]
    {
        let on_signal = cancel.clone();
        pfx_core::win::on_ctrl_c(move || on_signal.cancel());
    }
    cancel
}

fn plan_cmd(args: &Args) -> Result<(), String> {
    let catalog = load_modules(&args.root, args.verified);
    let (_, action) = find_action(args, &catalog)?;
    let user = target_user(args)?;
    let state_dir = args.state_dir.clone().unwrap_or_else(|| args.root.join("Data").display().to_string());
    let app_dir = args.root.display().to_string();
    let ctx = RunContext {
        app_dir: &app_dir,
        state_dir: &state_dir,
        run_id: &args.run_id,
        target_user: user.as_ref(),
        temp_protect: args.temp_protect.as_deref(),
        item_ids: &args.items,
        scanners_lib: None,
    };
    let built = match args.mode.as_str() {
        "run" => plan::prepare_plan(action, false, &ctx),
        "dry-run" => plan::prepare_plan(action, true, &ctx),
        "check" => plan::check_plan(action, user.as_ref()).ok_or("this action has no check_command")?,
        "items" => plan::items_plan(action, user.as_ref()).ok_or("this action has no items_command")?,
        "undo" => {
            if action.items_command.is_some() || !action.ops.is_empty() {
                return Err("per-item and ops: undo are generated from the run's output (pfx run --apply)".into());
            }
            let undo = action.undo_command.as_deref().ok_or("this action has no undo_command")?;
            let step = plan::undo_step(undo, user.as_ref());
            if args.script_only {
                out(&step);
            } else {
                print_json(&json!({ "action": action.id, "mode": "undo", "undo_step": step }));
            }
            return Ok(());
        }
        other => return Err(format!("unknown --mode {other}")),
    }
    .map_err(|e| e.to_string())?;
    if args.script_only {
        match built.args() {
            Some(a) => out(a.last().expect("script")),
            None => out(&format!("# DRY-RUN: nothing would run. {}", built.display_command)),
        }
        return Ok(());
    }
    print_json(&json!({
        "action": action.id,
        "risk": action.risk,
        "mode": built.mode,
        "executable": built.args().map(|_| POWERSHELL_EXE),
        "args": built.args(),
        "cleanup_args": built.cleanup_args(),
        "display": built.display_command,
        "note": "printed only - pfx plan never executes anything",
    }));
    Ok(())
}

/// `cli._Run.run_id`: `%Y%m%dT%H%M%S-<8 hex>` in UTC.
fn new_run_id() -> String {
    use std::hash::{BuildHasher, RandomState};
    let now = audit::utc_now_iso();
    let stamp: String = now[..19].chars().filter(|c| !matches!(c, '-' | ':')).collect();
    // RandomState is seeded from the OS's random source: enough for a unique suffix.
    let suffix = RandomState::new().hash_one(Instant::now()) as u32;
    format!("{stamp}-{suffix:08x}")
}

fn is_elevated() -> bool {
    #[cfg(windows)]
    return pfx_core::win::is_elevated();
    #[cfg(not(windows))]
    false
}

/// Why this action must not be applied, if it must not.
fn apply_refusal(
    action: &ActionDef,
    accepted: Option<RiskLevel>,
    restore_point: Option<engine::Backup>,
    hive_backup: Option<engine::Backup>,
) -> Option<String> {
    let accepted = accepted.unwrap_or(RiskLevel::Safe);
    if action.risk.rank() > accepted.rank() {
        return Some(format!("{} is {} - the accepted risk is {}", action.id, action.risk.as_str(), accepted.as_str()));
    }
    if action.restarts_pc {
        return Some(format!("{} restarts Windows - not run headless", action.id));
    }
    let destructive = action.risk == RiskLevel::Destructive;
    for (name, given, needed) in [
        ("restore_point", restore_point, action.risk != RiskLevel::Safe),
        // Optional in the window too: it only has to be on record what became of it.
        ("hive_backup", hive_backup, destructive),
    ] {
        if needed && given.is_none() {
            return Some(format!("{} is {} - {name} must be given", action.id, action.risk.as_str()));
        }
    }
    if destructive && restore_point == Some(engine::Backup::Declined) {
        return Some(format!("{} is DESTRUCTIVE - not run without a restore point", action.id));
    }
    None
}

/// Why pfx must not start this action's PowerShell at all (dry-run, check
/// and item listing included), checked before every `exec::run` (which
/// refuses the first case itself too; this is for the message).
/// An elevated process and a release build run only a verified catalog: an
/// unverified one is whatever a folder holds, and even its DRY-RUN preview
/// is code (review M1).
fn exec_refusal(elevated: bool, verified: bool) -> Option<String> {
    if elevated && !verified {
        return Some("this process is elevated - it runs nothing from an --unverified catalog".into());
    }
    (!verified && !cfg!(debug_assertions)).then(|| {
        "--unverified: a release build starts nothing from an unverified catalog (catalog and plan only print)".into()
    })
}

/// `--verified`: the action's scanners.ps1 as a copy of the bytes the signed
/// manifest vouches for (S6 G4), in the Windows Temp folder; None when the
/// action does not load it or did not come from the signed files (an
/// unverified catalog, or an install only an administrator can write).
fn scanners_copy(action: &ActionDef, args: &Args) -> Result<Option<PathBuf>, String> {
    let ctx = RunContext {
        app_dir: "",
        state_dir: "",
        run_id: "",
        target_user: None,
        temp_protect: None,
        item_ids: &[],
        scanners_lib: None,
    };
    if !action.provenance.is_signed() || plan::scanner_variables(action, &ctx).is_empty() {
        return Ok(None);
    }
    let windir_temp = pfx_core::temp::windows_temp_root().ok_or("the Windows Temp folder was not found")?;
    pfx_core::integrity::verified_scanners_copy(&args.root, &release_keys(), &windir_temp).map(Some)
}

/// The console line for one finding, masked like the command output.
fn finding_line(finding: &Value, redact: Option<exec::Redact>) -> String {
    let text = |k: &str| finding.get(k).and_then(|v| v.as_str()).unwrap_or_default().to_owned();
    let line = format!("[PortableFix] Finding {}: {} - {}", text("id"), text("severity"), text("msg_en"));
    redact.map_or(line.clone(), |r| r(&line))
}

/// `action_service.list_items`: what the action's items_command printed.
fn list_items(
    action: &ActionDef,
    user: Option<&TargetUser>,
    cancel: &CancelHandle,
) -> Result<exec::RunOutcome, String> {
    let listing =
        plan::items_plan(action, user).ok_or("this action has no items_command")?.map_err(|e| e.to_string())?;
    let opts = RunOptions {
        inactivity: Some(Duration::from_secs(120)),
        hard_cap: Some(Duration::from_secs(600)),
        ..Default::default()
    };
    Ok(exec::run(&listing, &opts, cancel, &mut |_| {}))
}

/// `cli._Run.choose_items` for one action: the given ids still listed now.
fn listed_items(
    action: &ActionDef,
    user: Option<&TargetUser>,
    wanted: Vec<String>,
    cancel: &CancelHandle,
    tell: &mut dyn FnMut(Event),
) -> Result<Vec<String>, String> {
    let listed = list_items(action, user, cancel)?;
    if listed.exit_code != 0 {
        return Err(format!("{}: the item list could not be read - skipped.", action.id));
    }
    let present = plan::parse_item_ids(&listed.captured_output);
    let gone: Vec<&str> = wanted.iter().filter(|i| !present.contains(i)).map(String::as_str).collect();
    if !gone.is_empty() {
        tell(Event::Line(&format!("[PortableFix] {}: not listed any more, skipped: {}", action.id, gone.join(", "))));
    }
    Ok(wanted.into_iter().filter(|i| present.contains(i)).collect())
}

fn write_items_file(items: &plan::ItemsFile) -> Result<(), String> {
    let path = Path::new(&items.path);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("could not prepare the run: {e}"))?;
    }
    std::fs::write(path, plan::items_file_text(&items.ids)).map_err(|e| format!("could not prepare the run: {e}"))
}

/// What a run tells while it goes on: `pfx run` prints it, `pfx engine` sends it.
enum Event<'a> {
    /// A line of the command's output, or what went wrong around it.
    Line(&'a str),
    /// For a person at the console: the engine's replies say it in their fields.
    Heading(&'a str),
    /// A finding and its console line.
    Finding(&'a Value, &'a str),
}

/// A run that was started and has ended.
struct Ran {
    outcome: exec::RunOutcome,
    findings: Vec<Value>,
    undo: undo::UndoOutcome,
    /// Its audit entry and undo.ps1 were written.
    recorded: bool,
}

fn run_cmd(args: &Args) -> Result<ExitCode, String> {
    let catalog = runnable_catalog(args)?;
    let mut print = |event: Event| match event {
        Event::Line(text) | Event::Heading(text) | Event::Finding(_, text) => out(text),
    };
    let Some(ran) = run_one(args, &catalog, &new_run_id(), &cancel_handle(), &mut print)? else {
        out(&format!(
            "[PortableFix] {}: no item (--item) to work on - skipped.",
            args.action.as_deref().unwrap_or_default()
        ));
        return Ok(ExitCode::from(2));
    };
    let problem = ran.findings.iter().any(|f| f.get("severity").and_then(|v| v.as_str()) != Some("ok"));
    Ok(match (ran.outcome.exit_code != 0 || !ran.recorded, problem) {
        (true, _) => ExitCode::FAILURE,
        (false, true) => ExitCode::from(2),
        _ => ExitCode::SUCCESS,
    })
}

/// One action through the same steps as `cli._Run.run_action`. Err: refused,
/// nothing was changed. None: a real run with none of its items left.
fn run_one(
    args: &Args,
    catalog: &Catalog,
    run_id: &str,
    cancel: &CancelHandle,
    tell: &mut dyn FnMut(Event),
) -> Result<Option<Ran>, String> {
    let (module, action) = find_action(args, catalog)?;
    if args.apply {
        if let Some(why) = apply_refusal(action, args.accept_risk, args.restore_point, args.hive_backup) {
            return Err(format!("refused: {why}"));
        }
    }
    // `action_service.temp_protection`, for every run like cli.py (DRY-RUN included).
    let temp_protect = pfx_core::temp::temp_protection(&action.id, &args.root)
        .map_err(|why| format!("refused: {}: {why}", action.id))?
        .map(|p| p.display().to_string());
    let (user, user_name, user_status) = run_target(args)?;
    let scanners = scanners_copy(action, args)?;
    let audit_user = (user_name, user_status);
    let result = run_action(
        args,
        (module, action),
        run_id,
        user.as_ref(),
        audit_user,
        temp_protect,
        scanners.as_deref(),
        cancel,
        tell,
    );
    if let Some(copy) = scanners {
        let _ = std::fs::remove_file(copy);
    }
    result
}

/// The rest of [`run_one`], once every refusal has passed.
#[allow(clippy::too_many_arguments)]
fn run_action(
    args: &Args,
    (module, action): (&ModuleDef, &ActionDef),
    run_id: &str,
    user: Option<&TargetUser>,
    (user_name, user_status): (String, String),
    temp_protect: Option<String>,
    scanners: Option<&Path>,
    cancel: &CancelHandle,
    tell: &mut dyn FnMut(Event),
) -> Result<Option<Ran>, String> {
    let dry_run = !args.apply;
    let elevated = is_elevated();
    let state_dir = args.state_dir.as_ref().map_or_else(|| args.root.clone(), PathBuf::from);
    let (state_s, app_s) = (state_dir.display().to_string(), args.root.display().to_string());
    let mode = if dry_run { "DRY-RUN" } else { "LIVE" };
    tell(Event::Heading(&format!("[PortableFix] {mode} action {}, run {run_id}", action.id)));
    let mut item_ids = Vec::new();
    if action.items_command.is_some() {
        let wanted = plan::check_ids(&args.items).map_err(|e| e.to_string())?;
        item_ids =
            if dry_run || wanted.is_empty() { wanted } else { listed_items(action, user, wanted, cancel, tell)? };
        if !dry_run && item_ids.is_empty() {
            return Ok(None);
        }
    }
    let scanners_lib = scanners.map(|p| p.display().to_string());
    let ctx = RunContext {
        app_dir: &app_s,
        state_dir: &state_s,
        run_id,
        target_user: user,
        temp_protect: temp_protect.as_deref(),
        item_ids: &item_ids,
        scanners_lib: scanners_lib.as_deref(),
    };
    let mut prepared = plan::prepare_plan(action, dry_run, &ctx).map_err(|e| e.to_string())?;
    if let Some(accepted) = args.accept_risk.filter(|_| !dry_run) {
        prepared = prepared.accept_risk(accepted);
    }
    if let Some(items) = &prepared.items {
        write_items_file(items)?;
    }
    let check = if dry_run { None } else { plan::check_plan(action, user) };
    let check = check.transpose().map_err(|e| e.to_string())?;
    let hosts = redaction::local_hostnames();
    let mut mask = redaction::local_profile_names(None);
    if args.redact {
        mask.extend(
            redaction::local_account_names()
                .ok_or("refused: the account names of this PC could not be read, so --redact could not mask them")?,
        );
    }
    let redact = |line: &str| {
        let mask: Vec<&str> = mask.iter().map(String::as_str).collect();
        let hosts: Vec<&str> = hosts.iter().map(String::as_str).collect();
        redaction::redact_text(line, &[], &mask, &hosts)
    };
    let opts = RunOptions {
        inactivity: action.inactivity_timeout_sec.map(Duration::from_secs),
        hard_cap: action.hard_cap_sec.map(Duration::from_secs),
        check,
        redact: if args.redact { Some(&redact) } else { None },
        program: None,
    };
    if !dry_run {
        // Review M2: on record before anything changes, so a run that never
        // finishes (pfx killed: the job then ends the tree) is still visible.
        let mut begun = AuditEntry::new(
            "_system",
            "action_started",
            &prepared.display_command,
            None,
            &format!("{} started; its own entry follows when it ends.", action.id),
        );
        begun.dry_run = false;
        begun.run_id = run_id.to_owned();
        begun.subject = format!("{}/{}", module.module_id, action.id);
        begun.risk = action.risk.as_str().into();
        begun.elevated = elevated;
        if let Some(accepted) = args.accept_risk.filter(|_| action.risk != RiskLevel::Safe) {
            begun.decision = "proceed".into();
            begun.warned = true;
            let [restore_point, hive_backup] =
                [args.restore_point, args.hive_backup].map(|b| b.map_or("not given", engine::Backup::as_str));
            begun.warning_text =
                format!("accept_risk {}, restore_point {restore_point}, hive_backup {hive_backup}", accepted.as_str());
        }
        audit::append_entry(&state_dir, run_id, &begun)
            .map_err(|e| format!("refused: the audit log could not be written, nothing was changed: {e}"))?;
    }
    tell(Event::Heading(&format!("[PortableFix] {} ...", action.id)));
    let started = Instant::now();
    let result = exec::run(&prepared, &opts, cancel, &mut |line| tell(Event::Line(line)));
    let mut recorded = true;

    let mut entry = AuditEntry::new(
        &module.module_id,
        &action.id,
        &prepared.display_command,
        Some(result.exit_code),
        &result.captured_output.join("\n"),
    );
    entry.dry_run = dry_run;
    entry.run_id = run_id.to_owned();
    entry.risk = action.risk.as_str().into();
    entry.elevated = elevated;
    entry.decision = if result.skipped_applied { "already_applied".into() } else { String::new() };
    entry.items = if action.items_command.is_some() { item_ids.clone() } else { vec![] };
    entry.findings = output::findings(&result.pfjson);
    entry.metrics = output::metrics(&result.pfjson);
    if let Some(u) = user {
        entry.target_user_sid = u.sid.clone();
    }
    entry.target_user = user_name;
    entry.target_user_status = user_status;
    entry.duration_sec = Some(audit::round2(started.elapsed().as_secs_f64()));
    if audit::append_entry(&state_dir, run_id, &entry).is_err() {
        tell(Event::Line("[PortableFix] Could not write the audit log."));
        recorded = false;
    }
    for finding in &entry.findings {
        tell(Event::Finding(finding, &finding_line(finding, opts.redact)));
    }
    let mut undo = undo::UndoOutcome::default();
    if !dry_run && !result.skipped_applied {
        let ops_state =
            (!action.ops.is_empty()).then(|| PathBuf::from(plan::ops_state_path(&state_s, run_id, &action.id)));
        let run = undo::RunResult {
            exit_code: result.exit_code,
            target_user: user,
            ops_state: ops_state.as_deref(),
            item_ids: &item_ids,
            payloads: &result.pfjson,
        };
        undo = undo::undo_outcome(action, &run, &args.language);
        if !undo.steps.is_empty() || !undo.irreversible.is_empty() {
            let irreversible: Vec<String> =
                Some(undo.irreversible.clone()).filter(|i| !i.is_empty()).into_iter().collect();
            if undo::create_undo_script(&state_dir, run_id, &undo.steps, &irreversible, &[]).is_err() {
                tell(Event::Line("[PortableFix] Could not write undo.ps1."));
                recorded = false;
            }
        }
    }
    let status = if result.skipped_applied {
        "already applied - skipped".to_owned()
    } else if result.exit_code == 0 {
        "OK".to_owned()
    } else {
        format!("FAILED (exit {})", result.exit_code)
    };
    tell(Event::Heading(&format!("[PortableFix] {}: {status}", action.id)));
    Ok(Some(Ran { outcome: result, findings: entry.findings, undo, recorded }))
}

/// `action_service.check_state`: `check_state` is APPLIED / NOT_APPLIED / UNKNOWN.
fn check_state(args: &Args, catalog: &Catalog, cancel: &CancelHandle) -> Result<exec::RunOutcome, String> {
    let (_, action) = find_action(args, catalog)?;
    let (user, _, _) = run_target(args)?;
    let check = plan::check_plan(action, user.as_ref()).ok_or("this action has no check_command")?;
    let check = check.map_err(|e| e.to_string())?;
    let opts = RunOptions {
        inactivity: Some(exec::CHECK_INACTIVITY),
        hard_cap: Some(exec::CHECK_HARD_CAP),
        ..Default::default()
    };
    let mut result = exec::run(&check, &opts, cancel, &mut |_| {});
    let state = if result.exit_code == 0 { output::parse_check_state(&result.captured_output) } else { "UNKNOWN" };
    result.check_state = Some(state);
    Ok(result)
}

fn check_cmd(args: &Args) -> Result<ExitCode, String> {
    let checked = check_state(args, &runnable_catalog(args)?, &cancel_handle())?;
    out(checked.check_state.unwrap_or("UNKNOWN"));
    Ok(ExitCode::SUCCESS)
}

/// Shows a run's undo.ps1. Running it changes the system as an
/// administrator, which waits for the broker (phase 2b).
fn undo_cmd(args: &Args) -> Result<ExitCode, String> {
    let run_id = args.action.as_deref().ok_or("undo needs a run id")?;
    let safe = |c: char| c.is_ascii_alphanumeric() || "_.-".contains(c);
    if run_id.is_empty() || !run_id.chars().all(safe) || run_id.starts_with('.') {
        return Err(format!("{run_id:?} is not a run id"));
    }
    let state_dir = args.state_dir.as_ref().map_or_else(|| args.root.clone(), PathBuf::from);
    let path = undo::undo_script_path(&state_dir, run_id);
    let fail = |e: String| format!("{}: {e}", path.display());
    let data = undo::read_capped_regular_file(&path, undo::MAX_UNDO_SCRIPT).map_err(fail)?;
    let text = undo::check_undo_script(&data, run_id).map_err(fail)?;
    // Review M5: not signed - anyone who can write the state folder can
    // replace it, but not the hash recorded as administrator.
    let verified = undo::verified_sha256(run_id, &data);
    out(&format!("# {}\n# SHA-256: {}", path.display(), sha256_hex(&data).to_uppercase()));
    out(if verified.is_some() {
        "# Verified: PortableFix wrote this file and it has not changed since."
    } else {
        "# NOT VERIFIED: PortableFix cannot confirm that it wrote this file and that it has not changed since."
    });
    out(text.trim_end_matches('\n'));
    if args.apply {
        let why = "pfx undo never runs undo.ps1 (it changes the system as an administrator)";
        return Err(match verified.and_then(|sha256| undo::run_command(&path, &sha256)) {
            Some(command) => format!("{why}. Read it, then run it yourself in a console as administrator: {command}"),
            None => format!("{why}, and offers no command for a script that is not verified"),
        });
    }
    Ok(ExitCode::SUCCESS)
}

fn verify(args: &Args) -> ExitCode {
    let keys = release_keys();
    let mut mismatches = check_integrity(&args.root, &TARGET_DIRS, true, &keys);
    if !mismatches.iter().any(|m| m == MANIFEST) {
        mismatches.extend(undersized(&args.root, &keys));
    }
    let version = std::fs::read(args.root.join(MANIFEST))
        .ok()
        .and_then(|raw| verified_body(&raw, &keys).and_then(|b| parse_manifest_version(&String::from_utf8_lossy(b))));
    print_json(&json!({ "manifest_version": version, "ok": mismatches.is_empty(), "mismatches": mismatches }));
    if mismatches.is_empty() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

/// `pfx update-verify`: `check_for_update`'s checks on the release JSON,
/// `download_update`'s on the signed .sha256 and the zip, `stage_update`'s
/// on an extracted package, in Python's order; the first failure ends it.
fn update_verify(args: &Args) -> Result<ExitCode, String> {
    let [release_json, sha_asset] = args.positional.as_slice() else {
        return Err("needs <release.json> <zip.sha256>".into());
    };
    let current = args.current.as_deref().ok_or("--current VERSION is required (the running version)")?;
    let read = |path: &str, cap| update::read_capped(Path::new(path), cap).map_err(|e| format!("{path}: {e}"));
    let mut report = serde_json::Map::new();
    let finish = |mut report: serde_json::Map<String, serde_json::Value>, error: Option<String>| {
        let ok = error.is_none();
        report.insert("error".into(), json!(error));
        report.insert("ok".into(), json!(ok));
        print_json(&serde_json::Value::Object(report));
        Ok(if ok { ExitCode::SUCCESS } else { ExitCode::FAILURE })
    };
    let info = match update::check_release(&read(release_json, update::MAX_RELEASE_JSON)?, current) {
        ReleaseCheck::Newer(info) => info,
        ReleaseCheck::Latest => return finish(report, Some(format!("the release is not newer than {current}"))),
        ReleaseCheck::Failed(reason) => return finish(report, Some(reason)),
    };
    report.insert(
        "release".into(),
        json!({"version": info.version, "package_url": info.package_url, "sha256_url": info.sha256_url}),
    );
    if info.sha256_url.is_none() {
        return finish(report, Some(update::NO_SHA256.into()));
    }
    let keys = release_keys();
    let expected = match update::expected_package_sha256(&read(sha_asset, update::MAX_SHA256_ASSET)?, &keys) {
        Ok(h) => h,
        Err(e) => return finish(report, Some(e.into())),
    };
    report.insert("package_sha256".into(), json!(expected));
    if let Some(zip) = &args.file {
        // Streamed: the zip is read once, never kept in memory.
        let actual = pfx_core::integrity::sha256_file(zip).map_err(|e| format!("{}: {e}", zip.display()))?;
        if actual != expected {
            return finish(report, Some(update::HASH_MISMATCH.into()));
        }
        report.insert("file".into(), json!("matches the signed SHA-256"));
    }
    if let Some(stage) = &args.stage {
        match update::verify_stage(stage, current, Some(&info.version), &keys) {
            Ok(version) => report.insert("staged_version".into(), json!(version)),
            Err(e) => return finish(report, Some(e)),
        };
    }
    finish(report, None)
}

/// Where `crash.log` goes, once it is known.
static STATE_DIR: OnceLock<PathBuf> = OnceLock::new();

pub fn note_state_dir(dir: &Path) {
    let _ = STATE_DIR.set(dir.to_owned());
}

/// `cli._run_command`'s last `except`: a bug still ends an unattended run with
/// exit code 1, a line (or the object of --json) and an entry in crash.log.
/// Ending pfx ends what it started (`win::Job`).
fn on_panic(info: &std::panic::PanicHookInfo) {
    if let Some(dir) = STATE_DIR.get() {
        let entry = format!("--- {} ---\npfx {}\n{info}\n\n", audit::utc_now_iso(), pfx_app::app_version());
        let logs = dir.join("Logs");
        let _ = std::fs::create_dir_all(&logs)
            .and_then(|()| std::fs::OpenOptions::new().create(true).append(true).open(logs.join("crash.log")))
            .and_then(|mut log| log.write_all(entry.as_bytes()));
    }
    let line = format!("[PortableFix] internal error: {}", info.to_string().replace('\n', " "));
    if std::env::args_os().nth(1).is_some_and(|command| command == "engine") {
        engine::send(&engine::error(None, "internal_error", &line));
        std::process::exit(query::EXIT_ERROR.into());
    }
    let json = std::env::args_os().any(|a| a == "--json");
    query::print(&query::output(json, query::EXIT_ERROR, vec![], &[line]));
    std::process::exit(query::EXIT_ERROR.into());
}

fn main() -> ExitCode {
    std::panic::set_hook(Box::new(on_panic));
    let argv: Vec<String> = std::env::args().skip(1).collect();
    if query::wanted(&argv) {
        return query::run(&argv);
    }
    let args = match parse_args(argv.into_iter()) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("pfx: {e}\n\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match args.command.as_str() {
        "catalog" => catalog(&args),
        "verify" => verify(&args),
        "update-verify" => update_verify(&args).unwrap_or_else(|e| {
            eprintln!("pfx update-verify: {e}");
            ExitCode::FAILURE
        }),
        "plan" | "run" | "check" | "undo" | "engine" => {
            let result = match args.command.as_str() {
                "plan" => plan_cmd(&args).map(|()| ExitCode::SUCCESS),
                "run" => run_cmd(&args),
                "check" => check_cmd(&args),
                "engine" => engine::run(&args),
                _ => undo_cmd(&args),
            };
            result.unwrap_or_else(|e| {
                eprintln!("pfx {}: {e}", args.command);
                ExitCode::FAILURE
            })
        }
        "help" | "--help" | "-h" => {
            out(USAGE);
            ExitCode::SUCCESS
        }
        other => {
            eprintln!("pfx: unknown command {other}\n\n{USAGE}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use pfx_core::catalog::{load_all_modules, LoadPolicy};

    fn action(pick: impl Fn(&ActionDef) -> bool) -> ActionDef {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../Modules");
        let (modules, _) = load_all_modules(&root, None, &LoadPolicy::default());
        modules.into_iter().flat_map(|m| m.actions).find(|a| pick(a)).expect("such an action in the catalog")
    }

    #[test]
    fn an_elevated_process_runs_only_a_verified_catalog() {
        assert!(exec_refusal(true, false).unwrap().contains("this process is elevated"));
        assert_eq!(exec_refusal(true, true), None);
        assert_eq!(exec_refusal(false, true), None);
    }

    #[test]
    fn verified_and_the_exe_folder_are_the_defaults() {
        let args = parse_args(["run", "x"].map(String::from).into_iter()).unwrap();
        assert!(args.verified);
        let exe_dir = std::env::current_exe().unwrap().parent().unwrap().to_path_buf();
        assert_eq!(args.root, pfx_core::temp::resolve(&exe_dir).unwrap());
        let args = parse_args(
            ["run", "x", "--unverified", "--root", "rel", "--state-dir", "st"].map(String::from).into_iter(),
        )
        .unwrap();
        assert!(!args.verified);
        assert!(args.root.is_absolute() && args.root.ends_with("rel"));
        assert!(Path::new(args.state_dir.as_deref().unwrap()).is_absolute());
        // A release build starts nothing from an unverified catalog; a debug (development) build may.
        assert_eq!(exec_refusal(false, false).is_some(), !cfg!(debug_assertions));
    }

    #[test]
    fn a_manifest_of_another_version_is_refused() {
        assert_eq!(version_refusal(Some(pfx_app::app_version())), None);
        for other in [Some("1.0.0"), Some("999.0"), Some("x"), None] {
            assert!(version_refusal(other).unwrap().contains("the signed manifest is of version"));
        }
    }

    #[test]
    fn temp_cleanups_are_no_longer_refused_but_above_safe_still_is() {
        let temp = action(|a| a.id == "user_temp");
        use engine::Backup::{Declined, DeclinedConfirmed, Done};
        assert_eq!(apply_refusal(&temp, None, None, None), None);
        let moderate = action(|a| a.risk == RiskLevel::Moderate && !a.restarts_pc);
        assert!(apply_refusal(&moderate, None, Some(Done), None).unwrap().contains("SAFE"));
        let accepted = Some(RiskLevel::Moderate);
        assert!(apply_refusal(&moderate, accepted, None, Some(Done)).unwrap().contains("restore_point must be given"));
        for point in [Done, Declined, DeclinedConfirmed] {
            assert_eq!(apply_refusal(&moderate, accepted, Some(point), None), None);
        }
        let destructive = action(|a| a.risk == RiskLevel::Destructive && !a.restarts_pc);
        let restarts = action(|a| a.restarts_pc);
        let all = Some(RiskLevel::Destructive);
        assert!(apply_refusal(&destructive, all, None, Some(Done)).unwrap().contains("restore_point must be given"));
        assert!(apply_refusal(&destructive, all, Some(Done), None).unwrap().contains("hive_backup must be given"));
        for hives in [Done, Declined, DeclinedConfirmed].map(Some) {
            for point in [Done, DeclinedConfirmed].map(Some) {
                assert!(apply_refusal(&destructive, accepted, point, hives).unwrap().contains("MODERATE"));
                assert_eq!(apply_refusal(&destructive, all, point, hives), None);
                assert!(apply_refusal(&restarts, all, point, hives).unwrap().contains("restarts Windows"));
            }
            let without = apply_refusal(&destructive, all, Some(Declined), hives);
            assert!(without.unwrap().contains("not run without a restore point"));
        }
    }

    #[test]
    fn in_app_the_root_is_the_folder_above() {
        let root = |exe: &str| default_root(Path::new(exe)).unwrap();
        assert_eq!(root("/stick/PortableFix/App/pfx.exe"), Path::new("/stick/PortableFix"));
        assert_eq!(root("/stick/PortableFix/app/pfx.exe"), Path::new("/stick/PortableFix"));
        assert_eq!(root("/repo/rust/target/debug/pfx.exe"), Path::new("/repo/rust/target/debug"));
        assert_eq!(root("/x/MyApp/pfx.exe"), Path::new("/x/MyApp"));
    }

    #[test]
    fn finding_lines_are_redacted() {
        let finding: Value = pfx_core::pyjson::loads(
            r#"{"id": "net.ip", "severity": "attention", "msg_en": "C:\\Users\\jnovak at 192.168.1.10 SerialNumber : 5CD1234XYZ"}"#,
        )
        .unwrap();
        let redact = |l: &str| redaction::redact_text(l, &[], &[], &[]);
        let line = finding_line(&finding, Some(&redact));
        for secret in ["jnovak", "192.168.1.10", "5CD1234XYZ"] {
            assert!(!line.contains(secret), "{secret} in {line}");
        }
        assert!(line.starts_with("[PortableFix] Finding net.ip: attention - "));
        assert!(finding_line(&finding, None).contains("jnovak"));
    }
}

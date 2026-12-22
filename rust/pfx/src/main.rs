//! `pfx` - PortableFix headless CLI (Rust port, phases 1 and 2a; not shipped).
//!
//!     pfx catalog [--root DIR] [--verified]
//!     pfx plan <action-id> [--mode run|dry-run|check|items|undo] ...   (prints, runs nothing)
//!     pfx run <action-id> [--apply] [--user SID ...] [--item ID]... [--state-dir DIR]
//!     pfx check <action-id> [--user SID ...]
//!     pfx undo <run-id> [--state-dir DIR]
//!     pfx verify [--root DIR]
//!
//! `run` is a DRY-RUN unless `--apply`; phase 2a applies SAFE actions only.
//! An elevated process runs nothing at all (no run, dry-run or check; the
//! elevated broker comes later). Every run writes the audit log Python writes; a real run also
//! writes undo.ps1 like Python. Processes start only in `pfx_core::exec`.

use pfx_core::audit::{self, AuditEntry};
use pfx_core::catalog::load_catalog;
use pfx_core::exec::{self, CancelHandle, RunOptions};
use pfx_core::integrity::{
    check_integrity, parse_manifest_version, release_keys, verified_body, MANIFEST, TARGET_DIRS,
};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::plan::{self, RunContext, TargetUser, POWERSHELL_EXE};
use pfx_core::symptoms;
use pfx_core::value::Value;
use pfx_core::{output, redaction, undo};
use serde_json::json;
use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant};

const USAGE: &str = "usage:
  pfx catalog [--root DIR] [--verified]
  pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID] [--profile PATH]
           [--admin-protection] [--item ID]... [--temp-protect PATH] [--state-dir DIR]
           [--run-id ID] [--root DIR] [--verified] [--script]
  pfx run <action-id> [--apply] [--user SID [--profile PATH] [--admin-protection]] [--item ID]...
          [--state-dir DIR] [--language sk|en] [--redact] [--root DIR] [--verified]
  pfx check <action-id> [--user SID [--profile PATH] [--admin-protection]] [--root DIR] [--verified]
  pfx undo <run-id> [--state-dir DIR]
  pfx verify [--root DIR]

--root is the PortableFix folder (with Modules/ and Data/), default: the current folder.
--verified loads only modules that match the signed Data/SHA256SUMS, from the bytes it hashed.
plan prints the PowerShell a run would start; it never runs anything.
run is a DRY-RUN (the action's preview, if it has one) unless --apply. --apply runs only SAFE
actions and refuses in an elevated process. Logs/, Backups/ go to --state-dir (default: --root).
--redact masks personal data in the lines shown (the audit log keeps the full record).
check prints APPLIED / NOT_APPLIED / UNKNOWN. undo shows a run's undo.ps1; it never runs it.";

#[derive(Default)]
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
    language: String,
    redact: bool,
}

fn parse_args(mut argv: impl Iterator<Item = String>) -> Result<Args, String> {
    let mut args = Args {
        root: PathBuf::from("."),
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
            "--language" => match value(&mut argv, &arg)?.as_str() {
                l @ ("sk" | "en") => args.language = l.into(),
                other => return Err(format!("--language {other}: sk or en")),
            },
            flag if flag.starts_with('-') => return Err(format!("unknown option {flag}")),
            _ if args.action.is_none() && matches!(args.command.as_str(), "plan" | "run" | "check" | "undo") => {
                args.action = Some(arg)
            }
            _ => return Err(format!("unexpected argument {arg}")),
        }
    }
    Ok(args)
}

/// stdout, without the panic println! raises on a closed pipe (`pfx catalog | head`).
fn out(text: &str) {
    let _ = writeln!(std::io::stdout().lock(), "{text}");
}

fn print_json(value: &serde_json::Value) {
    out(&serde_json::to_string_pretty(value).expect("serializable"));
}

fn catalog(args: &Args) -> ExitCode {
    let (modules, mut errors) = load_catalog(&args.root, args.verified, &release_keys());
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

/// The catalog and the (module, action) `args.action` names.
fn find_action(args: &Args) -> Result<(ModuleDef, ActionDef), String> {
    let action_id = args.action.as_deref().ok_or(format!("{} needs an action id", args.command))?;
    let (modules, errors) = load_catalog(&args.root, args.verified, &release_keys());
    for module in modules {
        if let Some(action) = module.actions.iter().find(|a| a.id == action_id).cloned() {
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

fn plan_cmd(args: &Args) -> Result<(), String> {
    let (_, action) = find_action(args)?;
    let action = &action;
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
    };
    let built = match args.mode.as_str() {
        "run" => plan::prepare_plan(action, false, &ctx),
        "dry-run" => plan::prepare_plan(action, true, &ctx),
        "check" => plan::read_only_plan(
            action.check_command.as_deref().ok_or("this action has no check_command")?,
            user.as_ref(),
        ),
        "items" => plan::read_only_plan(
            action.items_command.as_deref().ok_or("this action has no items_command")?,
            user.as_ref(),
        ),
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
        match &built.args {
            Some(a) => out(a.last().expect("script")),
            None => out(&format!("# DRY-RUN: nothing would run. {}", built.display_command)),
        }
        return Ok(());
    }
    print_json(&json!({
        "action": action.id,
        "risk": action.risk,
        "mode": built.mode,
        "executable": built.args.as_ref().map(|_| POWERSHELL_EXE),
        "args": built.args,
        "cleanup_args": built.cleanup_args,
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

/// Why `--apply` must not run this action in phase 2a, if it must not.
fn apply_refusal(action: &ActionDef, elevated: bool) -> Option<String> {
    if action.risk != RiskLevel::Safe {
        return Some(format!(
            "{} is {} - phase 2a applies SAFE actions only (the elevated broker comes later)",
            action.id,
            action.risk.as_str()
        ));
    }
    if elevated {
        return Some("this process is elevated - phase 2a applies changes only without administrator rights".into());
    }
    if action.restarts_pc {
        return Some(format!("{} restarts Windows - not run headless", action.id));
    }
    if ["user_temp", "system_temp"].contains(&action.id.as_str()) {
        return Some(format!("{}: the %TEMP% self-protection is not ported yet", action.id));
    }
    None
}

/// Why pfx must not start this action's PowerShell at all (dry-run, check
/// and item listing included), checked before every `exec::run`.
fn exec_refusal(action: &ActionDef, elevated: bool, verified: bool) -> Option<String> {
    if elevated {
        return Some(
            "this process is elevated - phase 2a runs nothing as an administrator \
             (elevated execution comes with the broker phase)"
                .into(),
        );
    }
    let marker = format!("${}", plan::SCANNERS_LIB_VARIABLE);
    let texts = [Some(&action.command), action.preview_command.as_ref(), action.check_command.as_ref()];
    if verified && texts.into_iter().flatten().chain(action.items_command.as_ref()).any(|t| t.contains(&marker)) {
        // Python copies scanners.ps1 from verified bytes; that copy is not ported.
        return Some(format!(
            "{} loads scanners.ps1, which --verified cannot vouch for yet (the verified copy is phase 2b)",
            action.id
        ));
    }
    None
}

/// The console line for one finding, masked like the command output.
fn finding_line(finding: &Value, redact: Option<exec::Redact>) -> String {
    let text = |k: &str| finding.get(k).and_then(|v| v.as_str()).unwrap_or_default().to_owned();
    let line = format!("[PortableFix] Finding {}: {} - {}", text("id"), text("severity"), text("msg_en"));
    redact.map_or(line.clone(), |r| r(&line))
}

/// `cli._Run.choose_items` for one action: the given ids still listed now.
fn listed_items(action: &ActionDef, user: Option<&TargetUser>, wanted: Vec<String>) -> Result<Vec<String>, String> {
    let listing =
        plan::read_only_plan(action.items_command.as_deref().unwrap_or_default(), user).map_err(|e| e.to_string())?;
    let opts = RunOptions {
        inactivity: Some(Duration::from_secs(120)),
        hard_cap: Some(Duration::from_secs(600)),
        ..Default::default()
    };
    let listed = exec::run(&listing, &opts, &CancelHandle::default(), &mut |_| {});
    if listed.exit_code != 0 {
        return Err(format!("{}: the item list could not be read - skipped.", action.id));
    }
    let present = plan::parse_item_ids(&listed.captured_output);
    let gone: Vec<&str> = wanted.iter().filter(|i| !present.contains(i)).map(String::as_str).collect();
    if !gone.is_empty() {
        out(&format!("[PortableFix] {}: not listed any more, skipped: {}", action.id, gone.join(", ")));
    }
    Ok(wanted.into_iter().filter(|i| present.contains(i)).collect())
}

fn write_items_file(path: &str, ids: &[String]) -> Result<(), String> {
    let path = Path::new(path);
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("could not prepare the run: {e}"))?;
    }
    // UTF-8 without BOM, one id per line (`items.write_items_file`).
    std::fs::write(path, ids.iter().map(|i| format!("{i}\n")).collect::<String>())
        .map_err(|e| format!("could not prepare the run: {e}"))
}

/// One action through the same steps as `cli._Run.run_action`.
fn run_cmd(args: &Args) -> Result<ExitCode, String> {
    let (module, action) = find_action(args)?;
    let user = target_user(args)?;
    let dry_run = !args.apply;
    let elevated = is_elevated();
    if let Some(why) = exec_refusal(&action, elevated, args.verified) {
        return Err(format!("refused: {why}"));
    }
    if args.apply {
        if let Some(why) = apply_refusal(&action, elevated) {
            return Err(format!("refused: {why}"));
        }
    }
    let state_dir = args.state_dir.as_ref().map_or_else(|| args.root.clone(), PathBuf::from);
    let (state_s, app_s) = (state_dir.display().to_string(), args.root.display().to_string());
    let run_id = new_run_id();
    out(&format!("[PortableFix] {} action {}, run {run_id}", if dry_run { "DRY-RUN" } else { "LIVE" }, action.id));
    let mut item_ids = Vec::new();
    if action.items_command.is_some() {
        let wanted = plan::check_ids(&args.items).map_err(|e| e.to_string())?;
        item_ids = if dry_run || wanted.is_empty() { wanted } else { listed_items(&action, user.as_ref(), wanted)? };
        if !dry_run && item_ids.is_empty() {
            out(&format!("[PortableFix] {}: no item (--item) to work on - skipped.", action.id));
            return Ok(ExitCode::from(2));
        }
        write_items_file(&plan::items_file_path(&state_s, &run_id, &action.id), &item_ids)?;
    }
    let ctx = RunContext {
        app_dir: &app_s,
        state_dir: &state_s,
        run_id: &run_id,
        target_user: user.as_ref(),
        temp_protect: None,
        item_ids: &item_ids,
    };
    let prepared = plan::prepare_plan(&action, dry_run, &ctx).map_err(|e| e.to_string())?;
    let check = match (&action.check_command, dry_run) {
        (Some(check), false) => Some(plan::read_only_plan(check, user.as_ref()).map_err(|e| e.to_string())?),
        _ => None,
    };
    let hosts = [audit::hostname()];
    let mask = redaction::local_profile_names(None);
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
    out(&format!("[PortableFix] {} ...", action.id));
    let started = Instant::now();
    // shortcut: no Ctrl+C handler yet (SetConsoleCtrlHandler is phase 2b); a
    // Ctrl+C ends pfx and leaves the PowerShell child running.
    let result = exec::run(&prepared, &opts, &CancelHandle::default(), &mut |line| out(line));
    let mut failed = result.exit_code != 0;

    let mut entry = AuditEntry::new(
        &module.module_id,
        &action.id,
        &prepared.display_command,
        Some(result.exit_code),
        &result.captured_output.join("\n"),
    );
    entry.dry_run = dry_run;
    entry.run_id = run_id.clone();
    entry.risk = action.risk.as_str().into();
    entry.elevated = elevated;
    entry.decision = if result.skipped_applied { "already_applied".into() } else { String::new() };
    entry.items = if action.items_command.is_some() { item_ids.clone() } else { vec![] };
    entry.findings = output::findings(&result.pfjson);
    entry.metrics = output::metrics(&result.pfjson);
    if let Some(u) = &user {
        entry.target_user_sid = u.sid.clone();
    }
    entry.duration_sec = Some(audit::round2(started.elapsed().as_secs_f64()));
    if audit::append_entry(&state_dir, &run_id, &entry).is_err() {
        out("[PortableFix] Could not write the audit log.");
        failed = true;
    }
    for finding in &entry.findings {
        out(&finding_line(finding, opts.redact));
    }
    if !dry_run && !result.skipped_applied {
        let ops_state =
            (!action.ops.is_empty()).then(|| PathBuf::from(plan::ops_state_path(&state_s, &run_id, &action.id)));
        let run = undo::RunResult {
            exit_code: result.exit_code,
            target_user: user.as_ref(),
            ops_state: ops_state.as_deref(),
            item_ids: &item_ids,
            payloads: &result.pfjson,
        };
        let outcome = undo::undo_outcome(&action, &run, &args.language);
        if !outcome.steps.is_empty() || !outcome.irreversible.is_empty() {
            let irreversible: Vec<String> = Some(outcome.irreversible).into_iter().filter(|i| !i.is_empty()).collect();
            if undo::create_undo_script(&state_dir, &run_id, &outcome.steps, &irreversible, &[]).is_err() {
                out("[PortableFix] Could not write undo.ps1.");
                failed = true;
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
    out(&format!("[PortableFix] {}: {status}", action.id));
    let problem = entry.findings.iter().any(|f| f.get("severity").and_then(|v| v.as_str()) != Some("ok"));
    Ok(match (failed, problem) {
        (true, _) => ExitCode::FAILURE,
        (false, true) => ExitCode::from(2),
        _ => ExitCode::SUCCESS,
    })
}

/// `action_service.check_state`: APPLIED / NOT_APPLIED / UNKNOWN.
fn check_cmd(args: &Args) -> Result<ExitCode, String> {
    let (_, action) = find_action(args)?;
    let user = target_user(args)?;
    if let Some(why) = exec_refusal(&action, is_elevated(), args.verified) {
        return Err(format!("refused: {why}"));
    }
    let check = action.check_command.as_deref().ok_or("this action has no check_command")?;
    let check = plan::read_only_plan(check, user.as_ref()).map_err(|e| e.to_string())?;
    let opts = RunOptions {
        inactivity: Some(exec::CHECK_INACTIVITY),
        hard_cap: Some(exec::CHECK_HARD_CAP),
        ..Default::default()
    };
    let result = exec::run(&check, &opts, &CancelHandle::default(), &mut |_| {});
    out(if result.exit_code == 0 { output::parse_check_state(&result.captured_output) } else { "UNKNOWN" });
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
    let path = state_dir.join("Backups").join(run_id).join("undo.ps1");
    let text = std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    out(&format!("# {}", path.display()));
    out(text.strip_prefix('\u{feff}').unwrap_or(&text).trim_end_matches('\n'));
    if args.apply {
        return Err(format!(
            "pfx undo never runs undo.ps1 in phase 2a (it changes the system as an administrator; the broker \
             comes later). Run it yourself: powershell -NoProfile -ExecutionPolicy Bypass -File \"{}\"",
            path.display()
        ));
    }
    Ok(ExitCode::SUCCESS)
}

fn verify(args: &Args) -> ExitCode {
    let keys = release_keys();
    let mismatches = check_integrity(&args.root, &TARGET_DIRS, true, &keys);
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

fn main() -> ExitCode {
    let args = match parse_args(std::env::args().skip(1)) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("pfx: {e}\n\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match args.command.as_str() {
        "catalog" => catalog(&args),
        "verify" => verify(&args),
        "plan" | "run" | "check" | "undo" => {
            let result = match args.command.as_str() {
                "plan" => plan_cmd(&args).map(|()| ExitCode::SUCCESS),
                "run" => run_cmd(&args),
                "check" => check_cmd(&args),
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
    fn an_elevated_process_runs_nothing() {
        let a = action(|a| a.id == "os_info");
        assert!(exec_refusal(&a, true, false).unwrap().contains("elevated"));
        assert!(exec_refusal(&a, true, true).is_some());
        assert_eq!(exec_refusal(&a, false, false), None);
        assert_eq!(exec_refusal(&a, false, true), None);
    }

    #[test]
    fn verified_refuses_actions_that_load_scanners_ps1() {
        let a = action(|a| a.command.contains("$__pfScannersLib"));
        assert!(exec_refusal(&a, false, true).unwrap().contains("scanners.ps1"));
        assert_eq!(exec_refusal(&a, false, false), None);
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

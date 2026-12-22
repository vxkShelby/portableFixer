//! `pfx` - PortableFix headless CLI, phase 1 of the Rust port.
//!
//!     pfx catalog [--root DIR] [--verified]
//!     pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID]
//!              [--profile PATH] [--admin-protection] [--item ID]... [--temp-protect PATH]
//!              [--state-dir DIR] [--run-id ID] [--root DIR] [--verified] [--script]
//!     pfx verify [--root DIR]
//!
//! `plan` only prints what would run. Nothing in this binary starts a
//! process (rust/clippy.toml forbids it), so DRY-RUN is the only mode there is.

use pfx_core::catalog::load_catalog;
use pfx_core::integrity::{
    check_integrity, parse_manifest_version, release_keys, verified_body, MANIFEST, TARGET_DIRS,
};
use pfx_core::model::ActionDef;
use pfx_core::plan::{self, RunContext, TargetUser, POWERSHELL_EXE};
use pfx_core::symptoms;
use serde_json::json;
use std::collections::HashMap;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str = "usage:
  pfx catalog [--root DIR] [--verified]
  pfx plan <action-id> [--mode run|dry-run|check|items|undo] [--user SID] [--profile PATH]
           [--admin-protection] [--item ID]... [--temp-protect PATH] [--state-dir DIR]
           [--run-id ID] [--root DIR] [--verified] [--script]
  pfx verify [--root DIR]

--root is the PortableFix folder (with Modules/ and Data/), default: the current folder.
--verified loads only modules that match the signed Data/SHA256SUMS, from the bytes it hashed.
plan prints the PowerShell a run would start; it never runs anything.";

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
}

fn parse_args(mut argv: impl Iterator<Item = String>) -> Result<Args, String> {
    let mut args =
        Args { root: PathBuf::from("."), mode: "run".into(), run_id: "pfx-plan".into(), ..Default::default() };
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
            flag if flag.starts_with('-') => return Err(format!("unknown option {flag}")),
            _ if args.action.is_none() && args.command == "plan" => args.action = Some(arg),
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

fn plan_cmd(args: &Args) -> Result<(), String> {
    let action_id = args.action.as_deref().ok_or("plan needs an action id")?;
    let (modules, errors) = load_catalog(&args.root, args.verified, &release_keys());
    let action = modules.iter().flat_map(|m| &m.actions).find(|a| a.id == action_id).ok_or_else(|| {
        format!(
            "no action '{action_id}' in the catalog{}",
            if errors.is_empty() { "" } else { " (some modules did not load)" }
        )
    })?;
    let user = match &args.user {
        Some(sid) if plan::is_valid_sid(sid) => Some(TargetUser {
            sid: sid.clone(),
            profile: args.profile.clone(),
            admin_protection: args.admin_protection,
        }),
        Some(sid) => return Err(format!("--user {sid:?} is not a SID (S-1-5-21-...)")),
        None => None,
    };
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
                return Err("per-item and ops: undo are generated from the run's output - not in phase 1".into());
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
        "note": "printed only - pfx phase 1 never executes anything",
    }));
    Ok(())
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
        "plan" => match plan_cmd(&args) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("pfx plan: {e}");
                ExitCode::FAILURE
            }
        },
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

//! `cli.py --preset`: one preset run unattended. The run itself, its gates
//! included, is [`pfx_app::batch`]; here is what `cli._run_command` does first.

use crate::query::{Answer, Query};
use pfx_app::batch::{load_preset, run_batch, Deps, Options, EXIT_OK, EXIT_WARNING};
use pfx_app::settings::load_settings;
use pfx_app::state::resolve_writable_base_dir;
use pfx_core::value::Value;
use std::io::Write;

/// Prints each line as it comes, or with `json` returns them for the object.
pub fn run(query: &Query, name: &str, json: bool) -> Result<Answer, String> {
    // A mistyped --root must not be created by the search for a writable folder.
    if !query.root.is_dir() {
        return Err(format!("--root: no such folder: {}", query.root.display()));
    }
    // The settings are the app's own; --out only moves Logs and Backups.
    let (mut state_dir, _) = resolve_writable_base_dir(&query.root, &|name| std::env::var_os(name))?;
    let settings = load_settings(&state_dir);
    if !query.out.is_empty() {
        state_dir = std::path::absolute(&query.out).map_err(|e| format!("--out: {e}"))?;
        std::fs::create_dir_all(&state_dir).map_err(|e| format!("--out: {}: {e}", state_dir.display()))?;
    }
    let preset = load_preset(name, &settings)?;
    if let Some(why) = crate::exec_refusal(crate::is_elevated(), !query.unverified) {
        return Err(format!("refused: {why}"));
    }

    let mut lines = Vec::new();
    let mut say = |line: &str| {
        if json {
            lines.push(line.to_owned());
        } else {
            // Python's text-mode stdout. A closed pipe must not stop a batch.
            let mut stdout = std::io::stdout().lock();
            let _ = write!(stdout, "{line}\r\n").and_then(|()| stdout.flush());
        }
    };
    let (modules, errors) = crate::load_modules(&query.root, !query.unverified);
    for error in &errors {
        say(&format!("[PortableFix] Module not loaded: {error}"));
    }
    let run_id = crate::new_run_id();
    let mode = if query.live { "LIVE" } else { "DRY-RUN" };
    say(&format!("[PortableFix] {mode} preset {}, run {run_id}", preset.name));
    let options = Options {
        preset: &preset,
        modules: &modules,
        app_dir: &query.root,
        state_dir: &state_dir,
        run_id: &run_id,
        language: query.language.as_deref().unwrap_or(&settings.language),
        live: query.live,
        accept_risk: query.accept_risk,
    };
    let result = run_batch(&options, &Deps::system(&query.root, crate::cancel_handle()), &mut say);

    let field = |name: &str, value| (Value::Str(name.into()), value);
    let mut fields = vec![
        field("run_id", Value::Str(run_id.clone())),
        field("dry_run", Value::Bool(!query.live)),
        field("results", Value::Seq(result.results)),
    ];
    fields.extend(result.findings.map(|findings| field("findings", Value::Seq(findings))));
    let partial = !errors.is_empty() && result.exit_code == EXIT_OK;
    Ok((if partial { EXIT_WARNING } else { result.exit_code }, fields, lines))
}

//! `cli.py --preset` and `--export-preset`. The run itself, its gates
//! included, is [`pfx_app::batch`]; here is what `cli._run_command` does around it.

use crate::query::{print, Answer, App, Query};
use pfx_app::batch::{load_preset, run_batch, Deps, Options, EXIT_OK, EXIT_WARNING};
use pfx_app::settings::Settings;
use pfx_app::state::{open_error, python_file};
use pfx_core::pyjson;
use pfx_core::value::Value;

/// `cli.export_preset`.
pub fn export(name: &str, file: &str, settings: &Settings) -> Result<Answer, String> {
    let preset = load_preset(name, settings)?;
    let text = |s: &String| Value::Str(s.clone());
    let list = |ids: &[String]| Value::Seq(ids.iter().map(text).collect());
    let items = preset.items.iter().map(|(id, picks)| (text(id), list(picks))).collect();
    let fields = [("name", text(&preset.name)), ("actions", list(&preset.action_ids)), ("items", Value::Map(items))];
    let data = Value::Map(fields.into_iter().map(|(key, value)| (Value::Str(key.into()), value)).collect());
    let file = python_file(file);
    let saved = pyjson::dumps_indented_unicode(&data).replace('\n', "\r\n");
    std::fs::write(&file, saved).map_err(|e| open_error(&e, &file))?;
    Ok((EXIT_OK, vec![], vec![format!("[PortableFix] Preset saved: {}", file.display())]))
}

/// Prints each line as it comes, or with `json` returns them for the object.
pub fn run(query: &Query, app: App, json: bool) -> Result<Answer, String> {
    let App { settings, state_dir, storage_fallback } = app;
    // Absolute before it reaches a script (review L5).
    let state_dir = std::path::absolute(&state_dir).map_err(|e| format!("--out: {e}"))?;
    let preset = load_preset(&query.preset, &settings)?;
    if let Some(why) = crate::other_version(&query.root) {
        return Err(format!("refused: {why}"));
    }
    if let Some(why) = crate::exec_refusal(crate::is_elevated(), !query.unverified) {
        return Err(format!("refused: {why}"));
    }

    let mut lines = Vec::new();
    let mut say = |line: &str| {
        if json {
            lines.push(line.to_owned());
        } else {
            print(&format!("{line}\n"));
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
        settings: &settings,
        job_client: &query.job_client,
        storage_fallback,
    };
    let result = run_batch(&options, &Deps::system(&query.root, crate::cancel_handle()), &mut say);

    let field = |name: &str, value| (Value::Str(name.into()), value);
    let mut fields = vec![
        field("run_id", Value::Str(run_id.clone())),
        field("dry_run", Value::Bool(!query.live)),
        field("results", Value::Seq(result.results)),
    ];
    fields.extend(result.findings.map(|findings| field("findings", Value::Seq(findings))));
    fields.extend(result.report.map(|page| field("report", Value::Str(page.display().to_string()))));
    let partial = !errors.is_empty() && result.exit_code == EXIT_OK;
    Ok((if partial { EXIT_WARNING } else { result.exit_code }, fields, lines))
}

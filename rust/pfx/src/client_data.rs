//! `cli.export_visits` and `cli.purge_client_data`: same lines, same exit codes.

use crate::query::{Answer, App, Query, EXIT_ERROR, EXIT_OK};
use pfx_app::state::{open_error, python_file};
use pfx_app::{retention, visits};
use pfx_core::pystr;
use std::path::Path;
use std::time::UNIX_EPOCH;

pub fn visits(query: &Query, App { settings, state_dir, .. }: &App) -> Result<Answer, String> {
    let since = (!query.since.is_empty()).then(|| visits::parse_since(&query.since)).transpose();
    let since = since.map_err(|e| format!("--since: {e}"))?;
    let reports = state_dir.join("Reports");
    let rows = visits::collect_visits(&reports, since.as_deref(), settings.redact_for_client);
    let language = query.language.as_deref().unwrap_or(&settings.language);
    let files = if query.csv.is_empty() && query.html.is_empty() {
        [Some(reports.join("visits.csv")), Some(reports.join("visits.html"))]
    } else {
        [&query.csv, &query.html].map(|file| (!file.is_empty()).then(|| python_file(file)))
    };
    let mut lines = Vec::new();
    for (file, text) in files.into_iter().zip([visits::csv_text, visits::html_text]) {
        let Some(file) = file else { continue };
        if let Err(e) = std::fs::write(&file, text(&rows, language)) {
            lines.push(format!("[PortableFix] {}", open_error(&e, &file)));
            return Ok((EXIT_ERROR, vec![], lines));
        }
        lines.push(format!("[PortableFix] Visits ({}): {}", rows.len(), file.display()));
    }
    Ok((EXIT_OK, vec![], lines))
}

pub fn purge(query: &Query, state_dir: &Path) -> Result<Answer, String> {
    if query.older_than.is_some_and(|days| days < 0) {
        return Err("--older-than: DAYS must be 0 or more".into());
    }
    if query.pc.as_deref().is_some_and(|pc| pystr::strip(pc).is_empty()) {
        // An empty variable in a script, not "every PC".
        return Err("--pc: NAME must not be empty".into());
    }
    let mut lines = Vec::new();
    if retention::bitlocker_unprotected(state_dir) == Some(true) {
        lines.push(
            "[PortableFix] WARNING: this drive is not BitLocker-protected - client data on it is readable by \
             anyone who has it."
                .to_owned(),
        );
    }
    // The m18 actions write to the root of the drive the app runs from.
    let stick_root = query.root.ancestors().last();
    let now = UNIX_EPOCH.elapsed().unwrap_or_default().as_micros() as i64;
    let found = retention::find_artefacts(state_dir, stick_root, query.older_than, query.pc.as_deref(), now);
    lines.extend(found.iter().map(|a| format!("[PortableFix]   {}", retention::describe(a))));
    let total = retention::format_size(found.iter().map(|a| a.size).sum());
    if !query.yes {
        lines.push(format!(
            "[PortableFix] DRY-RUN: {} item(s), {total} would be deleted - add --yes to delete them.",
            found.len()
        ));
        return Ok((EXIT_OK, vec![], lines));
    }
    let (deleted, failed) = retention::purge(&found);
    lines.extend(failed.iter().map(|(path, why)| format!("[PortableFix] Not deleted: {}: {why}", path.display())));
    lines.push(format!("[PortableFix] Deleted {} of {} item(s) ({total} listed).", deleted.len(), found.len()));
    Ok((if failed.is_empty() { EXIT_OK } else { EXIT_ERROR }, vec![], lines))
}

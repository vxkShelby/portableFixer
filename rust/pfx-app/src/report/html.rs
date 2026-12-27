//! The page of a report, `report._render_html`, and the files of a run's
//! report, `report.generate_report` - the same bytes as Python's.
//!
//! The page shows what a client's PC printed. Every value goes through [`esc`]
//! or [`t`]; the CSP in `report_head.html` lets only `report.js` run.

use super::data::{
    build_report_data, change, client_report_paths, format_duration, hive_backup_missing, items, json_text, map,
    module_summary, number, restart_saved, restart_unsaved, run_report_paths, same, str_of, string, succeeded,
    text_file, text_or_empty, truthy, ReportInput, CHECK_RESULTS, UNINSTALL,
};
use crate::branding::decode_logo;
use crate::handoff::{redact_report_data, LocalNames};
use crate::preflight::translate;
use crate::snapshot::{compare_snapshots, Row};
use crate::state::{open_error, os_error};
use pfx_core::audit::iso_utc;
use pfx_core::pystr;
use pfx_core::value::Value;
use std::io;
use std::path::{Path, PathBuf};

const HEAD: &str = include_str!("../../resources/report_head.html");
const CSS: &str = include_str!("../../resources/report.css");
const JS: &str = include_str!("../../resources/report.js");

// --- Texts and values -----------------------------------------------------------

/// `html.escape`.
fn esc(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            c => out.push(c),
        }
    }
    out
}

/// A text of the app, escaped.
fn t(key: &str, language: &str) -> String {
    esc(translate(key, language))
}

/// `str(value.get(key, ""))`.
fn text(value: &Value, key: &str) -> String {
    value.get(key).map(str_of).unwrap_or_default()
}

/// `str(value.get(a) or value.get(b) or default)`.
fn first_of(value: &Value, keys: [&str; 2], default: &str) -> String {
    keys.iter().find_map(|key| truthy(value, key)).map_or_else(|| default.to_owned(), str_of)
}

fn is(value: &Value, key: &str, wanted: &str) -> bool {
    value.get(key).and_then(Value::as_str) == Some(wanted)
}

fn is_map(value: &&Value) -> bool {
    matches!(value, Value::Map(_))
}

/// A decimal comma in Slovak.
fn decimal(text: String, language: &str) -> String {
    if language == "sk" {
        text.replace('.', ",")
    } else {
        text
    }
}

/// The local wall clock of an ISO time and its offset, in seconds.
#[cfg(windows)]
fn wall_clock(text: &str) -> Option<(i64, i64)> {
    let unix = crate::visits::parse_iso(text)?;
    let wall = pfx_core::win::local_time(unix)?;
    Some((wall, wall - unix))
}

/// Only Windows is asked for the local time; elsewhere the page is in UTC.
#[cfg(not(windows))]
fn wall_clock(text: &str) -> Option<(i64, i64)> {
    let (wall, offset) = super::data::from_iso(text)?;
    Some(((wall - offset.unwrap_or(0)).div_euclid(1_000_000), 0))
}

/// The local wall clock as `YYYY-MM-DDTHH:MM:SS+00:00` and its offset in seconds.
fn local(value: Option<&Value>) -> Option<(String, i64)> {
    let (wall, offset) = wall_clock(&str_of(value?))?;
    Some((iso_utc(wall, 0), offset))
}

fn day(iso: &str, language: &str) -> String {
    if language == "sk" {
        format!("{}.{}.{}", &iso[8..10], &iso[5..7], &iso[..4])
    } else {
        iso[..10].to_owned()
    }
}

/// `_format_date`; what is no date is shown as it is.
fn format_date(value: Option<&Value>, language: &str) -> String {
    local(value).map_or_else(|| str_of(value.unwrap_or(&Value::Null)), |(iso, _)| day(&iso, language))
}

/// `_format_timestamp`: local time with its offset.
fn format_timestamp(value: Option<&Value>, language: &str) -> String {
    let Some((iso, offset)) = local(value) else { return str_of(value.unwrap_or(&Value::Null)) };
    let (sign, minutes) = (if offset < 0 { '-' } else { '+' }, offset.abs() / 60);
    format!("{} {} UTC{sign}{:02}:{:02}", day(&iso, language), &iso[11..16], minutes / 60, minutes % 60)
}

/// `_exit_text`: the app's own codes in words.
fn exit_text(code: &Value, language: &str) -> String {
    let key = match code {
        Value::Int(-2) => "report_exit_timeout",
        Value::Int(-3) => "report_exit_cancelled",
        Value::Int(-4) => "report_exit_no_powershell",
        _ => return translate("report_exit", language).replace("{code}", &str_of(code)),
    };
    translate(key, language).to_owned()
}

/// `_format_action_duration`.
fn action_duration(seconds: f64, language: &str) -> String {
    if seconds < 60.0 {
        return decimal(format!("{seconds:.1} s"), language);
    }
    match seconds as i128 {
        s @ ..3600 => format!("{} min {} s", s / 60, s % 60),
        s => format!("{} h {:02} min", s / 3600, s % 3600 / 60),
    }
}

/// `_command_preview`: the first 80 characters, on one line.
fn command_preview(command: &str) -> String {
    let line = pystr::collapse_whitespace(command);
    match line.char_indices().nth(80) {
        Some((end, _)) => format!("{}\u{2026}", line[..end].trim_end_matches(pystr::is_space)),
        None => line,
    }
}

/// `_output_excerpt`: the first 200 and the last 50 lines of a long output.
fn output_excerpt(output: &str, language: &str) -> String {
    const HEAD_LINES: usize = 200;
    const TAIL_LINES: usize = 50;
    let lines = pystr::splitlines(output);
    let Some(omitted) = lines.len().checked_sub(HEAD_LINES + TAIL_LINES).filter(|n| *n > 0) else {
        return esc(output);
    };
    let marker = t("report_lines_omitted", language).replace("{count}", &omitted.to_string());
    let (head, tail) = (&lines[..HEAD_LINES], &lines[lines.len() - TAIL_LINES..]);
    format!("{}\n<em>{marker}</em>\n{}", esc(&head.join("\n")), esc(&tail.join("\n")))
}

/// `f"{value:g}"` of a finite number.
fn general(value: f64) -> String {
    let scientific = format!("{value:.5e}");
    let (mantissa, exponent) = scientific.split_once('e').expect("{:e} has an exponent");
    let exponent: i32 = exponent.parse().expect("{:e} exponent is an integer");
    let trim = |text: &str| {
        if text.contains('.') { text.trim_end_matches('0').trim_end_matches('.') } else { text }.to_owned()
    };
    if (-4..6).contains(&exponent) {
        trim(&format!("{value:.*}", (5 - exponent) as usize))
    } else {
        format!("{}e{}{:02}", trim(mantissa), if exponent < 0 { '-' } else { '+' }, exponent.abs())
    }
}

/// `_trend_number`.
fn trend_number(value: Option<&Value>, language: &str) -> String {
    match value {
        Some(Value::Int(i)) => i.to_string(),
        Some(Value::Float(f)) if f.is_finite() => decimal(general(*f), language),
        Some(value @ Value::Float(_)) => str_of(value),
        _ => "?".into(),
    }
}

// --- The customer's page ----------------------------------------------------------

/// `_render_branding`. The logo is checked again: the data may come from a
/// report.json edited by hand.
fn branding(brand: Option<&Value>, language: &str) -> String {
    let Some(brand) = brand else { return String::new() };
    let company = esc(&text_or_empty(brand, "company"));
    let logo = decode_logo(brand.get("logo")).map_or_else(String::new, |(mime, encoded)| {
        format!(r#"<img class="brand-logo" src="data:{mime};base64,{encoded}" alt="{company}">"#)
    });
    let mut lines = Vec::new();
    if !company.is_empty() {
        lines.push(format!("<strong>{company}</strong>"));
    }
    if let Some(id) = truthy(brand, "company_id") {
        lines.push(format!("{}: {}", t("report_branding_company_id", language), esc(&str_of(id))));
    }
    if let Some(contact) = truthy(brand, "contact") {
        lines.push(format!(r#"<span class="brand-contact">{}</span>"#, esc(&str_of(contact))));
    }
    if logo.is_empty() && lines.is_empty() {
        return String::new();
    }
    let lines = if lines.is_empty() {
        String::new()
    } else {
        format!(r#"<div class="brand-text">{}</div>"#, lines.join("<br>"))
    };
    format!(r#"<header class="brand">{logo}{lines}</header>"#)
}

/// `_seconds`.
fn seconds(work: &Value, key: &str) -> i128 {
    work.get(key).and_then(Value::as_int).unwrap_or(0).max(0)
}

/// `_work_time_text`.
fn work_time(work: &Value, language: &str) -> String {
    let timed = |key: &str, field| t(key, language).replace("{time}", &format_duration(seconds(work, field)));
    let mut parts = Vec::new();
    if seconds(work, "batch_count") != 0 {
        parts.push(timed("report_work_batches", "batch_seconds"));
    }
    let running = truthy(work, "timer_running").is_some();
    if seconds(work, "timer_seconds") != 0 || running {
        let mut timer = timed("report_work_timer", "timer_seconds");
        if running {
            timer += &format!(" ({})", t("report_work_timer_running", language));
        }
        parts.push(timer);
    }
    parts.join(" &middot; ")
}

/// `_render_facts`: for whom, which device, who did the work and how long.
fn facts(data: &Value, job: &Value, language: &str) -> String {
    let device = [text_or_empty(data, "hostname"), text_or_empty(data, "os")];
    let device = device.into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(", ");
    let rows = [
        ("report_job_client", esc(&text_or_empty(job, "client")), ""),
        ("report_device", esc(&device), ""),
        ("report_job_technician", esc(&text_or_empty(job, "technician")), ""),
        ("report_work_time", work_time(data.get("work_time").unwrap_or(&Value::Null), language), ""),
        ("report_job_note", esc(&text_or_empty(job, "note")), r#" class="wide""#),
    ];
    let rows = rows.iter().filter(|(_, value, _)| !value.is_empty());
    let rows: String =
        rows.map(|(key, value, css)| format!("<dt>{}</dt><dd{css}>{value}</dd>", t(key, language))).collect();
    format!(r#"<dl class="facts">{rows}</dl>"#)
}

/// `_is_preview_run`: only then may the page say that nothing was changed.
fn is_preview_run(data: &Value) -> bool {
    let mut actions = items(data, "actions").iter().filter(is_map).peekable();
    let changed = |event: &Value| {
        (is(event, "kind", "restore_point") || is(event, "kind", "hive_backup"))
            && succeeded(event)
            && truthy(event, "dry_run").is_none()
    };
    actions.peek().is_some()
        && actions.all(|action| truthy(action, "dry_run").is_some())
        && !items(data, "events").iter().any(changed)
}

fn banners(data: &Value, language: &str) -> String {
    let mut out = String::new();
    if is_preview_run(data) {
        out += &format!(r#"<div class="banner preview" role="note">{}</div>"#, t("report_preview_banner", language));
    }
    if truthy(data, "redacted").is_some() {
        out += &format!(
            r#"<div class="banner redacted" role="note"><strong>{}</strong> &mdash; {}</div>"#,
            t("report_redacted", language),
            t("report_redacted_detail", language)
        );
    }
    out
}

/// `_restart_labels`: action ids; before schema 1 the whole actions.
fn restart_labels(data: &Value) -> Vec<String> {
    let label = |item: &Value| match item {
        Value::Map(_) => first_of(item, ["label", "action_id"], "?"),
        id => {
            let same_id = |action: &&Value| same(action.get("action_id").unwrap_or(&Value::Null), id);
            let action = items(data, "actions").iter().filter(is_map).rev().find(same_id);
            str_of(action.and_then(|a| truthy(a, "label")).unwrap_or(id))
        }
    };
    items(data, "requires_restart").iter().map(label).collect()
}

/// `_render_attention`: what the client must do or know first.
fn attention(data: &Value, restart: &[String], language: &str) -> String {
    let mut rows = String::new();
    if !restart.is_empty() {
        rows += &format!(
            r##"<li><span aria-hidden="true">&#9888;</span> <a href="#pf-h-restart">{}</a>: {}</li>"##,
            t("report_requires_restart", language),
            esc(&restart.join(", "))
        );
    }
    let counted = |key, count: usize| t(key, language).replace("{count}", &count.to_string());
    let failed = items(data, "actions").iter().filter(|a| is_map(a) && !succeeded(a)).count();
    if failed > 0 {
        rows += &format!(r##"<li><a href="#pf-h-failed">{}</a></li>"##, counted("report_attention_failed", failed));
    }
    let recommended = data.get("client_summary").map_or(0, |summary| items(summary, "recommended").len());
    if recommended > 0 {
        rows += &format!("<li>{}</li>", counted("report_attention_recommended", recommended));
    }
    if items(data, "restore_points").iter().any(|p| is_map(&p) && truthy(p, "created").is_none()) {
        rows += &format!(
            r#"<li>{}: <span class="rp-fail">{}</span></li>"#,
            t("report_restore_point", language),
            t("report_rp_failed", language)
        );
    }
    if rows.is_empty() {
        return rows;
    }
    format!(
        r#"<section class="attention" aria-labelledby="pf-h-attention"><h2 id="pf-h-attention">{}</h2><ul>{rows}</ul></section>"#,
        t("report_attention", language)
    )
}

/// `_render_client_summary`: found, fixed, recommended, failed.
fn client_summary(data: &Value, language: &str) -> String {
    let Some(summary @ Value::Map(_)) = data.get("client_summary") else { return String::new() };
    let found = |row: &Value| {
        let severity = text(row, "severity");
        let word = if matches!(severity.as_str(), "attention" | "critical") {
            t(&format!("health_state_{severity}"), language)
        } else {
            String::new()
        };
        format!(r#"<span class="sev {}">{word}</span> {}"#, esc(&severity), esc(&text(row, "message")))
    };
    let action = |row: &Value| esc(&first_of(row, ["label", "action_id"], ""));
    let column = |name: &str, rows: Vec<String>| {
        let rows: String = rows.iter().map(|row| format!("<li>{row}</li>")).collect();
        let body = if rows.is_empty() {
            format!(r#"<p class="empty">{}</p>"#, t(&format!("report_summary_none_{name}"), language))
        } else {
            format!("<ul>{rows}</ul>")
        };
        format!("<div><h3>{}</h3>{body}</div>", t(&format!("report_summary_{name}"), language))
    };
    let rows = |key| items(summary, key).iter().filter(is_map);
    let failed = items(data, "actions").iter().filter(is_map);
    let failed = failed.filter(|a| !succeeded(a) && truthy(a, "dry_run").is_none());
    format!(
        r#"<section class="client-summary" aria-labelledby="pf-h-summary"><h2 id="pf-h-summary">{}</h2><div class="cols">{}{}{}{}</div></section>"#,
        t("report_client_summary", language),
        column("found", rows("found").map(found).collect()),
        column("fixed", rows("fixed").map(action).collect()),
        column("recommended", rows("recommended").map(action).collect()),
        column("failed", failed.map(action).collect())
    )
}

/// `_render_health_tiles`: a symbol and a word, never colour alone.
fn health_tiles(areas: Option<&Value>, language: &str) -> String {
    let Some(Value::Map(areas)) = areas.filter(|areas| areas.is_truthy()) else { return String::new() };
    let tile = |(area, state): &(Value, Value)| {
        let (state, symbol) = match state.as_str() {
            Some("ok") => ("ok", "✓"),
            Some("attention") => ("attention", "!"),
            Some("critical") => ("critical", "✕"),
            _ => ("unknown", "?"),
        };
        format!(
            r#"<div class="tile {state}"><span class="area">{}</span><span class="state"><span aria-hidden="true">{symbol}</span> {}</span></div>"#,
            t(&format!("health_area_{}", str_of(area)), language),
            t(&format!("health_state_{state}"), language)
        )
    };
    format!(r#"<div class="tiles">{}</div>"#, areas.iter().map(tile).collect::<String>())
}

/// `_render_snapshot_table`; empty when free space would be its only row.
fn snapshot_table(before: &Value, after: &Value, language: &str) -> String {
    let rows = compare_snapshots(before, after);
    if rows.iter().all(|row| row.key == "free_gb") {
        return String::new();
    }
    let change = |row: &Row| {
        let (Some(delta), Some(trend)) = (&row.delta, row.trend) else {
            return r#"<td class="n delta">?</td>"#.to_owned();
        };
        let mark = |symbol, key| {
            format!(r#"<span aria-hidden="true">{symbol} </span><span class="sr-only">{}: </span>"#, t(key, language))
        };
        let mark = match trend {
            "good" => mark("&#10003;", "snapshot_improved"),
            "bad" => mark("!", "snapshot_worsened"),
            _ => String::new(),
        };
        format!(r#"<td class="n delta {trend}">{mark}{}</td>"#, esc(delta))
    };
    let body: String = rows
        .iter()
        .map(|row| {
            format!(
                r#"<tr><th scope="row">{}</th><td class="n">{}</td><td class="n">{}</td>{}</tr>"#,
                t(row.label_key, language),
                esc(&row.before),
                esc(&row.after),
                change(row)
            )
        })
        .collect();
    let note = if rows.iter().any(|row| row.lower_bound) {
        format!(r#"<p class="snap-note">{}</p>"#, t("snapshot_lower_bound_note", language))
    } else {
        String::new()
    };
    format!(
        concat!(
            r#"<section aria-labelledby="pf-h-snapshot"><h3 id="pf-h-snapshot">{}</h3>"#,
            r#"<div class="table-wrap"><table class="summary snapshot"><thead><tr>"#,
            r#"<th scope="col">{}</th><th scope="col" class="n">{}</th><th scope="col" class="n">{}</th>"#,
            r#"<th scope="col" class="n">{}</th></tr></thead><tbody>{}</tbody></table></div>{}</section>"#
        ),
        t("snapshot_heading", language),
        t("snapshot_col_metric", language),
        t("snapshot_col_before", language),
        t("snapshot_col_after", language),
        t("snapshot_col_change", language),
        body,
        note
    )
}

/// The state of the PC: the table, or a line with the free space.
fn snapshot_state(data: &Value, language: &str) -> String {
    let side = |key| data.get(key).unwrap_or(&Value::Null);
    let (before, after) = (side("snapshot_before"), side("snapshot_after"));
    let table = snapshot_table(before, after, language);
    if !table.is_empty() {
        return table;
    }
    let free = |snapshot: &Value| snapshot.get("free_gb").cloned().unwrap_or(Value::Null);
    let shown = |value: &Value| match value {
        Value::Null => "?".to_owned(),
        value => esc(&decimal(str_of(value), language)),
    };
    let (before, after) = (free(before), free(after));
    let delta = change(&after, &before).map_or_else(String::new, |diff| {
        let sign = if number(&diff).is_some_and(|d| d >= 0.0) { "+" } else { "" };
        format!(" ({sign}{} GB)", decimal(str_of(&diff), language))
    });
    format!(
        r#"<p class="meta">{}: {} GB &rarr; {} GB{delta}</p>"#,
        t("report_free_space", language),
        shown(&before),
        shown(&after)
    )
}

/// `_recorded_note`.
fn recorded_note(form: &Value, language: &str) -> String {
    let Some(timestamp) = truthy(form, "timestamp") else { return String::new() };
    let when = esc(&format_timestamp(Some(timestamp), language));
    format!(r#"<p class="form-note">{}: {when}</p>"#, t("report_form_recorded", language))
}

/// `_render_intake`: the state the PC was received in.
fn intake(form: &Value, language: &str) -> String {
    let flags = items(form, "condition_labels").iter().map(str_of).collect::<Vec<_>>().join(", ");
    let condition = [flags, text_or_empty(form, "condition")];
    let condition = condition.into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join("; ");
    let mut backup = esc(&text_or_empty(form, "backup_label"));
    if !backup.is_empty() && is(form, "backup", "waiver") {
        // The client took the risk of data loss.
        backup = format!("<strong>{backup}</strong>");
    }
    let rows = [
        ("report_intake_problem", esc(&text_or_empty(form, "problem"))),
        ("report_intake_condition", esc(&condition)),
        ("report_intake_accessories", esc(&text_or_empty(form, "accessories"))),
        ("report_intake_backup", backup),
        ("report_intake_password", esc(&text_or_empty(form, "password_handling_label"))),
    ];
    let rows = rows.iter().filter(|(_, value)| !value.is_empty());
    let rows: String = rows.map(|(key, value)| format!("<dt>{}</dt><dd>{value}</dd>", t(key, language))).collect();
    if rows.is_empty() {
        return rows;
    }
    format!(
        r#"<section aria-labelledby="pf-h-intake"><h2 id="pf-h-intake">{}</h2><dl class="form">{rows}</dl>{}</section>"#,
        t("report_intake_heading", language),
        recorded_note(form, language)
    )
}

/// `_render_outtake`: the hand-over check, and who took the PC when.
fn outtake(form: &Value, language: &str) -> String {
    let check = |check: &Value| {
        let result = text_or_empty(check, "result");
        let css = if CHECK_RESULTS.contains(&result.as_str()) {
            format!(r#" class="check-{result}""#)
        } else {
            String::new()
        };
        format!(
            r#"<tr><th scope="row">{}</th><td{css}>{}</td></tr>"#,
            esc(&first_of(check, ["label", "key"], "?")),
            esc(&first_of(check, ["result_label", "result"], ""))
        )
    };
    let checks: String = items(form, "checks").iter().filter(is_map).map(check).collect();
    let mut body = String::new();
    if !checks.is_empty() {
        body += &format!(
            concat!(
                r#"<div class="table-wrap"><table class="summary snapshot"><thead><tr>"#,
                r#"<th scope="col">{}</th><th scope="col">{}</th></tr></thead><tbody>{}</tbody></table></div>"#
            ),
            t("report_outtake_col_check", language),
            t("report_outtake_col_result", language),
            checks
        );
    }
    if let Some(handed_to) = truthy(form, "handed_to") {
        let when = truthy(form, "handed_at").map_or_else(String::new, |at| format!(" &middot; {}", esc(&str_of(at))));
        body += &format!(
            r#"<dl class="form"><dt>{}</dt><dd><strong>{}</strong>{when}</dd></dl>"#,
            t("report_outtake_handed_to", language),
            esc(&str_of(handed_to))
        );
    }
    if body.is_empty() {
        return body;
    }
    format!(
        r#"<section aria-labelledby="pf-h-outtake"><h2 id="pf-h-outtake">{}</h2>{body}{}</section>"#,
        t("report_outtake_heading", language),
        recorded_note(form, language)
    )
}

/// `_render_handover`: received and handed back, with lines to sign.
fn handover(data: &Value, language: &str) -> String {
    let form = |key| data.get(key).unwrap_or(&Value::Null);
    let (received, returned) = (intake(form("intake"), language), outtake(form("outtake"), language));
    if received.is_empty() && returned.is_empty() {
        return String::new();
    }
    let half = |section: String, name: &str| {
        if !section.is_empty() {
            return section;
        }
        format!(
            r#"<section aria-labelledby="pf-h-{name}"><h2 id="pf-h-{name}">{}</h2><p class="empty">{}</p></section>"#,
            t(&format!("report_{name}_heading"), language),
            t("report_not_recorded", language)
        )
    };
    format!(
        r#"<div class="handover">{}{}</div><div class="handover sign"><p>{}</p><p>{}</p></div>"#,
        half(received, "intake"),
        half(returned, "outtake"),
        t("report_sign_technician", language),
        t("report_sign_client", language)
    )
}

// --- The technical record -----------------------------------------------------------

/// `_open_details`: a long section the reader can fold away.
fn open_details(id: &str, heading: &str) -> String {
    format!(r#"<details class="sec" open><summary><h3 id="{id}">{heading}</h3></summary>"#)
}

/// `_restore_point_text`.
fn restore_point_text(point: &Value, language: &str) -> String {
    let when = esc(&format_timestamp(point.get("timestamp"), language));
    let panel = truthy(point, "panel").is_some();
    let mut title = t("report_restore_point", language);
    if panel {
        // A panel's point guarded that one change, not the batch.
        title += &format!(" ({})", esc(&first_of(point, ["subject_label", "subject"], "?")));
    }
    if truthy(point, "created").is_some() {
        let sequence = point.get("sequence").and_then(Value::as_int);
        let sequence = sequence.map_or_else(String::new, |n| format!(" (#{n})"));
        return format!("{title}: {}{sequence} ({when})", t("report_rp_created", language));
    }
    let decision = match point.get("decision").and_then(Value::as_str) {
        Some("proceed") => format!(" &mdash; {}", t("report_rp_proceeded", language)),
        Some("skip") => format!(" &mdash; {}", t(skipped_key(panel), language)),
        _ => String::new(),
    };
    format!(r#"{title}: <span class="rp-fail">{}</span> ({when}){decision}"#, t("report_rp_failed", language))
}

/// A panel's "No" stopped that one change; the batch's "No" skipped its
/// high-risk actions and ran the rest.
fn skipped_key(panel: bool) -> &'static str {
    if panel {
        "report_rp_skipped_panel"
    } else {
        "report_rp_skipped"
    }
}

/// `_render_target_user`: whose profile the per-user settings went to.
fn target_user(target: &Value, language: &str) -> String {
    let user = first_of(target, ["user", "sid"], "");
    if user.is_empty() {
        return user;
    }
    let mut out = format!("<br>\n{}: <strong>{}</strong>", t("report_target_user", language), esc(&user));
    let sid = text_or_empty(target, "sid");
    if !sid.is_empty() && sid != user {
        out += &format!(" ({})", esc(&sid));
    }
    let note = match target.get("status").and_then(Value::as_str) {
        Some("different") => "report_target_user_differs",
        Some("ambiguous" | "no_user") => "report_target_user_unsure",
        _ => return out,
    };
    out + " &mdash; " + &t(note, language)
}

/// `_render_failed_list`.
fn failed_list(actions: &[Value], language: &str) -> String {
    let failed: Vec<String> = actions
        .iter()
        .zip(1..)
        .filter(|(action, _)| !succeeded(action))
        .map(|(action, i)| {
            format!(
                r##"<li><a href="#action-{i}">{}</a><span class="mod">{} &middot; {}</span></li>"##,
                esc(&text(action, "label")),
                esc(&text(action, "module_id")),
                esc(&exit_text(action.get("exit_code").unwrap_or(&Value::Null), language))
            )
        })
        .collect();
    if failed.is_empty() {
        return String::new();
    }
    format!(
        r#"<section aria-labelledby="pf-h-failed"><h3 id="pf-h-failed">{} ({})</h3><ol class="failed-list">{}</ol></section>"#,
        t("report_failed_actions", language),
        failed.len(),
        failed.concat()
    )
}

/// What follows the app's own English `sentence` at the start of an event's
/// output; the whole output when it starts otherwise. `spaced`: white space
/// alone may end the sentence too.
fn after_sentence<'a>(output: &'a str, sentence: &str, spaced: bool) -> &'a str {
    let trim = |text: &'a str| text.trim_start_matches(pystr::is_space);
    let Some(rest) = trim(output).strip_prefix(sentence) else { return output };
    if let Some(reason) = rest.strip_prefix(':') {
        return trim(reason);
    }
    let end = rest.strip_prefix('.').map(trim);
    match end {
        Some("") => "",
        _ if spaced && rest.starts_with(pystr::is_space) => trim(rest),
        _ if matches!(rest, "" | "\n") => rest,
        _ => output,
    }
}

/// `_protected_reason`: the code at the end, "(gpu_driver).", in words.
fn protected_reason(output: &str, language: &str) -> String {
    let code = || {
        let text = output.trim_end_matches(pystr::is_space);
        let (_, code) = text.strip_suffix('.').unwrap_or(text).strip_suffix(')')?.rsplit_once('(')?;
        let valid = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_';
        (!code.is_empty() && code.bytes().all(valid)).then_some(code)
    };
    let Some(code) = code() else { return String::new() };
    let key = format!("uninstaller_protected_{code}");
    let shown = translate(&key, language);
    if shown == key { code } else { shown }.to_owned()
}

/// `_render_resume_event`: None when it is not one of them.
fn resume_event(event: &Value, label: &str, risk: &str, language: &str) -> Option<String> {
    let t = |key| t(key, language);
    let output = text_or_empty(event, "output");
    let labels = items(event, "action_labels").iter().map(str_of).collect::<Vec<_>>().join(", ");
    let actions = esc(if labels.is_empty() { &output } else { &labels });
    Some(match event.get("kind")?.as_str()? {
        "restart_pending" => {
            let state = if output.contains("restarts Windows immediately") {
                "report_restart_immediate"
            } else {
                "report_restart_batch_stopped"
            };
            let rest = if restart_saved(&output).is_some() {
                format!(r#"<div class="warn-text">{}: {actions}</div>"#, t("report_restart_saved"))
            } else if restart_unsaved(&output).is_some() {
                format!(
                    r#"<div class="warn-text"><span class="rp-fail">{}</span>: {actions}</div>"#,
                    t("report_restart_not_saved")
                )
            } else {
                String::new()
            };
            format!("{}: <strong>{label}</strong>{risk} &mdash; {}{rest}", t("report_restart_pending"), t(state))
        }
        "resumed_after_reboot" => {
            let after = if truthy(event, "subject").is_some() {
                format!(" ({} <strong>{label}</strong>)", t("report_resumed_after"))
            } else {
                String::new()
            };
            format!("{}{after}: {actions}", t("report_resumed"))
        }
        "resume_skipped" => format!(r#"<span class="rp-fail">{}</span>: {actions}"#, t("report_resume_skipped")),
        "resume_declined" => format!("{}: {actions}", t("report_resume_declined")),
        "resume_hive_backup_missing" => format!(
            r#"<span class="rp-fail">{}</span>: {}"#,
            t("report_resume_hive_missing"),
            esc(hive_backup_missing(&output).unwrap_or(&output))
        ),
        _ => return None,
    })
}

/// `_render_event`.
fn event_row(event: &Value, language: &str) -> String {
    let t = |key| t(key, language);
    let kind = event.get("kind").unwrap_or(&Value::Null);
    let subject = text_or_empty(event, "subject");
    let output = text_or_empty(event, "output");
    let decision = event.get("decision").and_then(Value::as_str).unwrap_or("");
    let panel = subject.starts_with('_');
    let ok = succeeded(event);
    if kind.as_str() == Some("restore_point") {
        let field = |key| event.get(key).cloned().unwrap_or(Value::Null);
        let point = map([
            ("timestamp", field("timestamp")),
            ("created", Value::Bool(ok)),
            ("sequence", field("restore_point_sequence")),
            ("subject", string(subject)),
            ("subject_label", field("subject_label")),
            ("panel", Value::Bool(panel)),
        ]);
        let reason = if ok { "" } else { after_sentence(&output, "System Restore Point creation failed", true) };
        let reason =
            if reason.is_empty() { String::new() } else { format!(r#"<div class="warn-text">{}</div>"#, esc(reason)) };
        return format!("<li>{}{reason}</li>", restore_point_text(&point, language));
    }
    let label = esc(&first_of(event, ["subject_label", "subject"], "?"));
    let risk = truthy(event, "risk")
        .map_or_else(String::new, |risk| format!(r#" <span class="mod">[{}]</span>"#, esc(&str_of(risk))));
    let quote = truthy(event, "warning_text").map_or_else(String::new, |warning| {
        format!(r#"<div class="warn-text">&bdquo;{}&ldquo;</div>"#, esc(&str_of(warning)))
    });
    let body = match kind.as_str().unwrap_or("") {
        "restore_point_decision" => {
            let key = if decision == "proceed" { "report_rp_proceeded" } else { skipped_key(panel) };
            let label = if panel { format!(" ({label})") } else { String::new() };
            format!("{}{label}: {}", t("report_restore_point"), t(key))
        }
        "not_run_closing" => format!("{}: <strong>{label}</strong>", t("report_not_run_closing")),
        "risk_declined" => format!("{}: <strong>{label}</strong>{risk}{quote}", t("report_declined")),
        // "Ignore" on the warning; the text quoted lists the programs.
        "running_programs_decision" => {
            format!("{}: <strong>{label}</strong>{risk}{quote}", t("report_running_proceeded"))
        }
        "protected_program" => {
            let name = subject.strip_prefix(UNINSTALL).unwrap_or(&subject);
            let reason = protected_reason(&output, language);
            let reason =
                if reason.is_empty() { reason } else { format!(r#" <span class="mod">({})</span>"#, esc(&reason)) };
            let name = esc(if name.is_empty() { "?" } else { name });
            format!("{}: <strong>{name}</strong>{reason}", t("report_protected_program"))
        }
        "hive_backup" => {
            let (state, sentence) = if ok {
                (t("report_hive_saved"), "Registry hive backup saved")
            } else {
                (format!(r#"<span class="rp-fail">{}</span>"#, t("report_hive_failed")), "Registry hive backup failed")
            };
            let before = if subject.is_empty() {
                String::new()
            } else {
                let before = t("report_hive_before").replace("{action}", &label);
                format!(r#" <span class="mod">{before}</span>"#)
            };
            let detail = after_sentence(&output, sentence, false);
            let detail = if detail.is_empty() {
                String::new()
            } else {
                format!(r#"<div class="warn-text">{}</div>"#, esc(detail))
            };
            format!("{}: {state}{before}{detail}", t("report_hive_backup"))
        }
        "hive_backup_decision" => {
            let key = if decision == "proceed" { "report_hive_proceeded" } else { "report_hive_skipped" };
            format!("{}: {}", t("report_hive_backup"), t(key))
        }
        "batch_review" => {
            let (key, css) = match decision {
                "confirmed" => ("report_review_confirmed", ""),
                "override" => ("report_review_override", r#" class="rp-fail""#),
                _ => ("report_review_cancelled", ""),
            };
            let hive =
                matches!(decision, "confirmed" | "override") && output.contains("Full registry hive backup requested");
            let hive = if hive { format!(" &mdash; {}", t("report_review_hive_requested")) } else { String::new() };
            format!("{}: <span{css}>{}</span>{hive}{quote}", t("report_review"), t(key))
        }
        "integrity_guard" => format!(r#"<span class="rp-fail">{}</span>"#, t("report_integrity_guard")),
        // An unknown event is shown rather than dropped.
        _ => resume_event(event, &label, &risk, language)
            .unwrap_or_else(|| format!("{}: {}", esc(&str_of(kind)), esc(&text(event, "output")))),
    };
    let when = esc(&format_timestamp(event.get("timestamp"), language));
    format!(r#"<li><span class="ts">{when}</span>{body}</li>"#)
}

/// `_render_safety_section`.
fn safety_section(events: &[Value], language: &str) -> String {
    if events.is_empty() {
        return String::new();
    }
    format!(
        r#"<section aria-labelledby="pf-h-safety">{}<ul class="events">{}</ul></details></section>"#,
        open_details("pf-h-safety", &t("report_safety_heading", language)),
        events.iter().map(|event| event_row(event, language)).collect::<String>()
    )
}

/// `_render_module_summary`.
fn module_table(rows: &[Value], language: &str) -> String {
    if rows.is_empty() {
        return String::new();
    }
    let category = |row: &Value| {
        let raw = text(row, "category");
        let key = format!("category_{}", raw.to_lowercase());
        let name = translate(&key, language);
        esc(if name == key { &raw } else { name })
    };
    let number = |row: &Value, key: &str, css: &str| {
        let zero = if row.get(key).is_some_and(|n| same(n, &Value::Int(0))) { " zero" } else { "" };
        format!(r#"<td class="n {css}{zero}">{}</td>"#, esc(&text(row, key)))
    };
    let row = |row: &Value| {
        format!(
            r#"<tr><td>{}</td><td class="cat">{}</td><td class="n">{}</td>{}{}{}</tr>"#,
            esc(&text(row, "module_id")),
            category(row),
            esc(&text(row, "total")),
            number(row, "ok", "ok-n"),
            number(row, "failed", "fail-n"),
            number(row, "dry_run", "dry-n")
        )
    };
    format!(
        concat!(
            r#"<section aria-labelledby="pf-h-modules">{}<div class="table-wrap"><table class="summary"><thead><tr>"#,
            r#"<th scope="col">{}</th><th scope="col">{}</th><th scope="col" class="n">{}</th>"#,
            r#"<th scope="col" class="n">{}</th><th scope="col" class="n">{}</th><th scope="col" class="n">{}</th>"#,
            r#"</tr></thead><tbody>{}</tbody></table></div></details></section>"#
        ),
        open_details("pf-h-modules", &t("report_by_module", language)),
        t("report_col_module", language),
        t("report_col_category", language),
        t("report_col_total", language),
        t("report_chip_ok", language),
        t("report_chip_failed", language),
        t("report_chip_dry_run", language),
        rows.iter().map(row).collect::<String>()
    )
}

/// Since the last visit: the runs compared, new autostart entries, changes undone.
fn comparison(data: &Value, language: &str) -> String {
    let t = |key| t(key, language);
    let mut out = String::new();
    if let Some(compared) = truthy(data, "previous_comparison") {
        let delta = match compared.get("free_gb_delta") {
            Some(delta @ (Value::Int(_) | Value::Float(_))) => {
                let sign = if number(delta).is_some_and(|d| d > 0.0) { "+" } else { "" };
                format!("{sign}{} GB", decimal(str_of(delta), language))
            }
            _ => "?".into(),
        };
        out += &format!(
            r#"<section>{}<div class="meta">{} {} ({})<br>{}: {delta}<br>{}: {} &rarr; {}</div></details></section>"#,
            open_details("pf-h-previous", &t("report_since_last_visit")),
            t("report_previous_run"),
            esc(&text(compared, "previous_run_id")),
            esc(&format_timestamp(compared.get("previous_generated_at"), language)),
            t("report_free_space_change"),
            t("report_actions_then_now"),
            esc(&text(compared, "previous_action_count")),
            esc(&text(compared, "action_count"))
        );
    }
    if let Some(Value::Seq(entries)) = data.get("new_autostart").and_then(|new| new.get("entries")) {
        let entries: String =
            entries.iter().filter_map(Value::as_str).map(|e| format!("<li>{}</li>", esc(e))).collect();
        let body = if entries.is_empty() {
            format!(r#"<p class="empty">{}</p>"#, t("report_new_autostart_none"))
        } else {
            format!("<ul>{entries}</ul>")
        };
        let heading = open_details("pf-h-autostart", &t("report_new_autostart"));
        out += &format!("<section>{heading}{body}</details></section>");
    }
    let drift = items(data, "drift").iter().filter(is_map);
    let drift: String = drift.map(|d| format!("<li>{}</li>", esc(&text(d, "label")))).collect();
    if !drift.is_empty() {
        let (heading, intro) = (t("report_drift"), t("report_drift_intro"));
        out += &format!("<section><h3>{heading}</h3><p>{intro}</p><ul>{drift}</ul></section>");
    }
    out
}

/// `_render_trends`: disk and battery values now and at the last visit that
/// measured them.
fn trends(data: &Value, language: &str) -> String {
    let devices = items(data, "trends").iter().filter(|row| matches!(row.get("values"), Some(Value::Seq(_))));
    let devices: Vec<&Value> = devices.collect();
    if devices.is_empty() {
        return String::new();
    }
    let named = |prefix: &str, row: &Value, key: &str| {
        t(&format!("{prefix}{}", str_of(row.get(key).unwrap_or(&Value::Null))), language)
    };
    let mut body = String::new();
    for row in devices {
        let device = format!("{} {}", named("trend_kind_", row, "kind"), esc(&text_or_empty(row, "name")));
        let when = esc(&format_timestamp(row.get("previous_generated_at"), language));
        for value in items(row, "values").iter().filter(is_map) {
            let change = value.get("change");
            let sign = if change.and_then(number).is_some_and(|c| c > 0.0) { "+" } else { "" };
            body += &format!(
                concat!(
                    r#"<tr><th scope="row">{}: {}</th><td class="n">{}</td><td class="n">{}</td>"#,
                    r#"<td class="n delta">{}{}</td><td>{}</td></tr>"#
                ),
                pystr::strip(&device),
                named("trend_field_", value, "field"),
                trend_number(value.get("now"), language),
                trend_number(value.get("before"), language),
                sign,
                trend_number(change, language),
                when
            );
        }
    }
    format!(
        concat!(
            r#"<section aria-labelledby="pf-h-trends"><h3 id="pf-h-trends">{}</h3>"#,
            r#"<div class="table-wrap"><table class="summary snapshot"><thead><tr>"#,
            r#"<th scope="col">{}</th><th scope="col" class="n">{}</th><th scope="col" class="n">{}</th>"#,
            r#"<th scope="col" class="n">{}</th><th scope="col">{}</th>"#,
            r#"</tr></thead><tbody>{}</tbody></table></div></section>"#
        ),
        t("trend_heading", language),
        t("snapshot_col_metric", language),
        t("trend_col_now", language),
        t("trend_col_before", language),
        t("snapshot_col_change", language),
        t("trend_col_date", language),
        body
    )
}

/// `_render_toolbar`.
fn toolbar(language: &str) -> String {
    let t = |key| t(key, language);
    format!(
        concat!(
            r#"<div class="toolbar no-print" id="pf-toolbar" hidden>"#,
            r#"<div class="seg" role="group" aria-label="{}">"#,
            r#"<button type="button" data-filter="all" aria-pressed="true">{}</button>"#,
            r#"<button type="button" data-filter="fail" aria-pressed="false">{}</button>"#,
            r#"<button type="button" data-filter="changes" aria-pressed="false">{}</button></div>"#,
            r#"<label for="pf-search" class="sr-only">{}</label>"#,
            r#"<input type="search" id="pf-search" placeholder="{}" autocomplete="off">"#,
            r#"<label class="print-opt"><input type="checkbox" id="pf-print-full">{}</label>"#,
            r#"<button type="button" id="pf-print" class="print-btn">{}</button></div>"#
        ),
        t("report_filter_group"),
        t("report_filter_all"),
        t("report_filter_failed"),
        t("report_filter_changes"),
        t("report_search_label"),
        t("report_search_placeholder"),
        t("report_print_full"),
        t("report_print")
    )
}

/// `_render_action_card`.
fn action_card(action: &Value, index: usize, language: &str) -> String {
    let t = |key: &str| t(key, language);
    let set = |key| truthy(action, key).is_some();
    let (ok, dry_run) = (succeeded(action), set("dry_run"));
    // A preview's green "OK" would read as if something had been repaired.
    let (status, status_key) = match (ok, dry_run) {
        (false, _) => ("fail", "report_status_failed"),
        (true, true) => ("preview", "report_status_preview"),
        (true, false) => ("ok", "report_status_ok"),
    };
    let risk = text(action, "risk");
    let (tier, symbol) = match risk.as_str() {
        "SAFE" => ("safe", "✓"),
        "MODERATE" => ("moderate", "!"),
        "DESTRUCTIVE" => ("destructive", "✕"),
        "REQUIRES_REBOOT" => ("requires_reboot", "↻"),
        _ => ("unknown", "?"),
    };
    let mut tags = String::new();
    if dry_run && !ok {
        tags += &format!(r#"<span class="dry-tag">{}</span>"#, t("report_status_preview"));
    }
    if set("warned") {
        tags += &format!(r#"<span class="warned-tag">{}</span>"#, t("report_warned_tag"));
    }
    if set("already_applied") {
        tags += &format!(r#"<span class="dry-tag">{}</span>"#, t("report_already_applied"));
    }
    if set("custom") {
        tags += &format!(r#"<span class="warned-tag" title="{}">{}</span>"#, t("custom_badge_tip"), t("custom_badge"));
    }
    if !ok {
        let code = exit_text(action.get("exit_code").unwrap_or(&Value::Null), language);
        tags += &format!(r#"<span class="mod">{}</span>"#, esc(&code));
    }
    let duration = action.get("duration_sec").filter(|v| !matches!(v, Value::Bool(_))).and_then(number);
    let duration = duration.filter(|s| *s >= 0.0).map_or_else(String::new, |s| {
        format!(r#"<span class="ts dur">{}: {}</span>"#, t("report_duration"), action_duration(s, language))
    });
    let mut blocks = String::new();
    if set("warned") && set("warning_text") {
        // The words the technician accepted.
        let warning = esc(&text(action, "warning_text"));
        blocks += &format!(r#"<div class="warn-text">&bdquo;{warning}&ldquo;</div>"#);
    }
    let command = text_or_empty(action, "command");
    if !command.is_empty() {
        blocks += &format!(
            r#"<details class="cmd"><summary>{}: <code>{}</code></summary><pre>{}</pre></details>"#,
            t("report_command"),
            esc(&command_preview(&command)),
            esc(&command)
        );
    }
    if set("output") {
        let output = output_excerpt(&text(action, "output"), language);
        blocks += &format!("<details><summary>{}</summary><pre>{output}</pre></details>", t("report_output"));
    }
    let [label, module, id] = ["label", "module_id", "action_id"].map(|key| text(action, key));
    format!(
        concat!(
            r#"<div class="card {status}" id="action-{index}" data-status="{status}" data-dry="{dry}" data-search="{search}">"#,
            r#"<div class="row"><span class="status {status}">{status_text}</span><span class="label">{label}</span>{tags}"#,
            r#"<span class="badge risk-{tier}" data-risk="{risk}"><span aria-hidden="true">{symbol}</span> {risk_text}</span>"#,
            r#"<span class="mod">{module}</span><span class="ts">{when}</span>{duration}</div>{blocks}</div>"#
        ),
        status = status,
        index = index,
        dry = u8::from(dry_run),
        search = esc(&format!("{label} {module} {id}").to_lowercase()),
        status_text = t(status_key),
        label = esc(&label),
        tags = tags,
        tier = tier,
        risk = esc(&risk),
        symbol = symbol,
        risk_text = t(&format!("report_risk_{tier}")),
        module = esc(&module),
        when = esc(&format_timestamp(action.get("timestamp"), language)),
        duration = duration,
        blocks = blocks
    )
}

// --- The page ---------------------------------------------------------------------------

/// `_render_toc`: links to the sections the page has; none for a short page.
/// Read back from the page: every value in it is escaped, so an `<h2` is ours.
fn toc(page: &str, language: &str) -> String {
    let headings = page.split(r#"<h2 id=""#).skip(1).filter_map(|rest| {
        let (anchor, rest) = rest.split_once(r#"">"#)?;
        Some((anchor, pystr::strip(rest.split_once("</h2>")?.0)))
    });
    let links: Vec<String> = headings.map(|(anchor, title)| format!(r##"<a href="#{anchor}">{title}</a>"##)).collect();
    if links.len() < 3 {
        return String::new();
    }
    format!(r#"<nav class="toc no-print" aria-label="{}">{}</nav>"#, t("report_toc", language), links.concat())
}

/// `render_report_html`: the page for the data of a report.json. None when it
/// is not a whole report (Python raises then).
pub fn render_report_html(data: &Value) -> Option<String> {
    let texts = |value: &Value, keys: &[&str]| keys.iter().all(|key| matches!(value.get(key), Some(Value::Str(_))));
    let Some(Value::Seq(actions)) = data.get("actions") else { return None };
    let whole = texts(data, &["run_id", "os"])
        && data.get("generated_at").is_some()
        // The page is titled with the client, else with the computer.
        && (data.get("hostname").is_some() || data.get("job").is_some_and(|job| truthy(job, "client").is_some()))
        && ["snapshot_before", "snapshot_after"].iter().all(|key| matches!(data.get(key), Some(Value::Map(_))))
        && actions.iter().all(|action| {
            texts(action, &["label", "module_id"])
                && ["action_id", "exit_code", "dry_run", "risk", "timestamp"].iter().all(|k| action.get(k).is_some())
        });
    whole.then(|| page(data))
}

/// `_render_html`. A damaged value gives a poorer page, never an error.
fn page(data: &Value) -> String {
    let language = data.get("language").map_or_else(|| "sk".into(), str_of);
    let language = language.as_str();
    let t = |key| t(key, language);
    let none = Value::Null;
    let block = |key| data.get(key).unwrap_or(&none);

    let actions = items(data, "actions");
    let counted = |wanted: &dyn Fn(&Value) -> bool| actions.iter().filter(|a| wanted(a)).count().to_string();
    let dry_run = |action: &Value| truthy(action, "dry_run").is_some();
    let counts = t("report_actions_counts")
        .replace("{total}", &actions.len().to_string())
        .replace("{ok}", &counted(&|a| succeeded(a) && !dry_run(a)))
        .replace("{failed}", &counted(&|a| !succeeded(a)))
        .replace("{dry}", &counted(&dry_run));
    let mut cards = actions.iter().zip(1..).map(|(a, i)| action_card(a, i, language)).collect::<Vec<_>>().join("\n");
    if actions.is_empty() {
        cards = format!(r#"<p class="empty">{}</p>"#, t("report_no_actions"));
    }
    let module_rows = data.get_some("module_summary").cloned().unwrap_or_else(|| module_summary(actions));
    let module_rows = if let Value::Seq(rows) = &module_rows { rows.as_slice() } else { &[] };

    let restart = restart_labels(data);
    let mut restart_section = String::new();
    if !restart.is_empty() {
        let labels: String = restart.iter().map(|label| format!("<li>{}</li>", esc(label))).collect();
        restart_section = format!(
            r#"<section aria-labelledby="pf-h-restart"><h3 id="pf-h-restart">{}</h3><ul>{labels}</ul></section>"#,
            t("report_requires_restart")
        );
    }

    let mut more_facts = String::new();
    for point in items(data, "restore_points") {
        more_facts += &format!("<br>\n{}", restore_point_text(point, language));
    }
    if let Some(Value::Bool(elevated)) = data.get("elevated") {
        let answer = t(if *elevated { "report_yes" } else { "report_no" });
        more_facts += &format!("<br>\n{}: {answer}", t("report_elevated"));
    }
    more_facts += &target_user(block("target_user"), language);
    let storage_banner = if truthy(data, "storage_fallback").is_some() {
        format!(r#"<div class="banner" role="note">{}</div>"#, t("report_storage_fallback"))
    } else {
        String::new()
    };

    let date = esc(&format_date(data.get("generated_at"), language));
    let job = block("job");
    let client = truthy(job, "client").map_or_else(|| text(data, "hostname"), str_of);
    let run = format!("{} {}", t("report_run"), esc(&text(data, "run_id")));
    let version = format!("PortableFix v{}", esc(&first_of(data, ["app_version"; 2], "?")));
    let generated =
        format!("{}: {}", t("report_generated"), esc(&format_timestamp(data.get("generated_at"), language)));
    let redacted =
        if truthy(data, "redacted").is_some() { format!(" &middot; {}", t("report_redacted")) } else { String::new() };

    let page = format!(
        r#"<!DOCTYPE html>
<html lang="{lang}"><head>{HEAD}<title>{title} - {client} - {date}</title>
<style>{CSS}</style></head>
<body><main class="wrap">
{branding}
<div class="head"><h1>{title}</h1><span class="date">{date}</span></div>
{facts}
{banners}
<!--pf-toc-->
{attention}
{summary}
<section aria-labelledby="pf-h-state"><h2 id="pf-h-state">{state_heading}</h2>
{tiles}
{state}
</section>
{handover}
<details class="sec tech"><summary><h2 id="pf-h-tech">{tech_heading}</h2></summary>
<section aria-labelledby="pf-h-run"><h3 id="pf-h-run">{run_heading}</h3>
{storage_banner}
<div class="meta">{run} &middot; {os} &middot; {version}<br>
{generated}{more_facts}</div>
</section>
{failed}
{restart_section}
{safety}
{modules}
{comparison}
{trends}
<section class="actions" aria-labelledby="pf-h-actions"><h3 id="pf-h-actions">{actions_heading} <span class="count">({counts})</span></h3>
{toolbar}
<p class="empty" id="pf-no-match" hidden>{no_match}</p>
{cards}
</section>
</details>
<footer class="foot">{run} &middot; {generated} &middot; {version}{redacted}</footer>
</main>
<script>{JS}</script>
</body></html>
"#,
        lang = esc(language),
        title = t("report_title"),
        client = esc(&client),
        branding = branding(data.get("branding"), language),
        facts = facts(data, job, language),
        banners = banners(data, language),
        attention = attention(data, &restart, language),
        summary = client_summary(data, language),
        state_heading = t("report_state_heading"),
        tiles = health_tiles(data.get("health_areas"), language),
        state = snapshot_state(data, language),
        handover = handover(data, language),
        tech_heading = t("report_tech_heading"),
        run_heading = t("report_run_facts"),
        os = esc(&text(data, "os")),
        failed = failed_list(actions, language),
        safety = safety_section(items(data, "events"), language),
        modules = module_table(module_rows, language),
        comparison = comparison(data, language),
        trends = trends(data, language),
        actions_heading = t("report_actions_heading"),
        toolbar = if actions.is_empty() { String::new() } else { toolbar(language) },
        no_match = t("report_no_match"),
    );
    page.replacen("<!--pf-toc-->", &toc(&page, language), 1)
}

/// `generate_report`: writes the technician's page and report.json, always
/// whole, and returns their paths. With `redact` (this PC's names) the masked
/// copy for the client is written beside them. An error reads as in Python.
pub fn generate_report(input: &ReportInput, redact: Option<&LocalNames>) -> io::Result<(PathBuf, PathBuf)> {
    let data = build_report_data(input)?;
    let reports_dir = input.base_dir.join("Reports");
    std::fs::create_dir_all(&reports_dir).map_err(|e| io::Error::new(e.kind(), os_error(&e, &reports_dir)))?;
    let write_file = |path: &Path, text: String| {
        std::fs::write(path, text).map_err(|e| io::Error::new(e.kind(), open_error(&e, path)))
    };
    let write = |(html, json): &(PathBuf, PathBuf), data: &Value| {
        write_file(html, text_file(page(data)))?;
        write_file(json, json_text(data))
    };
    let paths = run_report_paths(&reports_dir, input.hostname, input.run_id);
    write(&paths, &data)?;
    if let Some(names) = redact {
        let data = redact_report_data(&data, &names.people, &names.hosts);
        write(&client_report_paths(&reports_dir, input.run_id), &data)?;
    }
    Ok(paths)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_csp_allows_exactly_the_script_of_the_page() {
        use base64::Engine;
        let hex = pfx_core::integrity::sha256_hex(JS.as_bytes());
        let digest: Vec<u8> = (0..32).map(|i| u8::from_str_radix(&hex[2 * i..2 * i + 2], 16).unwrap()).collect();
        let hash = base64::engine::general_purpose::STANDARD.encode(&digest);
        assert!(HEAD.contains(&format!("script-src 'sha256-{hash}'\">")), "{hash}");
    }

    #[test]
    fn a_page_of_hostile_values_holds_no_foreign_tag() {
        let evil = "</script><script>alert(1)</script><h2 id=\"x\">'\"&";
        // Every field of the report, whatever its type should be.
        let row = |keys: &[&str]| Value::Map(keys.iter().map(|k| (string(*k), string(evil))).collect());
        let action = row(&[
            "timestamp",
            "module_id",
            "action_id",
            "label",
            "risk",
            "exit_code",
            "dry_run",
            "output",
            "command",
            "warned",
            "warning_text",
            "already_applied",
            "custom",
            "category",
        ]);
        let event = |kind: &str| {
            let Value::Map(mut event) = row(&[
                "timestamp",
                "exit_code",
                "output",
                "subject",
                "subject_label",
                "risk",
                "warning_text",
                "decision",
            ]) else {
                unreachable!()
            };
            event.push((string("kind"), string(kind)));
            Value::Map(event)
        };
        let kinds = [
            "restore_point",
            "restore_point_decision",
            "risk_declined",
            "not_run_closing",
            "running_programs_decision",
            "protected_program",
            "hive_backup",
            "batch_review",
            "restart_pending",
            "resumed_after_reboot",
            "resume_skipped",
            "resume_declined",
            "resume_hive_backup_missing",
            evil,
        ];
        let list = |item: Value| Value::Seq(vec![item]);
        let trend = Value::Map(vec![
            (string("kind"), string(evil)),
            (string("name"), string(evil)),
            (string("previous_generated_at"), string(evil)),
            (string("values"), list(row(&["field", "now", "before", "change"]))),
        ]);
        let summary_row = row(&["severity", "message", "label", "action_id"]);
        let data = map([
            ("language", string(evil)),
            ("hostname", string(evil)),
            ("os", string(evil)),
            ("run_id", string(evil)),
            ("app_version", string(evil)),
            ("generated_at", string(evil)),
            ("job", row(&["client", "technician", "note"])),
            ("actions", list(action)),
            ("requires_restart", list(string(evil))),
            ("events", Value::Seq(kinds.map(event).into())),
            ("restore_points", list(row(&["timestamp", "subject", "subject_label", "panel"]))),
            ("target_user", row(&["user", "sid"])),
            ("snapshot_before", row(&["free_gb"])),
            ("snapshot_after", row(&["free_gb"])),
            ("branding", row(&["company", "company_id", "contact", "logo", "logo_mime"])),
            ("health_areas", Value::Map(vec![(string(evil), string(evil))])),
            (
                "client_summary",
                map([
                    ("found", list(summary_row.clone())),
                    ("fixed", list(summary_row.clone())),
                    ("recommended", list(summary_row)),
                ]),
            ),
            (
                "intake",
                row(&["timestamp", "problem", "condition", "accessories", "backup_label", "password_handling_label"]),
            ),
            (
                "outtake",
                map([
                    ("checks", list(row(&["label", "result", "result_label"]))),
                    ("handed_to", string(evil)),
                    ("handed_at", string(evil)),
                    ("timestamp", string(evil)),
                ]),
            ),
            (
                "previous_comparison",
                row(&[
                    "previous_run_id",
                    "previous_generated_at",
                    "free_gb_delta",
                    "previous_action_count",
                    "action_count",
                ]),
            ),
            ("new_autostart", map([("entries", list(string(evil)))])),
            ("drift", list(row(&["label"]))),
            ("trends", list(trend)),
        ]);
        let page = page(&data);
        assert_eq!(page.matches("<script").count(), 1);
        assert_eq!(page.matches("</script").count(), 1);
        assert!(
            !page.contains(r#"<h2 id="x"#) && page.matches("&lt;h2 id=&quot;x&quot;&gt;&#x27;&quot;&amp;").count() > 60
        );
    }

    #[test]
    fn numbers_read_as_in_python() {
        let cases = [
            (0.0, "0"),
            (-0.0, "-0"),
            (38.125, "38.125"),
            (1000.125, "1000.12"),
            (100000.5, "100000"),
            (999999.5, "1e+06"),
            (1e11, "1e+11"),
            (-1234567.0, "-1.23457e+06"),
            (0.0001, "0.0001"),
            (0.00001234, "1.234e-05"),
            (0.3, "0.3"),
        ];
        for (value, text) in cases {
            assert_eq!(general(value), text);
        }
        assert_eq!(action_duration(0.25, "sk"), "0,2 s");
        assert_eq!(action_duration(59.99, "en"), "60.0 s");
        assert_eq!(action_duration(72.9, "sk"), "1 min 12 s");
        assert_eq!(action_duration(3900.0, "sk"), "1 h 05 min");
    }
}

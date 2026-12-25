//! `cli.py --list-actions` and `--symptom` (with `--json`): they read the
//! catalog and run nothing. `--visits` and `--purge-client-data` are parsed
//! here too and done in `client_data.rs`. Same lines, same JSON bytes, same exit codes;
//! `scripts/rust_oracle.py compare-cli` runs both programs and compares.
//! The command line of `--preset` is read here too; `preset.rs` runs it.

use pfx_app::settings::{load_settings, Settings};
use pfx_app::state::{os_error, resolve_writable_base_dir};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::value::Value;
use pfx_core::{pyjson, pystr, symptoms, temp};
use std::collections::HashMap;
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::process::ExitCode;

pub const EXIT_OK: u8 = 0;
pub const EXIT_ERROR: u8 = 1;
const EXIT_WARNING: u8 = 2;
const EXIT_FROM_TEMP: u8 = 5;

#[cfg(windows)]
const UPDATE_MUTEX: &str = "Global\\PortableFix_UpdateInProgress";
#[cfg(windows)]
const WINDOW_MUTEX: &str = "Global\\PortableFix_SingleInstance_Mutex";

/// Every option of `cli.build_parser` with its number of values, then the
/// two of pfx itself.
const OPTIONS: [(&str, usize); 19] = [
    ("--list-actions", 0),
    ("--symptom", 1),
    ("--json", 0),
    ("--language", 1),
    ("--preset", 1),
    ("--export-preset", 2),
    ("--visits", 0),
    ("--csv", 1),
    ("--html", 1),
    ("--since", 1),
    ("--purge-client-data", 0),
    ("--older-than", 1),
    ("--pc", 1),
    ("--yes", 0),
    ("--live", 0),
    ("--out", 1),
    ("--accept-risk", 1),
    ("--job-client", 1),
    ("--root", 1),
];

#[derive(Default)]
#[cfg_attr(not(windows), allow(dead_code))] // client_data.rs and preset.rs are Windows only
pub struct Query {
    list_actions: bool,
    symptom: Option<String>,
    pub language: Option<String>,
    pub root: PathBuf,
    pub unverified: bool,
    /// An option `cli.py` acts on before the query.
    more_than_a_query: bool,
    /// The first option that would do something pfx cannot do yet.
    not_ported: Option<&'static str>,
    preset: Option<String>,
    pub live: bool,
    pub accept_risk: Option<RiskLevel>,
    visits: bool,
    pub csv: String,
    pub html: String,
    pub since: String,
    purge: bool,
    pub older_than: Option<i64>,
    pub pc: String,
    pub yes: bool,
    pub out: String,
}

/// What a command prints: the exit code, the JSON fields and the text lines.
pub type Answer = (u8, Vec<(Value, Value)>, Vec<String>);

fn text(s: &str) -> Value {
    Value::Str(s.to_owned())
}

/// `cli.wants_cli` for what is ported; an action id first is a pfx command.
pub fn wanted(argv: &[String]) -> bool {
    let is_query = |a: &String| {
        matches!(
            a.split('=').next(),
            Some("--list-actions" | "--symptom" | "--visits" | "--purge-client-data" | "--preset")
        )
    };
    argv.first().is_some_and(|a| a.starts_with('-')) && argv.iter().any(is_query)
}

fn option(name: &str) -> Option<(&'static str, usize)> {
    OPTIONS.iter().copied().find(|(o, _)| *o == name)
}

/// argparse: an argument that cannot be the value of the option before it.
fn looks_like_option(arg: &str) -> bool {
    let Some(rest) = arg.strip_prefix('-').filter(|r| !r.is_empty()) else { return false };
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    let number = digits(rest)
        || rest.split_once('.').is_some_and(|(whole, part)| (whole.is_empty() || digits(whole)) && digits(part));
    arg == "--unverified" || option(arg.split('=').next().unwrap_or(arg)).is_some() || !(number || arg.contains(' '))
}

/// Python's `int(text)`; beyond 64 bits the largest number there is.
fn parse_int(text: &str) -> Option<i64> {
    let text = pystr::strip(text);
    let (negative, digits) = match text.strip_prefix('-') {
        Some(digits) => (true, digits),
        None => (false, text.strip_prefix('+').unwrap_or(text)),
    };
    if !digits.split('_').all(|part| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit())) {
        return None;
    }
    let value = digits.replace('_', "").parse().unwrap_or(i64::MAX);
    Some(if negative { -value } else { value })
}

/// `cli.build_parser().parse_args`, with argparse's error texts.
fn parse(argv: &[String]) -> Result<Query, String> {
    let mut query = Query::default();
    let mut unknown: Vec<&str> = Vec::new();
    let mut args = argv.iter().map(String::as_str).peekable();
    while let Some(arg) = args.next() {
        if arg == "--unverified" {
            query.unverified = true;
            continue;
        }
        let (name, inline) = arg.split_once('=').map_or((arg, None), |(n, v)| (n, Some(v)));
        let Some((name, count)) = option(name) else {
            unknown.push(arg);
            continue;
        };
        let mut values: Vec<&str> = inline.into_iter().collect();
        if let (0, Some(value)) = (count, inline) {
            return Err(format!("argument {name}: ignored explicit argument {}", pyjson::repr(&text(value))));
        }
        while inline.is_none() && values.len() < count {
            match args.next_if(|a| !looks_like_option(a)) {
                Some(value) => values.push(value),
                None => break,
            }
        }
        if values.len() < count {
            let expected = if count == 1 { "one argument".to_owned() } else { format!("{count} arguments") };
            return Err(format!("argument {name}: expected {expected}"));
        }
        match name {
            "--list-actions" => query.list_actions = true,
            "--symptom" => query.symptom = Some(values[0].to_owned()),
            "--json" => {}
            "--language" if !matches!(values[0], "sk" | "en") => {
                let choice = pyjson::repr(&text(values[0]));
                return Err(format!("argument --language: invalid choice: {choice} (choose from sk, en)"));
            }
            "--language" => query.language = Some(values[0].to_owned()),
            "--root" => query.root = PathBuf::from(values[0]),
            "--preset" => query.preset = Some(values[0].to_owned()),
            "--live" => query.live = true,
            "--accept-risk" => {
                let choice = pyjson::repr(&text(values[0]));
                let risk = RiskLevel::parse(values[0])
                    .filter(|risk| matches!(risk, RiskLevel::Moderate | RiskLevel::Destructive));
                query.accept_risk = Some(risk.ok_or(format!(
                    "argument --accept-risk: invalid choice: {choice} (choose from MODERATE, DESTRUCTIVE)"
                ))?);
            }
            "--csv" => query.csv = values[0].to_owned(),
            "--html" => query.html = values[0].to_owned(),
            "--since" => query.since = values[0].to_owned(),
            "--pc" => query.pc = values[0].to_owned(),
            "--out" => query.out = values[0].to_owned(),
            "--yes" => query.yes = true,
            "--older-than" => {
                let invalid =
                    || format!("argument --older-than: invalid int value: {}", pyjson::repr(&text(values[0])));
                query.older_than = Some(parse_int(values[0]).ok_or_else(invalid)?);
            }
            "--export-preset" | "--visits" | "--purge-client-data" => {
                query.more_than_a_query = true;
                match name {
                    "--visits" => query.visits = true,
                    "--purge-client-data" => query.purge = true,
                    _ => query.not_ported = Some(name),
                }
            }
            // The other commands' options and --job-client, which only the report shows.
            _ => {}
        }
    }
    if unknown.is_empty() {
        Ok(query)
    } else {
        Err(format!("unrecognized arguments: {}", unknown.join(" ")))
    }
}

/// `main._main_cli`: an update replaces the catalog, so it refuses the two
/// queries too; an open window refuses only what is more than a query.
/// `--visits` waits for neither.
fn refusal(argv: &[String], more_than_a_query: bool, held: impl Fn(&str) -> bool) -> Option<&'static str> {
    if argv.iter().any(|a| a == "--visits") {
        return None;
    }
    if held("update") {
        return Some("An update is being installed - try again in a minute.");
    }
    (more_than_a_query && held("window")).then_some("PortableFix is already running.")
}

/// `main._acquire_single_instance_lock`: no window opens beside a batch or while data is deleted.
fn hold_window_mutex() -> bool {
    #[cfg(windows)]
    return pfx_core::win::hold_mutex(WINDOW_MUTEX);
    #[cfg(not(windows))]
    true
}

fn mutex_held(what: &str) -> bool {
    #[cfg(windows)]
    return pfx_core::win::mutex_present(if what == "update" { UPDATE_MUTEX } else { WINDOW_MUTEX });
    #[cfg(not(windows))]
    {
        let _ = what;
        false
    }
}

/// `cli.list_actions`.
fn list_actions(modules: &[ModuleDef], language: &str, lines: &mut Vec<String>) -> Value {
    let mut actions = Vec::new();
    for module in modules {
        for a in &module.actions {
            lines.push(format!("{} [{}] {} - {}", a.id, a.risk.as_str(), module.module_id, a.label(language)));
            actions.push(Value::Map(vec![
                (text("id"), text(&a.id)),
                (text("module"), text(&module.module_id)),
                (text("risk"), text(a.risk.as_str())),
                (text("label"), text(a.label(language))),
                (text("description"), text(a.description(language))),
                (text("picks_items"), Value::Bool(a.items_command.is_some())),
            ]));
        }
    }
    Value::Seq(actions)
}

/// `cli.suggest_symptoms`: the exit code and the "symptoms" list.
fn suggest(
    complaint: &str,
    modules: &[ModuleDef],
    root: &Path,
    language: &str,
    lines: &mut Vec<String>,
) -> (u8, Value) {
    let actions: HashMap<&str, &ActionDef> =
        modules.iter().flat_map(|m| &m.actions).map(|a| (a.id.as_str(), a)).collect();
    let (table, errors) = symptoms::load(&root.join("Modules").join(symptoms::SYMPTOMS_FILE), Some(&actions));
    lines.extend(errors.iter().map(|e| format!("[PortableFix] {e}")));
    let mut found = Vec::new();
    for hit in symptoms::suggest(&table, complaint) {
        let mut entry = symptoms::plan(hit.symptom, &actions, language);
        let (title, why) = if language == "en" {
            (&hit.symptom.title_en, &hit.symptom.why_en)
        } else {
            (&hit.symptom.title_sk, &hit.symptom.why_sk)
        };
        lines.push(format!("{title} ({})", hit.symptom.id));
        lines.push(format!("  {why}"));
        for (kind, ids) in [("diagnostic", &hit.symptom.diagnostics), ("fix", &hit.symptom.fixes)] {
            for a in ids.iter().filter_map(|id| actions.get(id.as_str())) {
                lines.push(format!("  {kind}: {} [{}] {}", a.id, a.risk.as_str(), a.label(language)));
            }
        }
        entry.push((text("score"), Value::Float(hit.score)));
        entry.push((text("matched"), Value::Seq(hit.matched_words.iter().map(|w| text(w)).collect())));
        found.push(Value::Map(entry));
    }
    if found.is_empty() {
        lines.push("[PortableFix] No known problem matches this text.".into());
    }
    let code = if errors.is_empty() && !found.is_empty() { EXIT_OK } else { EXIT_WARNING };
    (code, Value::Seq(found))
}

/// `Path(text)`: one kind of separator, no "." parts.
pub fn python_path(text: &str) -> PathBuf {
    Path::new(text).components().filter(|c| *c != Component::CurDir).collect()
}

/// The saved settings. With no writable folder there are none: the defaults.
pub fn saved_settings(root: &Path) -> Settings {
    // A mistyped --root must not be created by the search for a writable folder.
    let state_dir =
        root.is_dir().then(|| resolve_writable_base_dir(root, &|name| std::env::var_os(name)).ok()).flatten();
    state_dir.map_or_else(Settings::default, |(dir, _)| load_settings(&dir))
}

/// `cli._run_command`; Err is one refusal line with exit code 1.
fn answer(argv: &[String]) -> Result<Answer, String> {
    let mut query = parse(argv)?;
    if let Some(why) = refusal(argv, query.more_than_a_query, mutex_held) {
        return Err(why.into());
    }
    let is_query = query.list_actions || query.symptom.is_some();
    let preset = query.preset.take().filter(|_| !is_query && !query.more_than_a_query);
    if (preset.is_some() || (query.purge && !query.visits)) && !hold_window_mutex() {
        return Err("PortableFix is already running.".into());
    }
    if let Some(option) = query.not_ported {
        return Err(format!("{option}: pfx does not have this option yet - use PortableFix.exe"));
    }
    query.root = crate::absolute_root(query.root)?;
    let raw_temp = temp::raw_temp_dir();
    if temp::compute_protected_child(&query.root, &raw_temp, temp::resolve(&raw_temp).as_deref()).is_some() {
        let why = "[PortableFix] Refusing to run from the temp folder - copy PortableFix elsewhere first.";
        return Ok((EXIT_FROM_TEMP, vec![], vec![why.into()]));
    }
    if !query.out.is_empty() {
        let out = python_path(&query.out);
        std::fs::create_dir_all(&out).map_err(|e| os_error(&e, &out))?;
    }
    if query.visits || query.purge {
        #[cfg(windows)]
        return if query.visits { crate::client_data::visits(&query) } else { crate::client_data::purge(&query) };
        #[cfg(not(windows))]
        return Err("--visits and --purge-client-data need Windows".into());
    }
    if let Some(name) = preset {
        if name.is_empty() {
            return Err("--preset is required".into());
        }
        #[cfg(windows)]
        return crate::preset::run(&query, &name, argv.iter().any(|a| a == "--json"));
        #[cfg(not(windows))]
        return Err(format!("--preset {name}: needs Windows"));
    }
    let (modules, errors) = crate::load_modules(&query.root, !query.unverified);
    let language = query.language.take().unwrap_or_else(|| saved_settings(&query.root).language);
    let mut lines: Vec<String> = errors.iter().map(|e| format!("[PortableFix] Module not loaded: {e}")).collect();
    let (code, field, value) = match &query.symptom {
        Some(complaint) if !query.list_actions => {
            let (code, found) = suggest(complaint, &modules, &query.root, &language, &mut lines);
            (code, "symptoms", found)
        }
        _ => (EXIT_OK, "actions", list_actions(&modules, &language, &mut lines)),
    };
    Ok((if errors.is_empty() { code } else { EXIT_WARNING }, vec![(text(field), value)], lines))
}

/// `cli.run`: text lines, or one JSON object at the end.
pub fn run(argv: &[String]) -> ExitCode {
    let (code, fields, lines) =
        answer(argv).unwrap_or_else(|e| (EXIT_ERROR, vec![], vec![format!("[PortableFix] {e}")]));
    // From argv, not the parsed line: a refused command line is JSON too.
    let mut output = if argv.iter().any(|a| a == "--json") {
        let mut object = vec![(text("exit_code"), Value::Int(code.into()))];
        object.extend(fields);
        object.push((text("messages"), Value::Seq(lines.iter().map(|l| text(l)).collect())));
        pyjson::dumps_indented(&Value::Map(object)) + "\n"
    } else {
        lines.iter().map(|l| format!("{l}\n")).collect()
    };
    if cfg!(windows) {
        // Python's text-mode stdout.
        output = output.replace('\n', "\r\n");
    }
    // A closed pipe is not an error (`pfx --list-actions | head`).
    let _ = std::io::stdout().lock().write_all(output.as_bytes());
    ExitCode::from(code)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(line: &[&str]) -> Vec<String> {
        line.iter().map(|a| a.to_string()).collect()
    }

    #[test]
    fn only_a_query_without_a_command_is_taken() {
        assert!(wanted(&argv(&["--json", "--symptom=x"])));
        assert!(wanted(&argv(&["--live", "--preset", "quick_clean"])));
        assert!(!wanted(&argv(&["run", "x", "--symptom", "y"])));
        assert!(!wanted(&argv(&["--root", "x"])));
    }

    #[test]
    fn command_lines_are_refused_like_argparse() {
        let error = |line: &[&str]| parse(&argv(line)).err().unwrap_or_default();
        assert_eq!(error(&["--symptom", "--json"]), "argument --symptom: expected one argument");
        assert_eq!(error(&["--symptom", "nejde", "internet"]), "unrecognized arguments: internet");
        assert_eq!(error(&["--json=1"]), "argument --json: ignored explicit argument '1'");
        assert_eq!(
            error(&["--preset", "x", "--accept-risk", "REQUIRES_REBOOT"]),
            "argument --accept-risk: invalid choice: 'REQUIRES_REBOOT' (choose from MODERATE, DESTRUCTIVE)"
        );
        for value in ["-5", "- wifi", "-", ""] {
            assert_eq!(parse(&argv(&["--symptom", value])).unwrap().symptom.as_deref(), Some(value));
        }
    }

    #[test]
    fn days_are_read_like_int() {
        for (value, days) in [("30", Some(30)), (" +1_000 ", Some(1000)), ("-5", Some(-5)), ("1__0", None), ("", None)]
        {
            assert_eq!(parse_int(value), days, "{value:?}");
        }
        let error = parse(&argv(&["--purge-client-data", "--older-than", "x"])).err();
        assert_eq!(error.as_deref(), Some("argument --older-than: invalid int value: 'x'"));
    }

    #[test]
    fn an_update_refuses_everything_and_a_window_only_more_than_a_query() {
        let query = argv(&["--list-actions"]);
        let refused = |more, held: &str| refusal(&query, more, |what| what == held);
        assert!(refused(false, "update").unwrap().starts_with("An update is being installed"));
        assert_eq!(refused(false, "window"), None);
        assert_eq!(refused(true, "window"), Some("PortableFix is already running."));
        assert_eq!(refused(true, "nothing"), None);
    }
}

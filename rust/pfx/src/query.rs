//! `cli._run_command`: the command line of PortableFix.exe - every switch of
//! `cli.build_parser`, in the same order, with the same lines, JSON bytes and
//! exit codes. `--list-actions` and `--symptom` are answered here, `preset.rs`
//! and `client_data.rs` do the rest. `scripts/rust_oracle.py compare-cli` runs
//! a table of command lines through both programs and compares.

use pfx_app::settings::{load_settings, Settings};
use pfx_app::state::{os_error, python_path, resolve_writable_base_dir};
use pfx_core::model::{ActionDef, ModuleDef, RiskLevel};
use pfx_core::value::Value;
use pfx_core::{pyjson, pystr, symptoms, temp};
use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

pub const EXIT_OK: u8 = 0;
pub const EXIT_ERROR: u8 = 1;
const EXIT_WARNING: u8 = 2;
const EXIT_UNSUPPORTED_OS: u8 = 3;
const EXIT_FROM_TEMP: u8 = 5;

#[cfg(windows)]
const UPDATE_MUTEX: &str = "Global\\PortableFix_UpdateInProgress";
#[cfg(windows)]
const WINDOW_MUTEX: &str = "Global\\PortableFix_SingleInstance_Mutex";

const UPDATING: &str = "An update is being installed - try again in a minute.";

/// `cli.__doc__`, written by `scripts/rust_oracle.py resources`.
const HELP: &str = include_str!("../resources/cli_help.txt");

/// Every option of `cli.build_parser`, in its order, with its number of values.
const OPTIONS: [(&str, usize); 18] = [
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
    ("--list-actions", 0),
    ("--symptom", 1),
    ("--json", 0),
    ("--live", 0),
    ("--out", 1),
    ("--accept-risk", 1),
    ("--job-client", 1),
    ("--language", 1),
];

#[derive(Default)]
#[cfg_attr(not(windows), allow(dead_code))] // client_data.rs and preset.rs are Windows only
pub struct Query {
    pub preset: String,
    export_preset: Option<(String, String)>,
    visits: bool,
    pub csv: String,
    pub html: String,
    pub since: String,
    purge: bool,
    pub older_than: Option<i64>,
    pub pc: Option<String>,
    pub yes: bool,
    list_actions: bool,
    symptom: Option<String>,
    pub live: bool,
    pub out: String,
    pub accept_risk: Option<RiskLevel>,
    pub job_client: String,
    pub language: Option<String>,
    /// The two of pfx itself.
    pub root: PathBuf,
    pub unverified: bool,
}

/// What every command of [`answer`] works with.
#[cfg_attr(not(windows), allow(dead_code))]
pub struct App {
    pub settings: Settings,
    /// `--out`, else the folder of the settings.
    pub state_dir: PathBuf,
    /// The app's own folder is not writable, and there is no `--out`.
    pub storage_fallback: bool,
}

/// What a command prints: the exit code, the JSON fields and the text lines.
pub type Answer = (u8, Vec<(Value, Value)>, Vec<String>);

fn text(s: &str) -> Value {
    Value::Str(s.to_owned())
}

/// `cli.wants_cli`; an action id or a word first is a command of pfx itself.
pub fn wanted(argv: &[String]) -> bool {
    const SWITCHES: [&str; 8] = [
        "--preset",
        "--export-preset",
        "--visits",
        "--purge-client-data",
        "--list-actions",
        "--symptom",
        "--help",
        "-h",
    ];
    let is_switch = |a: &String| SWITCHES.contains(&a.split('=').next().unwrap_or(a));
    argv.first().is_some_and(|a| a.starts_with('-')) && argv.iter().any(is_switch)
}

/// What argparse takes an argument for.
enum Arg<'a> {
    /// A value, or nothing it knows a place for.
    Value,
    /// The options it can mean (a unique beginning is enough) and the text after "=".
    Option(Vec<(&'static str, usize)>, Option<&'a str>),
    Unknown,
}

/// `ArgumentParser._parse_optional`.
fn classify(arg: &str) -> Arg<'_> {
    if !arg.starts_with('-') || arg == "-" {
        return Arg::Value;
    }
    let (name, inline) = arg.split_once('=').map_or((arg, None), |(name, value)| (name, Some(value)));
    if let Some(option) = OPTIONS.iter().find(|(option, _)| *option == name) {
        return Arg::Option(vec![*option], inline);
    }
    if arg.starts_with("--") {
        let meant: Vec<_> = OPTIONS.iter().copied().filter(|(option, _)| option.starts_with(name)).collect();
        if !meant.is_empty() {
            return Arg::Option(meant, inline);
        }
    }
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    let rest = &arg[1..];
    let number = digits(rest)
        || rest.split_once('.').is_some_and(|(whole, part)| (whole.is_empty() || digits(whole)) && digits(part));
    if number || arg.contains(' ') {
        Arg::Value
    } else {
        Arg::Unknown
    }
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
    let repr = |value: &str| pyjson::repr(&text(value));
    // Nothing after "--" is an option or its value.
    let end = argv.iter().position(|a| a == "--").unwrap_or(argv.len());
    let mut i = 0;
    while i < end {
        let arg = argv[i].as_str();
        i += 1;
        // pfx's own two, never shortened.
        if arg == "--unverified" {
            query.unverified = true;
            continue;
        }
        if let Some(root) = arg.strip_prefix("--root=") {
            query.root = PathBuf::from(root);
            continue;
        }
        if arg == "--root" {
            query.root = PathBuf::from(argv[..end].get(i).ok_or("argument --root: expected one argument")?);
            i += 1;
            continue;
        }
        let (meant, inline) = match classify(arg) {
            Arg::Option(meant, inline) => (meant, inline),
            Arg::Value | Arg::Unknown => {
                unknown.push(arg);
                continue;
            }
        };
        let [(name, count)] = meant[..] else {
            let names: Vec<&str> = meant.iter().map(|(name, _)| *name).collect();
            return Err(format!("ambiguous option: {arg} could match {}", names.join(", ")));
        };
        let mut values: Vec<&str> = Vec::new();
        match inline {
            Some(value) if count == 0 => {
                return Err(format!("argument {name}: ignored explicit argument {}", repr(value)));
            }
            Some(value) => values.push(value),
            None => {
                // Only an option with one value leaves the next option alone.
                let is_value = |arg: &String| count > 1 || matches!(classify(arg), Arg::Value);
                values.extend(argv[i..end].iter().take(count).take_while(|a| is_value(a)).map(String::as_str));
                i += values.len();
            }
        }
        if values.len() < count {
            let expected = if count == 1 { "one argument".to_owned() } else { format!("{count} arguments") };
            return Err(format!("argument {name}: expected {expected}"));
        }
        let value = values.first().copied().unwrap_or_default();
        let choice =
            |choices: &str| format!("argument {name}: invalid choice: {} (choose from {choices})", repr(value));
        match name {
            "--preset" => query.preset = value.into(),
            "--export-preset" => query.export_preset = Some((value.into(), values[1].into())),
            "--visits" => query.visits = true,
            "--csv" => query.csv = value.into(),
            "--html" => query.html = value.into(),
            "--since" => query.since = value.into(),
            "--purge-client-data" => query.purge = true,
            "--older-than" => {
                let days = parse_int(value);
                query.older_than =
                    Some(days.ok_or_else(|| format!("argument {name}: invalid int value: {}", repr(value)))?);
            }
            "--pc" => query.pc = Some(value.into()),
            "--yes" => query.yes = true,
            "--list-actions" => query.list_actions = true,
            "--symptom" => query.symptom = Some(value.into()),
            "--live" => query.live = true,
            "--out" => query.out = value.into(),
            "--accept-risk" => {
                let risk =
                    RiskLevel::parse(value).filter(|risk| matches!(risk, RiskLevel::Moderate | RiskLevel::Destructive));
                query.accept_risk = Some(risk.ok_or_else(|| choice("MODERATE, DESTRUCTIVE"))?);
            }
            "--job-client" => query.job_client = value.into(),
            "--language" if matches!(value, "sk" | "en") => query.language = Some(value.into()),
            "--language" => return Err(choice("sk, en")),
            // --json is read from the whole command line, a refused one too.
            _ => {}
        }
    }
    unknown.extend(argv[end..].iter().map(String::as_str));
    if unknown.is_empty() {
        Ok(query)
    } else {
        Err(format!("unrecognized arguments: {}", unknown.join(" ")))
    }
}

/// `main._main_cli`: an update replaces the catalog, so it refuses the two
/// queries too; an open window refuses only what is more than a query.
/// `--visits` waits for neither. `taken`: the mutex is not ours.
fn refusal(argv: &[String], runs_nothing: bool, taken: impl Fn(&str) -> bool) -> Option<&'static str> {
    if argv.iter().any(|a| a == "--visits") {
        return None;
    }
    if taken("update") {
        return Some(UPDATING);
    }
    (!runs_nothing && taken("window")).then_some("PortableFix is already running.")
}

/// The window's mutex is taken and held to the end
/// (`main._acquire_single_instance_lock`): no window opens beside a batch or
/// while data is deleted.
fn mutex_taken(what: &str) -> bool {
    #[cfg(windows)]
    return match what {
        "update" => pfx_core::win::mutex_present(UPDATE_MUTEX),
        _ => !pfx_core::win::hold_mutex(WINDOW_MUTEX),
    };
    #[cfg(not(windows))]
    {
        let _ = what;
        false
    }
}

/// For `pfx engine`, whose parent has the window's mutex: the engine holds it
/// too, so that no window or update starts while it still ends a run after its
/// parent is gone. The mutex first, then the look at the update.
pub fn engine_refusal() -> Option<&'static str> {
    #[cfg(windows)]
    if !pfx_core::win::share_mutex(WINDOW_MUTEX) {
        return Some("PortableFix is running with other rights.");
    }
    mutex_taken("update").then_some(UPDATING)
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

/// The saved settings. With no writable folder there are none: the defaults.
pub fn saved_settings(root: &Path) -> Settings {
    // A mistyped --root must not be created by the search for a writable folder.
    let state_dir =
        root.is_dir().then(|| resolve_writable_base_dir(root, &|name| std::env::var_os(name)).ok()).flatten();
    state_dir.map_or_else(Settings::default, |(dir, _)| load_settings(&dir))
}

fn unsupported_os() -> bool {
    #[cfg(windows)]
    return !pfx_app::sysinfo::is_windows_10_or_later();
    #[cfg(not(windows))]
    true
}

/// `cli._run_command`; Err is one refusal line with exit code 1.
fn answer(argv: &[String]) -> Result<Answer, String> {
    let mut query = parse(argv)?;
    let is_query = query.list_actions || query.symptom.is_some();
    let runs_nothing = is_query && !(query.export_preset.is_some() || query.visits || query.purge);
    if let Some(why) = refusal(argv, runs_nothing, mutex_taken) {
        return Err(why.into());
    }
    let refused = |code, why: &str| Ok((code, vec![], vec![format!("[PortableFix] {why}")]));
    if unsupported_os() {
        return refused(EXIT_UNSUPPORTED_OS, "Windows 10 or later is required.");
    }
    query.root = crate::absolute_root(query.root)?;
    let raw_temp = temp::raw_temp_dir();
    if temp::compute_protected_child(&query.root, &raw_temp, temp::resolve(&raw_temp).as_deref()).is_some() {
        return refused(EXIT_FROM_TEMP, "Refusing to run from the temp folder - copy PortableFix elsewhere first.");
    }
    // A mistyped --root must not be created by the search for a writable folder.
    if !query.root.is_dir() {
        return Err(format!("--root: no such folder: {}", query.root.display()));
    }
    // The settings are the app's own; --out only moves Reports, Logs and Backups.
    let (state_dir, storage_fallback) = resolve_writable_base_dir(&query.root, &|name| std::env::var_os(name))
        .map_err(|e| format!("internal error: RuntimeError({})", pyjson::repr(&text(&e))))?;
    let mut app = App { settings: load_settings(&state_dir), state_dir, storage_fallback };
    if !query.out.is_empty() {
        app.state_dir = python_path(&query.out);
        app.storage_fallback = false;
        std::fs::create_dir_all(&app.state_dir).map_err(|e| os_error(&e, &app.state_dir))?;
    }
    crate::note_state_dir(&app.state_dir);
    #[cfg(windows)]
    {
        if let Some((name, file)) = &query.export_preset {
            return crate::preset::export(name, file, &app.settings);
        }
        if query.visits {
            return crate::client_data::visits(&query, &app);
        }
        if query.purge {
            return crate::client_data::purge(&query, &app.state_dir);
        }
        if !is_query && query.preset.is_empty() {
            return Err("--preset is required".into());
        }
        if !is_query {
            return crate::preset::run(&query, app, argv.iter().any(|a| a == "--json"));
        }
    }
    let (modules, errors) = crate::load_modules(&query.root, !query.unverified);
    let language = query.language.take().unwrap_or(app.settings.language);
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
    let help = argv.iter().any(|a| a == "--help" || a == "-h");
    let (code, fields, lines) = if help {
        (EXIT_OK, vec![], vec![HELP.trim_end().to_owned()])
    } else {
        answer(argv).unwrap_or_else(|e| (EXIT_ERROR, vec![], vec![format!("[PortableFix] {e}")]))
    };
    // From argv, not the parsed line: a refused command line is JSON too.
    print(&output(!help && argv.iter().any(|a| a == "--json"), code, fields, &lines));
    ExitCode::from(code)
}

/// What a command prints, as text or as the object of `--json`.
pub fn output(json: bool, code: u8, fields: Vec<(Value, Value)>, lines: &[String]) -> String {
    if !json {
        return lines.iter().map(|line| format!("{line}\n")).collect();
    }
    let mut object = vec![(text("exit_code"), Value::Int(code.into()))];
    object.extend(fields);
    object.push((text("messages"), Value::Seq(lines.iter().map(|line| text(line)).collect())));
    pyjson::dumps_indented(&Value::Map(object)) + "\n"
}

/// Python's text-mode stdout. A closed pipe is not an error (`pfx --list-actions
/// | head`) and must not stop a batch.
pub fn print(output: &str) {
    let output = if cfg!(windows) { output.replace('\n', "\r\n") } else { output.to_owned() };
    let mut stdout = std::io::stdout().lock();
    let _ = stdout.write_all(output.as_bytes()).and_then(|()| stdout.flush());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(line: &[&str]) -> Vec<String> {
        line.iter().map(|a| a.to_string()).collect()
    }

    #[test]
    fn only_a_command_line_of_portablefix_without_a_command_is_taken() {
        assert!(wanted(&argv(&["--json", "--symptom=x"])));
        assert!(wanted(&argv(&["--live", "--preset", "quick_clean"])));
        assert!(!wanted(&argv(&["run", "x", "--symptom", "y"])));
        assert!(!wanted(&argv(&["--root", "x"])));
        assert!(wanted(&argv(&["--help"])) && wanted(&argv(&["-h"])));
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
    fn an_empty_pc_name_is_refused_and_never_means_every_pc() {
        for value in ["", "  "] {
            let query = parse(&argv(&["--purge-client-data", "--yes", "--pc", value])).unwrap();
            assert_eq!(query.pc.as_deref(), Some(value));
            #[cfg(windows)]
            {
                let refused = crate::client_data::purge(&query, std::path::Path::new("no-such-folder")).err();
                assert_eq!(refused.as_deref(), Some("--pc: NAME must not be empty"));
            }
        }
        assert_eq!(parse(&argv(&["--purge-client-data"])).unwrap().pc, None);
    }

    #[test]
    fn an_update_refuses_everything_and_a_window_only_more_than_a_query() {
        let line = argv(&["--list-actions"]);
        let refused = |runs_nothing, taken: &str| refusal(&line, runs_nothing, |what| what == taken);
        assert!(refused(true, "update").unwrap().starts_with("An update is being installed"));
        assert_eq!(refused(true, "window"), None);
        assert_eq!(refused(false, "window"), Some("PortableFix is already running."));
        assert_eq!(refused(false, "nothing"), None);
        assert_eq!(refusal(&argv(&["--visits"]), false, |_| true), None);
    }
    /// The same command lines through argparse (`rust_oracle.py cli-args`).
    #[test]
    fn random_command_lines_are_read_like_argparse_reads_them() {
        let Some(path) = std::env::var_os("PFX_CLI_ORACLE") else {
            assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "PFX_CLI_ORACLE is not set");
            eprintln!("skipped: PFX_CLI_ORACLE is not set (scripts/rust_oracle.py cli-args)");
            return;
        };
        let Value::Seq(cases) = pyjson::loads(&std::fs::read_to_string(path).unwrap()).unwrap() else { panic!() };
        let (mut read, mut refused) = (0, 0);
        for case in &cases {
            let Some(Value::Seq(line)) = case.get("argv") else { panic!("{case:?}") };
            let line: Vec<String> = line.iter().map(|a| a.as_str().unwrap().to_owned()).collect();
            let expected = case.get("args").unwrap();
            match parse(&line) {
                Err(why) => {
                    assert_eq!(case.get("error").and_then(Value::as_str), Some(why.as_str()), "{line:?}");
                    refused += 1;
                }
                Ok(q) => {
                    let or_none = |s: &str| if s.is_empty() { Value::Null } else { text(s) };
                    let export = q.export_preset.map(|(name, file)| Value::Seq(vec![text(&name), text(&file)]));
                    let ours = [
                        ("preset", or_none(&q.preset)),
                        ("export_preset", export.unwrap_or(Value::Null)),
                        ("visits", Value::Bool(q.visits)),
                        ("csv", or_none(&q.csv)),
                        ("html", or_none(&q.html)),
                        ("since", or_none(&q.since)),
                        ("purge_client_data", Value::Bool(q.purge)),
                        ("older_than", q.older_than.map_or(Value::Null, |days| Value::Int(days.into()))),
                        ("pc", or_none(q.pc.as_deref().unwrap_or_default())),
                        ("yes", Value::Bool(q.yes)),
                        ("list_actions", Value::Bool(q.list_actions)),
                        ("symptom", q.symptom.map_or(Value::Null, |complaint| text(&complaint))),
                        ("live", Value::Bool(q.live)),
                        ("out", or_none(&q.out)),
                        ("accept_risk", q.accept_risk.map_or(Value::Null, |risk| text(risk.as_str()))),
                        ("job_client", or_none(&q.job_client)),
                        ("language", q.language.map_or(Value::Null, |language| text(&language))),
                    ];
                    for (name, value) in ours {
                        assert_eq!(expected.get(name), Some(&value), "{name} of {line:?}");
                    }
                    read += 1;
                }
            }
        }
        println!("command lines: {read} read the same, {refused} refused the same");
        assert!(read > 1000 && refused > 1000);
    }
}

//! `pfx engine`: one action after another for the program that started it.
//! Requests come as JSON lines on stdin, replies go as JSON lines to stdout
//! (rust/README.md, "pfx engine"; the message shapes are those of section 5 of
//! docs/superpowers/specs/2027-01-rust-elevated-broker-protocol.md). There is no
//! pipe and no pairing: only the parent holds the two ends.
//!
//! A request names an action and its items, never command text, a path or a
//! folder. It then goes the way of `pfx run` and `pfx check` ([`crate::run_one`],
//! [`crate::check_state`]), with every gate of theirs. The catalog is loaded
//! and verified once, at the start.
//!
//! When stdin ends (the parent closed it or died) the run in progress is
//! ended, its cleanup command finishes, its records are written, and pfx ends.

use crate::{Args, Catalog, Event};
use pfx_core::exec::{CancelHandle, RunOutcome};
use pfx_core::model::RiskLevel;
use pfx_core::plan;
use pfx_core::pyjson;
use pfx_core::value::Value;
use serde::Deserialize;
use std::io::{BufRead, Read, Write};
use std::path::Path;
use std::process::ExitCode;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

const PROTOCOL: i128 = 1;
/// 500 item ids of 200 characters fit five times.
const MAX_REQUEST: u64 = 1 << 20;

/// An unknown, repeated or missing field and a wrong type are errors.
#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Check {
        seq: u64,
        action: String,
    },
    Items {
        seq: u64,
        action: String,
    },
    Preview {
        seq: u64,
        action: String,
        #[serde(default)]
        items: Vec<String>,
    },
    Run {
        seq: u64,
        action: String,
        #[serde(default)]
        items: Vec<String>,
        language: Option<Language>,
        accept_risk: Option<AcceptRisk>,
        restore_point: Option<Backup>,
        hive_backup: Option<Backup>,
    },
    Cancel {
        seq: u64,
        run_id: String,
    },
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Language {
    Sk,
    En,
}

#[derive(Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum AcceptRisk {
    Moderate,
    Destructive,
}

/// What became of the restore point, or of the registry backup, before the
/// action, as the parent tells it.
#[derive(Clone, Copy, Debug, PartialEq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Backup {
    Done,
    /// Not made.
    Declined,
    /// Not made, and a person who was told so confirmed going on without it: the
    /// only way past "no restore point" for DESTRUCTIVE.
    DeclinedConfirmed,
}

impl Backup {
    pub fn as_str(self) -> &'static str {
        match self {
            Backup::Done => "done",
            Backup::Declined => "declined",
            Backup::DeclinedConfirmed => "declined_confirmed",
        }
    }
}

type Fields = Vec<(&'static str, Value)>;
/// The code and the text of an `error` reply.
type Refused = (&'static str, String);
type Send<'a> = &'a (dyn Fn(&Value) + Sync);
type Work<'a> =
    &'a (dyn Fn(&Args, &str, &CancelHandle, &mut dyn FnMut(&'static str, Fields)) -> Result<Fields, Refused> + Sync);
/// The run in progress, for `cancel`, Ctrl+C and the end of stdin.
type Current = Arc<Mutex<Option<(String, CancelHandle)>>>;

fn text(s: &str) -> Value {
    Value::Str(s.to_owned())
}

fn list(items: &[String]) -> Value {
    Value::Seq(items.iter().map(|item| text(item)).collect())
}

fn reply(kind: &str, seq: Option<u64>, fields: Fields) -> Value {
    let head = [("type", text(kind)), ("seq", seq.map_or(Value::Null, |seq| Value::Int(seq.into())))];
    Value::Map(head.into_iter().chain(fields).map(|(key, value)| (text(key), value)).collect())
}

pub fn error(seq: Option<u64>, code: &str, why: &str) -> Value {
    reply("error", seq, vec![("code", text(code)), ("text", text(why))])
}

/// One line, ASCII only: the parent's code page does not matter. False: nobody
/// can read it any more.
pub fn send(reply: &Value) -> bool {
    let line = pyjson::dumps(reply, true) + "\n";
    let mut stdout = std::io::stdout().lock();
    stdout.write_all(line.as_bytes()).and_then(|()| stdout.flush()).is_ok()
}

fn lock(current: &Current) -> MutexGuard<'_, Option<(String, CancelHandle)>> {
    current.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The parent is gone: ends the run in progress, but not its cleanup.
fn stop(current: &Current) {
    if let Some((_, run)) = &*lock(current) {
        run.stop();
    }
}

/// The request as the command line of the same command of pfx. `start` gives
/// the folders and the user; everything of a single run comes from the request.
fn job(request: Request, start: &Args) -> (u64, Args) {
    let (command, apply, seq, action, items, language, accepted, backups) = match request {
        Request::Check { seq, action } => ("check", false, seq, action, vec![], None, None, (None, None)),
        Request::Items { seq, action } => ("items", false, seq, action, vec![], None, None, (None, None)),
        Request::Preview { seq, action, items } => ("run", false, seq, action, items, None, None, (None, None)),
        Request::Run { seq, action, items, language, accept_risk, restore_point, hive_backup } => {
            ("run", true, seq, action, items, language, accept_risk, (restore_point, hive_backup))
        }
        Request::Cancel { .. } => unreachable!("answered by serve"),
    };
    let language = language.map(|language| match language {
        Language::Sk => "sk".to_owned(),
        Language::En => "en".to_owned(),
    });
    let args = Args {
        command: command.into(),
        action: Some(action),
        apply,
        items,
        language: language.unwrap_or_else(|| start.language.clone()),
        accept_risk: accepted.map(|risk| match risk {
            AcceptRisk::Moderate => RiskLevel::Moderate,
            AcceptRisk::Destructive => RiskLevel::Destructive,
        }),
        restore_point: backups.0,
        hive_backup: backups.1,
        ..start.clone()
    };
    (seq, args)
}

/// Answers requests until `input` ends. Each gets exactly one `result` or
/// `error` with its seq; one action runs at a time.
fn serve(mut input: impl BufRead, send: Send, start: &Args, current: &Current, work: Work) {
    let mut last_seq = None;
    std::thread::scope(|scope| {
        let mut worker: Option<std::thread::ScopedJoinHandle<()>> = None;
        loop {
            let mut line = Vec::new();
            let _ = input.by_ref().take(MAX_REQUEST + 1).read_until(b'\n', &mut line);
            if line.last() != Some(&b'\n') {
                // The end. A line without its line break is cut off: never acted on.
                if line.len() as u64 > MAX_REQUEST {
                    send(&error(None, "too_long", "a request is longer than 1 MiB - the engine ends"));
                }
                break;
            }
            let request = match serde_json::from_slice::<Request>(&line) {
                Ok(request) => request,
                Err(why) => {
                    let seq = serde_json::from_slice::<serde_json::Value>(&line).ok().and_then(|r| r["seq"].as_u64());
                    send(&error(seq, "bad_request", &why.to_string()));
                    continue;
                }
            };
            let seq = match &request {
                Request::Check { seq, .. }
                | Request::Items { seq, .. }
                | Request::Preview { seq, .. }
                | Request::Run { seq, .. }
                | Request::Cancel { seq, .. } => *seq,
            };
            if last_seq >= Some(seq) {
                send(&error(Some(seq), "bad_request", "seq must be higher than in every request before"));
                continue;
            }
            last_seq = Some(seq);
            let running = lock(current).clone();
            if let Request::Cancel { run_id, .. } = &request {
                match running.filter(|(id, _)| id == run_id) {
                    Some((_, run)) => {
                        run.cancel();
                        send(&reply("result", Some(seq), vec![("run_id", text(run_id))]));
                    }
                    None => send(&error(Some(seq), "not_running", "this run is not in progress")),
                }
                continue;
            }
            if let Some((run_id, _)) = running {
                send(&error(Some(seq), "busy", &format!("run {run_id} is in progress")));
                continue;
            }
            if let Some(ended) = worker.take() {
                let _ = ended.join();
            }
            let (seq, args) = job(request, start);
            let (run_id, handle) = (crate::new_run_id(), CancelHandle::default());
            *lock(current) = Some((run_id.clone(), handle.clone()));
            send(&reply("started", Some(seq), vec![("run_id", text(&run_id))]));
            worker = Some(scope.spawn(move || {
                let answer = work(&args, &run_id, &handle, &mut |kind, fields| send(&reply(kind, Some(seq), fields)));
                // Free before the reply: the parent may send its next request at once.
                *lock(current) = None;
                send(&match answer {
                    Ok(fields) => reply("result", Some(seq), [vec![("run_id", text(&run_id))], fields].concat()),
                    Err((code, why)) => error(Some(seq), code, &why),
                });
            }));
        }
        stop(current);
    });
}

fn outcome(ran: &RunOutcome) -> Fields {
    vec![
        ("exit_code", Value::Int(ran.exit_code.into())),
        ("output", list(&ran.captured_output)),
        ("pfjson", Value::Seq(ran.pfjson.clone())),
        ("check_state", ran.check_state.map_or(Value::Null, text)),
        ("already_applied", Value::Bool(ran.skipped_applied)),
    ]
}

fn work(
    args: &Args,
    catalog: &Catalog,
    run_id: &str,
    cancel: &CancelHandle,
    tell: &mut dyn FnMut(&'static str, Fields),
) -> Result<Fields, Refused> {
    let refused = |why: String| ("refused", why);
    let (_, action) = crate::find_action(args, catalog).map_err(|why| ("unknown_action", why))?;
    match args.command.as_str() {
        "check" => Ok(outcome(&crate::check_state(args, catalog, cancel).map_err(refused)?)),
        "items" => {
            let (user, _, _) = crate::run_target(args).map_err(refused)?;
            let listed = crate::list_items(action, user.as_ref(), cancel).map_err(refused)?;
            let ids = if listed.exit_code == 0 { plan::parse_item_ids(&listed.captured_output) } else { vec![] };
            Ok([outcome(&listed), vec![("items", list(&ids))]].concat())
        }
        _ => {
            if !args.items.is_empty() && action.items_command.is_none() {
                return Err(refused(format!("{} takes no items", action.id)));
            }
            let mut tell = |event: Event| match event {
                Event::Line(line) => tell("line", vec![("text", text(line))]),
                Event::Finding(finding, _) => tell("finding", vec![("finding", finding.clone())]),
                Event::Heading(_) => {}
            };
            let ran = crate::run_one(args, catalog, run_id, cancel, &mut tell)
                .map_err(refused)?
                .ok_or_else(|| refused(format!("{}: no item to work on", action.id)))?;
            let more = vec![
                ("undo_steps", list(&ran.undo.steps)),
                ("irreversible", text(&ran.undo.irreversible)),
                ("recorded", Value::Bool(ran.recorded)),
            ];
            Ok([outcome(&ran.outcome), more].concat())
        }
    }
}

pub fn run(args: &Args) -> Result<ExitCode, String> {
    if args.redact {
        return Err("--redact: a result holds the full output, the program that shows it masks it".into());
    }
    if let Some(why) = crate::query::engine_refusal() {
        return Err(format!("refused: {why}"));
    }
    if let Some(why) = crate::other_version(&args.root) {
        return Err(format!("refused: {why}"));
    }
    let catalog = crate::runnable_catalog(args)?;
    crate::note_state_dir(args.state_dir.as_ref().map_or(&args.root, |dir| Path::new(dir)));
    let current = Current::default();
    #[cfg(windows)]
    {
        let current = current.clone();
        pfx_core::win::on_ctrl_c(move || {
            if let Some((_, run)) = &*lock(&current) {
                run.cancel();
            }
        });
    }
    let send = |reply: &Value| {
        if !send(reply) {
            stop(&current);
        }
    };
    send(&reply(
        "hello",
        None,
        vec![
            ("protocol", Value::Int(PROTOCOL)),
            ("version", text(pfx_app::app_version())),
            ("errors", list(&catalog.1)),
        ],
    ));
    serve(std::io::stdin().lock(), &send, args, &current, &|args, run_id, cancel, tell| {
        work(args, &catalog, run_id, cancel, tell)
    });
    Ok(ExitCode::SUCCESS)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;
    use std::time::Duration;

    /// The parent's side: what it writes, and the replies as they come.
    struct Parent {
        input: Option<std::io::PipeWriter>,
        replies: mpsc::Receiver<String>,
        engine: std::thread::JoinHandle<()>,
    }

    impl Parent {
        /// An engine whose actions change nothing: "wait" runs until it is
        /// cancelled, "gone" is refused, any other tells how it was asked for.
        fn start() -> Parent {
            let (reader, writer) = std::io::pipe().unwrap();
            let (tx, replies) = mpsc::channel();
            let tx = Mutex::new(tx);
            let engine = std::thread::spawn(move || {
                let start = Args { language: "en".into(), apply: true, items: vec!["x".into()], ..Args::default() };
                let send = |reply: &Value| tx.lock().unwrap().send(pyjson::dumps(reply, true)).unwrap();
                let work = |args: &Args,
                            _: &str,
                            cancel: &CancelHandle,
                            tell: &mut dyn FnMut(&'static str, Fields)|
                 -> Result<Fields, Refused> {
                    match args.action.as_deref().unwrap() {
                        "gone" => return Err(("refused", "no".into())),
                        "wait" => {
                            tell("line", vec![("text", text("going"))]);
                            while !cancel.is_cancelled() {
                                std::thread::sleep(Duration::from_millis(1));
                            }
                        }
                        _ => {}
                    }
                    let risk = args.accept_risk.map_or("none", RiskLevel::as_str);
                    let asked = [&args.command, &args.apply.to_string(), &args.language, risk, &args.items.join("+")];
                    Ok(vec![("asked", text(&asked.join(" "))), ("cancelled", Value::Bool(cancel.is_cancelled()))])
                };
                serve(std::io::BufReader::new(reader), &send, &start, &Current::default(), &work);
            });
            Parent { input: Some(writer), replies, engine }
        }

        fn write(&mut self, bytes: &[u8]) {
            self.input.as_mut().unwrap().write_all(bytes).unwrap();
        }

        fn next(&self) -> serde_json::Value {
            serde_json::from_str(&self.replies.recv_timeout(Duration::from_secs(20)).unwrap()).unwrap()
        }

        fn ask(&mut self, request: &str) -> serde_json::Value {
            self.write(format!("{request}\n").as_bytes());
            self.next()
        }

        /// Everything still said after the end of the input.
        fn close(mut self) -> Vec<serde_json::Value> {
            self.input = None;
            self.engine.join().unwrap();
            self.replies.iter().map(|line| serde_json::from_str(&line).unwrap()).collect()
        }
    }

    #[test]
    fn a_request_sets_everything_of_its_run() {
        let mut parent = Parent::start();
        for (seq, request, asked) in [
            (1, r#""type":"check","action":"a""#, "check false en none "),
            (2, r#""type":"items","action":"a""#, "items false en none "),
            (3, r#""type":"preview","action":"a""#, "run false en none "),
            (4, r#""type":"preview","action":"a","items":["i","j"]"#, "run false en none i+j"),
            (5, r#""type":"run","action":"a""#, "run true en none "),
            (
                9,
                r#""type":"run","action":"a","language":"sk","accept_risk":"MODERATE","items":["i"]"#,
                "run true sk MODERATE i",
            ),
        ] {
            let started = parent.ask(&format!("{{{request},\"seq\":{seq}}}"));
            assert_eq!((&started["type"], started["seq"].as_u64()), (&"started".into(), Some(seq)));
            let result = parent.next();
            assert_eq!((&result["type"], result["seq"].as_u64()), (&"result".into(), Some(seq)));
            assert_eq!(result["run_id"], started["run_id"]);
            assert_eq!(result["asked"], asked);
        }
        parent.ask(r#"{"type":"run","seq":10,"action":"gone"}"#);
        let refused = parent.next();
        assert_eq!((&refused["type"], &refused["code"]), (&"error".into(), &"refused".into()));
        assert!(parent.close().is_empty());
    }

    #[test]
    fn malformed_requests_are_refused_and_run_nothing() {
        let mut parent = Parent::start();
        for (request, seq) in [
            ("", None),
            ("x", None),
            ("[]", None),
            ("null", None),
            ("5", None),
            (r#"{"type":"run","seq":1,"action":"a"} {}"#, None),
            (r#"{"type":"run","seq":1,"action":"a""#, None),
            (r#"{"seq":1,"action":"a"}"#, Some(1)),
            (r#"{"type":"run","action":"a"}"#, None),
            (r#"{"type":"run","seq":-1,"action":"a"}"#, None),
            (r#"{"type":"run","seq":1.0,"action":"a"}"#, None),
            (r#"{"type":"run","seq":"1","action":"a"}"#, None),
            (r#"{"type":"run","seq":99999999999999999999,"action":"a"}"#, None),
            (r#"{"type":"run","seq":1}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":5}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":null}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","items":"i"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","items":[1]}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","items":null}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","language":"de"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","accept_risk":"moderate"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","accept_risk":"REQUIRES_REBOOT"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","accept_risk":true}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","restore_point":"no"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","backup":"done"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","hive_backup":true}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","restore_point":"confirmed"}"#, Some(1)),
            // Repeated and unknown keys, and what a request may never carry.
            (r#"{"type":"run","seq":1,"action":"a","action":"b"}"#, Some(1)),
            (r#"{"type":"check","type":"run","seq":1,"action":"a"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","command":"calc"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","state_dir":"C:\\x"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","root":"C:\\x"}"#, Some(1)),
            (r#"{"type":"run","seq":1,"action":"a","allow_modified_modules":true}"#, Some(1)),
            (r#"{"type":"preview","seq":1,"action":"a","accept_risk":"MODERATE"}"#, Some(1)),
            (r#"{"type":"check","seq":1,"action":"a","items":["i"]}"#, Some(1)),
            (r#"{"type":"cancel","seq":1}"#, Some(1)),
            (r#"{"type":"undo","seq":1,"run_id":"r"}"#, Some(1)),
            (r#"{"type":"RUN","seq":1,"action":"a"}"#, Some(1)),
        ] {
            let error = parent.ask(request);
            assert_eq!((&error["type"], &error["code"]), (&"error".into(), &"bad_request".into()), "{request}");
            assert_eq!(error["seq"].as_u64(), seq, "{request}");
        }
        parent.write(b"{\"type\":\"run\",\"seq\":1,\"action\":\"\xff\"}\n");
        assert_eq!(parent.next()["code"], "bad_request");
        // None of them counted: seq 1 is still free, and only once.
        assert_eq!(parent.ask(r#"{"type":"check","seq":1,"action":"a"}"#)["type"], "started");
        assert_eq!(parent.next()["type"], "result");
        for seq in [1, 0] {
            assert_eq!(parent.ask(&format!(r#"{{"type":"check","seq":{seq},"action":"a"}}"#))["code"], "bad_request");
        }
        assert!(parent.close().is_empty());
    }

    #[test]
    fn a_request_cut_off_or_too_long_is_not_acted_on() {
        let mut parent = Parent::start();
        parent.write(br#"{"type":"run","seq":1,"action":"a"}"#);
        assert!(parent.close().is_empty());

        let mut parent = Parent::start();
        // The engine may be gone before the last bytes are written.
        let mut line = br#"{"type":"run","seq":1,"action":""#.to_vec();
        line.resize(MAX_REQUEST as usize + 1, b'a');
        parent.write(&line);
        assert_eq!(parent.next()["code"], "too_long");
        assert!(parent.close().is_empty());
    }

    #[test]
    fn one_run_at_a_time_and_only_its_own_id_cancels_it() {
        let mut parent = Parent::start();
        assert_eq!(parent.ask(r#"{"type":"cancel","seq":1,"run_id":"r"}"#)["code"], "not_running");
        let run_id = parent.ask(r#"{"type":"run","seq":2,"action":"wait"}"#)["run_id"].as_str().unwrap().to_owned();
        let line = parent.next();
        assert_eq!((&line["type"], &line["seq"], &line["text"]), (&"line".into(), &2.into(), &"going".into()));
        assert_eq!(parent.ask(r#"{"type":"check","seq":3,"action":"a"}"#)["code"], "busy");
        assert_eq!(parent.ask("x")["code"], "bad_request");
        assert_eq!(parent.ask(r#"{"type":"cancel","seq":4,"run_id":"other"}"#)["code"], "not_running");
        let cancel = format!(r#"{{"type":"cancel","seq":5,"run_id":"{run_id}"}}"#);
        let mut ended = [parent.ask(&cancel), parent.next()];
        ended.sort_by_key(|reply| reply["seq"].as_u64());
        assert_eq!((&ended[0]["seq"], &ended[0]["cancelled"]), (&2.into(), &true.into()));
        assert_eq!((&ended[1]["seq"], &ended[1]["type"]), (&5.into(), &"result".into()));
        // The next one starts with a clean slate.
        parent.ask(r#"{"type":"check","seq":6,"action":"a"}"#);
        assert_eq!(parent.next()["cancelled"], false);
        assert!(parent.close().is_empty());
    }

    #[test]
    fn the_end_of_the_input_cancels_the_run_and_waits_for_it() {
        let mut parent = Parent::start();
        parent.ask(r#"{"type":"run","seq":1,"action":"wait"}"#);
        parent.next();
        let last = parent.close();
        assert_eq!(last.len(), 1);
        assert_eq!((&last[0]["type"], &last[0]["cancelled"]), (&"result".into(), &true.into()));
    }

    /// The real gates behind the protocol, on the catalog of the repository.
    #[test]
    fn requests_pass_the_gates_of_pfx_run() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let catalog = pfx_core::catalog::load_catalog(&root, false, &[]);
        let start = Args { root, language: "en".into(), ..Args::default() };
        let ask = |request: String| {
            let (_, args) = job(serde_json::from_str(&request).unwrap(), &start);
            let mut nothing = |_: &'static str, _: Fields| panic!("something was started");
            work(&args, &catalog, "gates", &CancelHandle::default(), &mut nothing).unwrap_err()
        };
        let id = |pick: &dyn Fn(&pfx_core::model::ActionDef) -> bool| {
            catalog.0.iter().flat_map(|m| &m.actions).find(|a| pick(a)).unwrap().id.clone()
        };
        let run = |id: &str, more: &str| ask(format!(r#"{{"type":"run","seq":1,"action":"{id}"{more}}}"#));
        assert_eq!(run("no_such_action", "").0, "unknown_action");
        assert_eq!(ask(r#"{"type":"check","seq":1,"action":"../x"}"#.into()).0, "unknown_action");
        let moderate = id(&|a| a.risk == RiskLevel::Moderate && !a.restarts_pc);
        assert!(run(&moderate, "").1.contains("the accepted risk is SAFE"));
        let destructive = id(&|a| a.risk == RiskLevel::Destructive && !a.restarts_pc);
        assert!(run(&destructive, r#","accept_risk":"MODERATE""#).1.contains("the accepted risk is MODERATE"));
        let restarts = id(&|a| a.restarts_pc);
        assert!(run(&moderate, r#","accept_risk":"MODERATE""#).1.contains("restore_point must be given"));
        let accepted = r#","accept_risk":"DESTRUCTIVE","restore_point":"declined""#;
        assert!(run(&destructive, accepted).1.contains("hive_backup must be given"));
        let declined = run(&destructive, &format!(r#"{accepted},"hive_backup":"done""#));
        assert!(declined.1.contains("not run without a restore point"));
        let restart = run(&restarts, r#","accept_risk":"DESTRUCTIVE","restore_point":"done""#);
        assert!(restart.1.contains("restarts Windows"));
        let plain = id(&|a| a.risk == RiskLevel::Safe && a.items_command.is_none() && a.check_command.is_none());
        assert!(run(&plain, r#","items":["x"]"#).1.contains("takes no items"));
        for kind in ["check", "items"] {
            assert_eq!(ask(format!(r#"{{"type":"{kind}","seq":1,"action":"{plain}"}}"#)).0, "refused");
        }
    }
}

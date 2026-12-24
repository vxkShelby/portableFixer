//! P0.2 Slint bake-off window. Runs no action, starts no process, writes only the --bench file.
#![cfg_attr(not(test), windows_subsystem = "windows")]
slint::include_modules!();
mod texts;
mod win;
include!(concat!(env!("OUT_DIR"), "/catalog.rs"));

use pfx_core::model::CATEGORIES;
use slint::winit_030::{
    winit::{self, event::WindowEvent},
    EventResult, WinitWindowAccessor,
};
use slint::{Color, ComponentHandle, Model, ModelRc, SharedString, Timer, TimerMode, VecModel};
use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::{Duration, Instant};
use texts::tr;
use windows_sys::Win32::Graphics::Gdi::*;

const LINES: usize = 20_000;

struct Action {
    group: usize,
    title: [String; 2],
    desc: [String; 2],
    risk: i32,
    checked: bool,
}

fn load_actions() -> Vec<Action> {
    let mut out = Vec::new();
    for (path, text) in CATALOG {
        let m = pfx_core::catalog::load_module(path, text).unwrap_or_else(|e| panic!("{path}: {e:?}"));
        let group = CATEGORIES.iter().position(|c| *c == m.category).expect("known category");
        out.extend(m.actions.into_iter().map(|a| Action {
            group,
            risk: a.risk as i32,
            title: [a.label_sk, a.label_en],
            desc: [a.description_sk, a.description_en],
            checked: false,
        }));
    }
    out.sort_by_key(|a| a.group);
    out
}

struct State {
    actions: Vec<Action>,
    open: [bool; CATEGORIES.len()],
    query: String,
    risk: i32,
    /// What each visible row stands for: a group header or an index into `actions`.
    rows: Vec<Result<usize, usize>>,
}

impl State {
    fn matches(&self, a: &Action, lang: i32) -> bool {
        (self.risk < 0 || a.risk == self.risk)
            && (self.query.is_empty()
                || a.title[lang as usize].to_lowercase().contains(&self.query)
                || a.desc[lang as usize].to_lowercase().contains(&self.query))
    }

    fn row(&self, r: Result<usize, usize>, lang: i32) -> ActionRow {
        match r {
            Ok(g) => {
                let hits = self.actions.iter().filter(|a| a.group == g && self.matches(a, lang)).count();
                ActionRow {
                    header: true,
                    title: tr(lang, &format!("category_{}", CATEGORIES[g].to_lowercase())).into(),
                    open: self.open[g],
                    count: hits.to_string().into(),
                    ..Default::default()
                }
            }
            Err(i) => {
                let a = &self.actions[i];
                ActionRow {
                    title: a.title[lang as usize].as_str().into(),
                    desc: a.desc[lang as usize].as_str().into(),
                    risk: a.risk,
                    checked: a.checked,
                    ..Default::default()
                }
            }
        }
    }

    fn rebuild(&mut self, lang: i32) -> Vec<ActionRow> {
        self.rows.clear();
        for g in 0..CATEGORIES.len() {
            let hits: Vec<usize> = (0..self.actions.len())
                .filter(|&i| self.actions[i].group == g && self.matches(&self.actions[i], lang))
                .collect();
            if hits.is_empty() {
                continue;
            }
            self.rows.push(Ok(g));
            if self.open[g] {
                self.rows.extend(hits.into_iter().map(Err));
            }
        }
        self.rows.iter().map(|&r| self.row(r, lang)).collect()
    }

    fn status(&self, lang: i32) -> SharedString {
        let shown = self.actions.iter().filter(|a| self.matches(a, lang)).count();
        let sel = self.actions.iter().filter(|a| a.checked).count();
        format!("{}: {shown} / {}   {}: {sel}", tr(lang, "shown"), self.actions.len(), tr(lang, "selected")).into()
    }
}

/// Adds program output to the lines. A `\r` that no `\n` follows rewrites the last line.
fn feed(lines: &mut Vec<String>, chunk: &str) {
    if lines.is_empty() {
        lines.push(String::new());
    }
    let mut chars = chunk.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\r' if chars.peek() == Some(&'\n') => {}
            '\r' => lines.last_mut().unwrap().clear(),
            '\n' => lines.push(String::new()),
            c => lines.last_mut().unwrap().push(c),
        }
    }
}

fn sample_line(i: usize) -> String {
    format!(
        "[{:02}:{:02}:{:02}] {i:05} Kontrola súboru C:\\Windows\\System32\\ľščťžýáíé_{i}.dll – „v poriadku“\n",
        i / 3600,
        i / 60 % 60,
        i % 60
    )
}

fn palette(mode: i32) -> (Colors, bool) {
    let c = |v: u32| Color::from_rgb_u8((v >> 16) as u8, (v >> 8) as u8, v as u8);
    if win::high_contrast() {
        let (bg, text, hi) = (win::sys(COLOR_WINDOW), win::sys(COLOR_WINDOWTEXT), win::sys(COLOR_HIGHLIGHT));
        let light = |k: Color| k.red() as u32 + k.green() as u32 + k.blue() as u32;
        let dark = light(bg) < light(text);
        let colors = Colors {
            bg,
            surface: bg,
            inset: bg,
            text,
            muted: text,
            line: text,
            accent: hi,
            on_accent: win::sys(COLOR_HIGHLIGHTTEXT),
            ok: text,
            warn: text,
            bad: text,
        };
        return (colors, dark);
    }
    // portablefix/gui/style.py
    if mode == 2 || mode == 0 && win::dark() {
        (
            Colors {
                bg: c(0x0b0e14),
                surface: c(0x141a24),
                inset: c(0x0d1118),
                text: c(0xd6e2f0),
                muted: c(0x8a97a8),
                line: c(0x1c2530),
                accent: c(0x2fe6ff),
                on_accent: c(0x06080c),
                ok: c(0x39ff88),
                warn: c(0xffb020),
                bad: c(0xff2d6f),
            },
            true,
        )
    } else {
        (
            Colors {
                bg: c(0xf3f5f9),
                surface: c(0xeef1f6),
                inset: c(0xffffff),
                text: c(0x1b2433),
                muted: c(0x55627a),
                line: c(0xd5dbe5),
                accent: c(0x00708c),
                on_accent: c(0xffffff),
                ok: c(0x0a7338),
                warn: c(0x8f5200),
                bad: c(0xc4123c),
            },
            false,
        )
    }
}

fn apply_theme(app: &App) {
    let (colors, dark) = palette(app.get_theme_mode());
    let t = app.global::<Theme>();
    t.set_c(colors);
    t.set_fs(14.0 * win::text_scale());
    app.global::<Palette>().set_color_scheme(if dark {
        slint::language::ColorScheme::Dark
    } else {
        slint::language::ColorScheme::Light
    });
    // The title bar follows the window's own theme choice, not only the system's.
    app.window().with_winit_window(|w| {
        let want = if dark { winit::window::Theme::Dark } else { winit::window::Theme::Light };
        if w.theme() != Some(want) {
            w.set_theme(Some(want));
        }
    });
}

fn updates() -> Vec<UpdateRow> {
    const NAMES: [&str; 12] = [
        "Mozilla Firefox",
        "7-Zip",
        "VLC media player",
        "Notepad++",
        "LibreOffice",
        "Google Chrome",
        "Účtovníctvo ŠŤASTNÝ",
        "Adobe Acrobat Reader",
        "Git",
        "PuTTY",
        "Žiadanky – klient",
        "Microsoft Edge WebView2 Runtime",
    ];
    (0..60)
        .map(|i| UpdateRow {
            name: format!("{} {}", NAMES[i % 12], if i < 12 { String::new() } else { format!("({})", i / 12 + 1) })
                .trim()
                .into(),
            current: format!("{}.{}.0", 100 + i * 7 % 40, i % 10).into(),
            new: format!("{}.{}.1", 101 + i * 7 % 40, i % 10).into(),
            source: if i % 5 == 0 { "msstore" } else { "winget" }.into(),
            checked: false,
        })
        .collect()
}

fn arg(name: &str) -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1).cloned())
}

struct Console {
    lines: RefCell<Vec<String>>,
    model: Rc<VecModel<SharedString>>,
}

impl Console {
    /// Adds output and shows it in the view that is on.
    fn write(&self, app: &App, chunk: &str) {
        let mut lines = self.lines.borrow_mut();
        let from = lines.len().max(1) - 1;
        feed(&mut lines, chunk);
        if app.get_as_list() {
            for (i, l) in lines.iter().enumerate().skip(from) {
                if i < self.model.row_count() {
                    self.model.set_row_data(i, l.into())
                } else {
                    self.model.push(l.into())
                }
            }
        } else {
            app.set_console_text(lines.join("\n").into());
        }
        app.invoke_follow();
    }

    /// The whole text into the view that was just switched on.
    fn reload(&self, app: &App) {
        let lines = self.lines.borrow();
        if app.get_as_list() {
            self.model.set_vec(lines.iter().map(SharedString::from).collect::<Vec<_>>());
        } else {
            app.set_console_text(lines.join("\n").into());
        }
    }
}

/// Runs `step` once per event-loop turn (so the window paints in between) and returns the time of each turn in ms.
fn paced(n: usize, limit: Duration, mut step: impl FnMut(usize) + 'static, done: impl FnOnce(Vec<f64>) + 'static) {
    let timer = Rc::new(Timer::default());
    let (keep, mut times, mut last, start) =
        (RefCell::new(Some(timer.clone())), Vec::new(), None::<Instant>, Instant::now());
    let mut done = Some(done);
    timer.start(TimerMode::Repeated, Duration::from_millis(1), move || {
        let now = Instant::now();
        if let Some(l) = last {
            times.push((now - l).as_secs_f64() * 1000.0);
        }
        last = Some(now);
        if times.len() >= n || start.elapsed() > limit {
            if let (Some(t), Some(d)) = (keep.borrow_mut().take(), done.take()) {
                t.stop();
                d(std::mem::take(&mut times));
            }
            return;
        }
        step(times.len());
    });
}

fn stats(name: &str, mut t: Vec<f64>) -> String {
    let (n, sum) = (t.len(), t.iter().sum::<f64>());
    t.sort_by(f64::total_cmp);
    let at = |q: f64| t.get(((n.max(1) - 1) as f64 * q) as usize).copied().unwrap_or(0.0);
    format!(
        "\"{name}\":{{\"turns\":{n},\"total_ms\":{sum:.0},\"median_ms\":{:.2},\"p95_ms\":{:.2},\"max_ms\":{:.2}}}",
        at(0.5),
        at(0.95),
        at(1.0)
    )
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    slint::BackendSelector::new().backend_name("winit".into()).renderer_name("software".into()).select()?;
    let app = App::new()?;
    app.global::<Tr>().on_get(|lang, key| tr(lang, &key).into());
    app.global::<Tr>().set_lang((arg("--lang").as_deref() == Some("en")) as i32);
    app.set_theme_mode(match arg("--theme").as_deref() {
        Some("light") => 1,
        Some("dark") => 2,
        _ => 0,
    });
    app.set_tab(arg("--tab").and_then(|t| t.parse().ok()).unwrap_or(0));
    app.set_as_list(arg("--console").as_deref() == Some("list"));
    apply_theme(&app);
    app.window().set_size(slint::LogicalSize::new(1000.0, 680.0));
    let weak = app.as_weak();
    app.window().on_winit_window_event(move |_, e| {
        // winit swallows WM_SETTINGCHANGE, so High Contrast and text size are read again when the window gets the focus.
        if matches!(e, WindowEvent::Focused(true) | WindowEvent::ThemeChanged(_)) {
            if let Some(app) = weak.upgrade() {
                apply_theme(&app)
            }
        }
        EventResult::Propagate
    });

    // Actions
    let st = Rc::new(RefCell::new(State {
        actions: load_actions(),
        open: [true; 10],
        query: String::new(),
        risk: -1,
        rows: vec![],
    }));
    let model = Rc::new(VecModel::<ActionRow>::default());
    app.set_actions(ModelRc::from(model.clone()));
    let refresh: Rc<dyn Fn()> = {
        let (weak, st, model) = (app.as_weak(), st.clone(), model.clone());
        Rc::new(move || {
            let app = weak.unwrap();
            let lang = app.global::<Tr>().get_lang();
            model.set_vec(st.borrow_mut().rebuild(lang));
            app.set_status(st.borrow().status(lang));
            app.set_action_row(app.get_action_row().clamp(0, model.row_count().max(1) as i32 - 1));
        })
    };
    refresh();
    app.on_search({
        let (st, r) = (st.clone(), refresh.clone());
        move |q| {
            st.borrow_mut().query = q.trim().to_lowercase();
            r()
        }
    });
    app.on_set_risk({
        let (st, r, weak) = (st.clone(), refresh.clone(), app.as_weak());
        move |risk| {
            st.borrow_mut().risk = risk;
            weak.unwrap().set_risk_filter(risk);
            r()
        }
    });
    app.on_fold_action({
        let (st, r) = (st.clone(), refresh.clone());
        move |i, open| {
            let row = st.borrow().rows.get(i as usize).copied();
            if let Some(Ok(g)) = row {
                st.borrow_mut().open[g] = open;
                r()
            }
        }
    });
    app.on_toggle_action({
        let (st, r, weak) = (st.clone(), refresh.clone(), app.as_weak());
        move |i| {
            let row = st.borrow().rows.get(i as usize).copied();
            match row {
                Some(Ok(g)) => {
                    let open = st.borrow().open[g];
                    st.borrow_mut().open[g] = !open;
                    r()
                }
                Some(Err(a)) => {
                    let app = weak.unwrap();
                    let lang = app.global::<Tr>().get_lang();
                    let mut st = st.borrow_mut();
                    st.actions[a].checked ^= true;
                    model.set_row_data(i as usize, st.row(Err(a), lang));
                    app.set_status(st.status(lang));
                }
                None => {}
            }
        }
    });

    // Updates
    let all = Rc::new(RefCell::new(updates()));
    let shown = Rc::new(VecModel::from(all.borrow().clone()));
    app.set_updates(ModelRc::from(shown.clone()));
    let upd_query = Rc::new(RefCell::new(String::new()));
    let show: Rc<dyn Fn()> = {
        let (all, shown, q) = (all.clone(), shown.clone(), upd_query.clone());
        Rc::new(move || {
            shown.set_vec(
                all.borrow()
                    .iter()
                    .filter(|u| u.name.to_lowercase().contains(q.borrow().as_str()))
                    .cloned()
                    .collect::<Vec<_>>(),
            )
        })
    };
    app.on_search_updates({
        let (s, q) = (show.clone(), upd_query);
        move |t| {
            *q.borrow_mut() = t.trim().to_lowercase();
            s()
        }
    });
    app.on_sort_updates({
        let (all, s, desc) = (all.clone(), show, Cell::new(-1));
        move |c| {
            let key = |u: &UpdateRow| match c {
                0 => u.name.to_lowercase(),
                1 => u.current.to_string(),
                2 => u.new.to_string(),
                _ => u.source.to_string(),
            };
            all.borrow_mut().sort_by_key(key);
            if desc.get() == c {
                all.borrow_mut().reverse();
                desc.set(-1)
            } else {
                desc.set(c)
            }
            s()
        }
    });
    app.on_toggle_update(move |i| {
        if let Some(mut u) = shown.row_data(i as usize) {
            u.checked ^= true;
            if let Some(a) = all.borrow_mut().iter_mut().find(|a| a.name == u.name) {
                a.checked = u.checked
            }
            shown.set_row_data(i as usize, u);
        }
    });

    // Console
    let con = Rc::new(Console { lines: RefCell::default(), model: Rc::new(VecModel::default()) });
    app.set_lines(ModelRc::from(con.model.clone()));
    let fill = {
        let con = con.clone();
        move |app: &App, turn: usize| {
            let chunk: String = (turn * 200..(turn + 1) * 200).map(sample_line).collect();
            con.write(app, &chunk)
        }
    };
    let step = {
        let con = con.clone();
        move |app: &App, i: usize| con.write(app, &format!("\rDISM {:>3} % [{:<50}]", i, "=".repeat(i / 2)))
    };
    app.on_fill({
        let (w, f) = (app.as_weak(), fill.clone());
        move || {
            let (w1, w2, f) = (w.clone(), w.clone(), f.clone());
            paced(
                LINES / 200,
                Duration::from_secs(120),
                move |i| f(&w1.unwrap(), i),
                move |t| w2.unwrap().set_note(format!("{:.0} ms", t.iter().sum::<f64>()).into()),
            );
        }
    });
    app.on_progress({
        let (w, f) = (app.as_weak(), step.clone());
        move || {
            let (w1, w2, f) = (w.clone(), w.clone(), f.clone());
            paced(
                101,
                Duration::from_secs(120),
                move |i| f(&w1.unwrap(), i),
                move |t| w2.unwrap().set_note(format!("{:.0} ms", t.iter().sum::<f64>()).into()),
            );
        }
    });
    app.on_copy_lines({
        let (w, con) = (app.as_weak(), con.clone());
        move |a, b| {
            let app = w.unwrap();
            let lines = con.lines.borrow();
            let Some(sel) = lines.get(a.max(0) as usize..=(b.max(0) as usize).min(lines.len().max(1) - 1)) else {
                return;
            };
            app.invoke_put_clipboard(sel.join("\r\n").into());
            app.set_note(format!("{}: {}", tr(app.global::<Tr>().get_lang(), "copied"), sel.len()).into());
        }
    });

    // Shell
    app.on_next_theme({
        let w = app.as_weak();
        move || {
            let a = w.unwrap();
            a.set_theme_mode((a.get_theme_mode() + 1) % 3);
            apply_theme(&a)
        }
    });
    app.on_next_lang({
        let w = app.as_weak();
        move || {
            let g = w.unwrap();
            let t = g.global::<Tr>();
            t.set_lang(1 - t.get_lang());
            refresh()
        }
    });
    // The view that was off has old content: reload it when the mode changes.
    app.on_view_changed({
        let (w, con) = (app.as_weak(), con.clone());
        move || con.reload(&w.unwrap())
    });

    if let Some(path) = arg("--bench") {
        // Row by row through the action list, then 20,000 lines, then 101 \r updates below them.
        let w = app.as_weak();
        let (wa, wb) = (w.clone(), w.clone());
        Timer::single_shot(Duration::from_millis(1500), move || {
            paced(
                300,
                Duration::from_secs(60),
                move |i| wa.unwrap().set_action_row(i as i32),
                move |nav| {
                    wb.unwrap().set_tab(2);
                    let (w1, w2, w3) = (wb.clone(), wb.clone(), wb.clone());
                    paced(
                        LINES / 200,
                        Duration::from_secs(240),
                        move |i| fill(&w1.unwrap(), i),
                        move |filled| {
                            let lines = con.model.row_count().max(con.lines.borrow().len());
                            paced(
                                101,
                                Duration::from_secs(60),
                                move |i| step(&w2.unwrap(), i),
                                move |prog| {
                                    let t = Instant::now();
                                    let _ = w3.unwrap().window().take_snapshot();
                                    let json = format!(
                                        "{{\"lines\":{lines},\"full_repaint_ms\":{:.2},{},{},{}}}",
                                        t.elapsed().as_secs_f64() * 1000.0,
                                        stats("list_nav", nav),
                                        stats("fill", filled),
                                        stats("progress", prog)
                                    );
                                    std::fs::write(path, json).expect("bench file");
                                },
                            );
                        },
                    );
                },
            );
        });
    }
    app.run()?;
    Ok(())
}

#[test]
fn carriage_return_rewrites_the_line() {
    let mut l = Vec::new();
    for c in ["a\r\nb 1 %", "\rb 2 %", "\rb 3 %\n", "č"] {
        feed(&mut l, c)
    }
    assert_eq!(l, ["a", "b 3 %", "č"]);
}

#[test]
fn the_real_catalog_filters() {
    let mut st = State { actions: load_actions(), open: [true; 10], query: String::new(), risk: -1, rows: vec![] };
    let all = st.rebuild(0);
    println!("{} actions", st.actions.len());
    assert!(st.actions.len() >= 300);
    assert_eq!(all.iter().filter(|r| !r.header).count(), st.actions.len());
    st.risk = 2;
    assert!(st.rebuild(0).iter().all(|r| r.header || r.risk == 2));
    st.query = "no such text".into();
    assert!(st.rebuild(1).is_empty());
}

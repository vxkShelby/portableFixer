//! The state-folder search of `portablefix/paths.py`: where settings, logs,
//! reports and backups go when the app's own folder is not writable.
//!
//! The environment is passed in (`&|name| std::env::var_os(name)` in the
//! app), so a test never changes the process's own.

use pfx_core::temp::{resolve, STATE_NAMES};
use std::ffi::OsString;
use std::io;
use std::path::{Component, Path, PathBuf};

pub type Env<'a> = &'a dyn Fn(&str) -> Option<OsString>;

fn env_dir(env: Env, name: &str) -> Option<PathBuf> {
    env(name).filter(|value| !value.is_empty()).map(PathBuf::from)
}

/// `Path.home()`.
fn home_dir(env: Env) -> Option<PathBuf> {
    if !cfg!(windows) {
        return env_dir(env, "HOME");
    }
    env_dir(env, "USERPROFILE")
        .or_else(|| Some(env_dir(env, "HOMEDRIVE").unwrap_or_default().join(env_dir(env, "HOMEPATH")?)))
}

/// Creates, writes and deletes one file in an existing folder.
fn write_probe(dir: &Path) -> io::Result<()> {
    let nanos = std::time::UNIX_EPOCH.elapsed().map_or(0, |t| t.as_nanos());
    let probe = dir.join(format!("pfx-{}-{nanos}.tmp", std::process::id()));
    std::fs::File::create_new(&probe)?;
    let written = std::fs::write(&probe, "x");
    match std::fs::remove_file(&probe) {
        // Already gone (a virus scanner) is as good as deleted.
        Err(e) if e.kind() != io::ErrorKind::NotFound => Err(e),
        _ => written,
    }
}

/// `tempfile.gettempdir()`: the first folder of Python's list that takes a file.
fn temp_dir(env: Env) -> Option<PathBuf> {
    let mut dirs: Vec<PathBuf> = ["TMPDIR", "TEMP", "TMP"].iter().filter_map(|name| env_dir(env, name)).collect();
    if cfg!(windows) {
        dirs.extend(home_dir(env).map(|home| home.join(r"AppData\Local\Temp")));
        dirs.extend(env_dir(env, "SYSTEMROOT").map(|root| root.join("Temp")));
        dirs.extend([r"c:\temp", r"c:\tmp", r"\temp", r"\tmp"].map(PathBuf::from));
    } else {
        dirs.extend(["/tmp", "/var/tmp", "/usr/tmp"].map(PathBuf::from));
    }
    dirs.push(PathBuf::from("."));
    dirs.iter().filter_map(|dir| std::path::absolute(dir).ok()).find(|dir| write_probe(dir).is_ok())
}

/// `_fallback_state_dirs`. %LOCALAPPDATA% first: temp cleanups delete what is
/// in %TEMP%, and this folder holds the undo scripts and backups.
fn fallback_state_dirs(env: Env) -> Vec<PathBuf> {
    [env_dir(env, "LOCALAPPDATA"), temp_dir(env), home_dir(env)]
        .into_iter()
        .flatten()
        // Rebuilt from its parts: one kind of separator, as str(Path(...)).
        .map(|root| root.components().collect::<PathBuf>().join("PortableFix"))
        .collect()
}

/// `_with_old_state`: %TEMP%\PortableFix, where 1.25 and older kept the state,
/// when it has some and `new` has none. shortcut: used in place, only Python
/// moves it (the window does at its next start); move it here once pfx runs without Python.
fn old_state_dir(new: &Path, env: Env) -> Option<PathBuf> {
    let temp = temp_dir(env)?;
    let old = temp.components().collect::<PathBuf>().join("PortableFix");
    let state = |dir: &Path| STATE_NAMES.iter().filter_map(|n| dir.join(n).symlink_metadata().ok()).collect::<Vec<_>>();
    // In a shared temp folder another user could have planted settings and undo scripts.
    let private = resolve(&temp)?.starts_with(resolve(&home_dir(env)?)?);
    let found = state(&old);
    if old == new || !private || !state(new).is_empty() || found.is_empty() {
        return None;
    }
    // Neither a link nor a junction: `is_dir` is false for both.
    let real = old.symlink_metadata().is_ok_and(|m| m.is_dir()) && found.iter().all(|m| m.is_dir());
    (real && write_probe(&old).is_ok()).then_some(old)
}

/// `resolve_writable_base_dir`: `base_dir` itself, or (true) the first
/// writable fallback folder. Err: the text of Python's RuntimeError.
pub fn resolve_writable_base_dir(base_dir: &Path, env: Env) -> Result<(PathBuf, bool), String> {
    if std::fs::create_dir_all(base_dir).and_then(|()| write_probe(base_dir)).is_ok() {
        return Ok((base_dir.to_path_buf(), false));
    }
    let candidates = fallback_state_dirs(env);
    if let Some(dir) = candidates.iter().find(|d| std::fs::create_dir_all(d).and_then(|()| write_probe(d)).is_ok()) {
        return Ok((old_state_dir(dir, env).unwrap_or_else(|| dir.clone()), true));
    }
    let tried = candidates.iter().map(|c| c.display().to_string()).collect::<Vec<_>>().join(", ");
    Err(format!(
        "Neither {} nor any fallback folder ({}) is writable. Check the LOCALAPPDATA and TEMP environment variables.",
        base_dir.display(),
        if tried.is_empty() { "%LOCALAPPDATA%, %TEMP%" } else { &tried }
    ))
}

/// `Path(text)`: one kind of separator, no "." parts.
pub fn python_path(text: &str) -> PathBuf {
    Path::new(text).components().filter(|c| *c != Component::CurDir).collect()
}

/// [`python_path`] of a file to open, where the current folder has a name.
pub fn python_file(text: &str) -> PathBuf {
    let path = python_path(text);
    if path.as_os_str().is_empty() {
        PathBuf::from(".")
    } else {
        path
    }
}

/// `str(OSError)` of Python's `open()`, which reports the C runtime's errors.
pub fn open_error(error: &io::Error, path: &Path) -> String {
    let what = match error.raw_os_error() {
        Some(2 | 3 | 15 | 18 | 53 | 67 | 161 | 206) => "[Errno 2] No such file or directory",
        Some(5 | 16 | 19..=36 | 65 | 108) => "[Errno 13] Permission denied",
        Some(80 | 183) => "[Errno 17] File exists",
        // Python learns of a full disk only when it writes, and names no file then.
        Some(39 | 112) => return "[Errno 28] No space left on device".into(),
        Some(_) if cfg!(windows) => "[Errno 22] Invalid argument",
        _ => return os_error(error, path),
    };
    format!("{what}: {}", pfx_core::pyjson::repr(&pfx_core::value::Value::Str(path.display().to_string())))
}

/// `str(OSError)` of a Win32 call on `path`.
pub fn os_error(error: &io::Error, path: &Path) -> String {
    let text = error.to_string();
    let Some(code) = error.raw_os_error() else { return format!("{} {text}", path.display()) };
    let text = text.strip_suffix(&format!(" (os error {code})")).unwrap_or(&text).trim_end_matches(['.', ' ']);
    let path = pfx_core::temp::strip_verbatim(path.to_owned()).display().to_string();
    format!("[WinError {code}] {text}: {}", pfx_core::pyjson::repr(&pfx_core::value::Value::Str(path)))
}

//! The %TEMP% self-protection of the two temp cleanups
//! (`paths._compute_protected_child`, `compute_temp_protected_child`,
//! `compute_windir_temp_protected_child`, `action_service.temp_protection`).
//!
//! When pfx itself lives under the temp folder a cleanup wipes, the one
//! top-level child holding it is spared (`$__pfTempProtect`); when there is
//! no single safe child - the app folder IS the root, or the root sits
//! behind a junction - the action is refused.
//!
//! Paths are compared like Python's `PureWindowsPath`: case-insensitively
//! (`str.lower()`), after resolving them like `Path.resolve()` ([`resolve`]).

use std::path::{Component, Path, PathBuf};

pub const USER_TEMP_ID: &str = "user_temp";
pub const SYSTEM_TEMP_ID: &str = "system_temp";
/// `paths._STATE_NAMES`: any of these makes a folder one that holds PortableFix's state.
pub const STATE_NAMES: [&str; 4] = ["Data", "Logs", "Reports", "Backups"];

/// `Path.resolve()` (non-strict): links and 8.3 names resolved by the OS,
/// without the `\\?\` prefix Rust's `canonicalize` adds. A path that does
/// not exist: its longest existing ancestor resolved, the rest appended, as
/// `realpath(strict=False)` does - else an 8.3 prefix would not match the
/// resolved temp root and the protection would be skipped.
pub fn resolve(path: &Path) -> Option<PathBuf> {
    let abs = std::path::absolute(path).ok()?;
    let mut rest = Vec::new();
    let mut cur = abs.as_path();
    loop {
        if let Ok(p) = std::fs::canonicalize(cur) {
            return Some(rest.iter().rev().fold(strip_verbatim(p), |acc, c| acc.join(c)));
        }
        rest.push(cur.file_name()?.to_owned());
        cur = cur.parent()?;
    }
}

/// `\\?\C:\x` -> `C:\x`, `\\?\UNC\srv\share` -> `\\srv\share` (what Python's
/// `realpath` returns when the long form is not needed).
pub fn strip_verbatim(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy();
    if let Some(rest) = s.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{rest}"));
    }
    match s.strip_prefix(r"\\?\") {
        Some(rest) => PathBuf::from(rest),
        None => p,
    }
}

fn key(c: &Component) -> String {
    c.as_os_str().to_string_lossy().to_lowercase()
}

/// `_compute_protected_child`: None = nothing to protect; `resolved_root`
/// itself = refuse (no single safe child); else the child to spare.
pub fn compute_protected_child(app_dir: &Path, raw_root: &Path, resolved_root: Option<&Path>) -> Option<PathBuf> {
    let resolved_root = resolved_root?;
    let app = resolve(app_dir)?;
    let (app_parts, root_parts): (Vec<_>, Vec<_>) = (app.components().collect(), resolved_root.components().collect());
    let under = app_parts.len() >= root_parts.len() && app_parts.iter().zip(&root_parts).all(|(a, r)| key(a) == key(r));
    if !under {
        return None;
    }
    if app_parts.len() == root_parts.len() {
        return Some(resolved_root.to_path_buf());
    }
    // str(Path(raw)): separators and "." collapsed, no trailing separator.
    let raw: PathBuf = raw_root.components().collect();
    if raw.to_string_lossy().to_lowercase() != resolved_root.to_string_lossy().to_lowercase() {
        return Some(resolved_root.to_path_buf());
    }
    Some(resolved_root.join(app_parts[root_parts.len()].as_os_str()))
}

/// `paths._raw_temp_dir`: %TEMP%, else the system's temp folder.
pub fn raw_temp_dir() -> PathBuf {
    std::env::var_os("TEMP").filter(|t| !t.is_empty()).map_or_else(std::env::temp_dir, PathBuf::from)
}

/// `paths._windows_dir`: GetSystemWindowsDirectoryW, never %WINDIR% first (S6 G5).
fn windows_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    if let Some(dir) = crate::win::windows_directory() {
        return Some(PathBuf::from(dir));
    }
    std::env::var_os("WINDIR").or_else(|| std::env::var_os("SystemRoot")).filter(|w| !w.is_empty()).map(PathBuf::from)
}

/// `paths.resolve_windir_temp_root`: the resolved Windows Temp folder.
pub fn windows_temp_root() -> Option<PathBuf> {
    resolve(&windows_dir()?.join("Temp"))
}

/// `action_service.temp_protection`: Ok(the %TEMP% child the action must
/// spare, if any), or Err(why it must not run at all).
pub fn temp_protection(action_id: &str, app_dir: &Path) -> Result<Option<PathBuf>, String> {
    let raw = raw_temp_dir();
    let temp_root = resolve(&raw);
    let old_state = raw.join("PortableFix");
    let app_protect = compute_protected_child(app_dir, &raw, temp_root.as_deref());
    let app_in_temp = app_protect.is_some();
    let temp_protect = app_protect.or_else(|| {
        // Reports, backups and undo.ps1 of 1.25 and older (paths._with_old_state).
        let has_state = STATE_NAMES.iter().any(|name| old_state.join(name).symlink_metadata().is_ok());
        has_state.then(|| compute_protected_child(&old_state, &raw, temp_root.as_deref()))?
    });
    let windir_raw = windows_dir().map(|w| w.join("Temp"));
    let windir_root = windir_raw.as_deref().and_then(resolve);
    let windir_protect =
        windir_raw.as_deref().and_then(|raw| compute_protected_child(app_dir, raw, windir_root.as_deref()));
    if action_id == USER_TEMP_ID && temp_protect.is_some() && temp_protect == temp_root {
        if !app_in_temp {
            return Err(
                r"%TEMP%\PortableFix holds PortableFix data, and the temp folder is redirected through a junction"
                    .into(),
            );
        }
        return Err("the app's own folder is the temp folder (or it is redirected through a junction)".into());
    }
    if action_id == SYSTEM_TEMP_ID && windir_protect.is_some() && windir_protect == windir_root {
        return Err("the app's own folder is the Windows temp folder (or it is redirected through a junction)".into());
    }
    Ok(if action_id == SYSTEM_TEMP_ID { windir_protect } else { temp_protect })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_path_keeps_its_resolved_existing_prefix() {
        let tmp = std::env::temp_dir();
        let got = resolve(&tmp.join("pfx-no-such-dir").join("x")).unwrap();
        assert_eq!(got, resolve(&tmp).unwrap().join("pfx-no-such-dir").join("x"));
    }

    #[test]
    fn the_child_holding_the_app_is_protected() {
        let root = std::env::temp_dir().join(format!("pfx-temp-test-{}", std::process::id()));
        let app = root.join("Stick").join("PortableFix");
        std::fs::create_dir_all(&app).unwrap();
        let resolved = resolve(&root).unwrap();
        assert_eq!(compute_protected_child(&app, &resolved, Some(&resolved)), Some(resolved.join("Stick")));
        assert_eq!(compute_protected_child(&root, &resolved, Some(&resolved)), Some(resolved.clone()));
        assert_eq!(compute_protected_child(&app, Path::new("/elsewhere"), Some(&resolved)), Some(resolved.clone()));
        assert_eq!(compute_protected_child(&std::env::current_dir().unwrap(), &resolved, Some(&resolved)), None);
        assert_eq!(compute_protected_child(&app, &resolved, None), None);
        std::fs::remove_dir_all(&root).unwrap();
    }
}

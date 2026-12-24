//! `portablefix/install_registry.py`: Apps & Features shows the version the
//! installer wrote, so after an in-app update the entry of this install gets
//! the new one. A portable copy has no entry and is never touched; a refused
//! write (HKLM without administrator rights) is ignored.

use pfx_core::win::{registry_text, set_registry_text, Hive};
use std::path::{Component, Path};

/// The installer's AppId (installer/PortableFix.iss) + Inno Setup's "_is1".
pub const UNINSTALL_KEY: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{B4E6C6A0-3F5D-4B7C-9E1A-2C8D6F0A1B3E}_is1";

/// InstallLocation and DisplayVersion of an entry; None = not text.
pub type Entry = (Option<String>, Option<String>);

/// `os.path.normcase(os.path.normpath(path))`, in parts.
fn normal_parts(path: &Path) -> Vec<String> {
    let mut parts = Vec::new();
    for part in path.components() {
        match (part, parts.last()) {
            (Component::CurDir, _) | (Component::ParentDir, Some(Component::RootDir)) => {}
            (Component::ParentDir, Some(Component::Normal(_))) => {
                parts.pop();
            }
            _ => parts.push(part),
        }
    }
    parts.iter().map(|p| p.as_os_str().to_string_lossy().replace('/', r"\").to_lowercase()).collect()
}

/// `sync_display_version`: sets DisplayVersion to `version` on every
/// uninstall entry whose InstallLocation is `install_dir`; how many changed.
pub fn sync_display_version(install_dir: &Path, version: &str, target_sid: Option<&str>) -> usize {
    sync_with(
        install_dir,
        version,
        target_sid,
        |hive, key| Some((registry_text(hive, key, "InstallLocation")?, registry_text(hive, key, "DisplayVersion")?)),
        |hive, key| set_registry_text(hive, key, "DisplayVersion", version),
    )
}

/// [`sync_display_version`] on any registry: `read` gives None for a missing
/// entry, `write` false when it was refused.
pub fn sync_with(
    install_dir: &Path,
    version: &str,
    target_sid: Option<&str>,
    read: impl Fn(Hive, &str) -> Option<Entry>,
    mut write: impl FnMut(Hive, &str) -> bool,
) -> usize {
    let mut locations =
        vec![(Hive::CurrentUser, UNINSTALL_KEY.to_owned()), (Hive::LocalMachine, UNINSTALL_KEY.to_owned())];
    // The client's hive when elevated with another account.
    if let Some(sid) = target_sid.filter(|sid| !sid.is_empty()) {
        locations.push((Hive::Users, format!(r"{sid}\{UNINSTALL_KEY}")));
    }
    let mut changed = 0;
    for (hive, key) in locations {
        let Some((Some(location), current)) = read(hive, &key) else { continue };
        let ours = !location.is_empty() && normal_parts(Path::new(&location)) == normal_parts(install_dir);
        if ours && current.as_deref() != Some(version) && write(hive, &key) {
            changed += 1;
        }
    }
    changed
}

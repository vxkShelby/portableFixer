//! `portablefix/retention.py`: what the stick keeps about client PCs, listed
//! and - only when asked - deleted. The same entries as Python, except what
//! only the window needs (its own run and its open crash log are never
//! offered): that comes with the window.
//!
//! Only direct children of the data folders are deleted, and nothing is
//! followed through a junction or symlink: the link itself goes, never what it
//! points to. While a folder is emptied it is held open without delete
//! sharing ([`hold_folder`]), so neither it nor a folder above it can be
//! swapped; each entry is deleted through a handle whose real path was checked
//! ([`open_inside`]), so a folder turned into a junction leads nowhere.

use crate::json;
use crate::report::data::{seconds_of, split_name, CLIENT_SUFFIX};
use crate::state::os_error;
use crate::visits::{local_iso, local_to_unix, minute_text, read_visit};
use pfx_core::casefold::casefold;
use pfx_core::exec::{run_bounded, CancelHandle};
use pfx_core::pystr;
use pfx_core::value::Value;
use pfx_core::win::{delete_open, file_id, final_path, system_directory};
use std::collections::{BTreeSet, HashMap};
use std::fs::{File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, UNIX_EPOCH};

const STATE_FOLDERS: [&str; 3] = ["Reports", "Logs", "Backups"];
const STICK_BACKUPS: &str = "PortableFix_Backups";
const STICK_REINSTALL_PREP: &str = "PortableFix_ReinstallPrep";
/// Not per run, dated by their mtime.
const UNDATED_LOGS: [&str; 4] = ["crash.log", "native_crash.log", "native_crash.prev.log", "qt.log"];
/// They hold every client, so they go with any purge.
const VISITS: [&str; 2] = ["visits.csv", "visits.html"];

// Windows' constants (winnt.h, winbase.h).
const ATTRIBUTE_READONLY: u32 = 0x1;
const ATTRIBUTE_DIRECTORY: u32 = 0x10;
const ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
const FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000; // needed to open a folder
const FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000; // the link itself, not its target
const SHARE_READ_WRITE: u32 = 0x3;
const SHARE_ALL: u32 = 0x7; // as DeleteFileW
const GENERIC_READ: u32 = 0x8000_0000;
const DELETE: u32 = 0x1_0000;
const FILE_READ_ATTRIBUTES: u32 = 0x80;
const FILE_WRITE_ATTRIBUTES: u32 = 0x100;

/// What the listing saw: the data folder and the entry (volume, file index),
/// and the folder's real path.
#[derive(Debug, Clone, PartialEq)]
struct Identity {
    root: (u32, u64),
    entry: (u32, u64),
    real_root: PathBuf,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Artefact {
    pub path: PathBuf,
    /// The data folder it is a direct child of.
    pub root: PathBuf,
    /// Unix time in microseconds.
    pub when: i64,
    /// "" when no report names the PC.
    pub hostname: String,
    pub size: u64,
    /// None: it was gone before the listing ended.
    identity: Option<Identity>,
}

fn is_link(meta: &Metadata) -> bool {
    meta.file_attributes() & ATTRIBUTE_REPARSE_POINT != 0
}

/// Also true for a junction.
fn is_folder(meta: &Metadata) -> bool {
    meta.file_attributes() & ATTRIBUTE_DIRECTORY != 0
}

/// A file or folder itself, never what a link points to.
fn open_itself(path: &Path, access: u32) -> io::Result<File> {
    OpenOptions::new().access_mode(access).custom_flags(FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT).open(path)
}

fn id_of(path: &Path) -> io::Result<(u32, u64)> {
    file_id(&open_itself(path, FILE_READ_ATTRIBUTES)?)
}

/// Opens the entry at `path`, a real path in a held folder, and checks where
/// the handle really is. The share mode of a held folder keeps it from being
/// renamed or deleted, but an empty one can still be turned into a junction in
/// place, and `path` would then lead outside.
fn open_inside(path: &Path, access: u32, share: u32) -> io::Result<File> {
    let file = OpenOptions::new()
        .access_mode(access)
        .share_mode(share)
        .custom_flags(FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    let real = final_path(&file)?;
    // "crash.log" may be stored as "Crash.log".
    let same_name = real.file_name().zip(path.file_name()).is_some_and(|(a, b)| a.eq_ignore_ascii_case(b));
    if real == path || (same_name && real.parent() == path.parent()) {
        Ok(file)
    } else {
        Err(io::Error::other("changed while being deleted"))
    }
}

/// Opens a real folder so that nobody can rename or delete it, or a folder
/// above it, until the handle is closed; refuses a link.
fn hold_folder(path: &Path) -> io::Result<File> {
    let folder = open_inside(path, GENERIC_READ, SHARE_READ_WRITE)?;
    let meta = folder.metadata()?;
    if is_folder(&meta) && !is_link(&meta) {
        Ok(folder)
    } else {
        Err(io::Error::other("changed while being deleted"))
    }
}

/// `_plain_file`.
fn plain_file(path: &Path) -> Option<Metadata> {
    std::fs::symlink_metadata(path).ok().filter(|meta| !is_folder(meta) && !is_link(meta))
}

/// `_children`: nothing for a missing folder or a link to one.
fn children(folder: &Path) -> Vec<PathBuf> {
    let real = std::fs::symlink_metadata(folder).is_ok_and(|meta| is_folder(&meta) && !is_link(&meta));
    let entries = real.then(|| std::fs::read_dir(folder).ok()).flatten();
    entries.into_iter().flatten().flatten().map(|entry| entry.path()).collect()
}

/// `_size`: a link counts as nothing and is never entered.
fn size(path: &Path) -> u64 {
    match std::fs::symlink_metadata(path) {
        Ok(meta) if is_link(&meta) => 0,
        Ok(meta) if is_folder(&meta) => children(path).iter().map(|child| size(child)).sum(),
        Ok(meta) => meta.len(),
        Err(_) => 0,
    }
}

fn name_of(path: &Path) -> String {
    path.file_name().unwrap_or_default().to_string_lossy().into_owned()
}

/// The wall-clock seconds of `20260924?100000`, `?` being `separator`; None
/// when `text` has another shape or is no date.
fn stamp(text: &str, separator: u8) -> Option<i64> {
    let bytes = text.as_bytes();
    let shaped = bytes.len() == 15
        && bytes.iter().enumerate().all(|(i, b)| if i == 8 { *b == separator } else { b.is_ascii_digit() });
    let field = |range: std::ops::Range<usize>| text[range].parse().ok();
    shaped.then(|| {
        seconds_of([field(0..4)?, field(4..6)?, field(6..8)?, field(9..11)?, field(11..13)?, field(13..15)?])
    })?
}

/// The first `20260924T100000-1a2b3c4d` in a name. shortcut: ASCII digits
/// only (Python takes any script's; the app writes no others), and a name
/// with an impossible date is left out where Python stops with an error.
fn run_id(name: &str) -> Option<&str> {
    let at = |start: usize| {
        let id = name.get(start..start + 24)?;
        let shaped = id.bytes().enumerate().all(|(i, b)| match i {
            8 => b == b'T',
            15 => b == b'-',
            0..15 => b.is_ascii_digit(),
            _ => matches!(b, b'0'..=b'9' | b'a'..=b'f'),
        });
        shaped.then_some(id)
    };
    (0..name.len()).find_map(at)
}

/// `_run_hosts`: run id -> computer name.
fn run_hosts(state_dir: &Path) -> HashMap<String, String> {
    let mut hosts = HashMap::new();
    for path in children(&state_dir.join("Reports")) {
        let name = name_of(&path);
        let (stem, suffix) = split_name(&name);
        let Some(id) = run_id(&name).filter(|_| suffix == ".json" && !stem.ends_with(CLIENT_SUFFIX)) else { continue };
        let visit = plain_file(&path).and_then(|_| read_visit(&path)).map(|v| v.hostname);
        let before_id = || stem.strip_suffix(id).and_then(|s| s.strip_suffix('_')).unwrap_or(stem).to_owned();
        let host = visit.filter(|host| !host.is_empty()).unwrap_or_else(before_id);
        if !host.is_empty() && host != stem {
            hosts.insert(id.to_owned(), host);
        }
    }
    // A run without a report: every audit line carries the host name.
    for path in children(&state_dir.join("Logs")) {
        let name = name_of(&path);
        let (stem, suffix) = split_name(&name);
        if suffix == ".jsonl" && run_id(stem) == Some(stem) && !hosts.contains_key(stem) && plain_file(&path).is_some()
        {
            if let Some(host) = first_line_host(&path).filter(|host| !host.is_empty()) {
                hosts.insert(stem.to_owned(), host);
            }
        }
    }
    hosts
}

/// Python reads the log in blocks of 8 KiB, and a byte that is not UTF-8 in a
/// block it read hides the name, also behind the first line. The same here,
/// so that both delete the same with `--pc`.
fn first_line_host(log: &Path) -> Option<String> {
    let mut file = File::open(log).ok()?;
    let mut bytes = Vec::new();
    // Bounded: a log without a line break would be read whole.
    while !bytes.contains(&b'\n') && bytes.len() < 4 * 65_536 {
        if file.by_ref().take(8192).read_to_end(&mut bytes).ok()? == 0 {
            break;
        }
    }
    let text = match std::str::from_utf8(&bytes) {
        Ok(text) => text,
        // A character cut in two by the end of the block.
        Err(e) if e.error_len().is_none() => std::str::from_utf8(&bytes[..e.valid_up_to()]).ok()?,
        Err(_) => return None,
    };
    let line: String = text.split('\n').next()?.chars().take(65_536).collect();
    json::loads(&line).ok()?.get("hostname").and_then(Value::as_str).map(str::to_owned)
}

/// `_mtime_artefacts`: those that exist and hold something.
fn by_mtime<'a>(root: &'a Path, names: &'a [&str]) -> impl Iterator<Item = Artefact> + 'a {
    names.iter().filter_map(|name| {
        let path = root.join(name);
        let meta = plain_file(&path).filter(|meta| meta.len() > 0)?;
        let since_1970 = meta.modified().ok()?.duration_since(UNIX_EPOCH).unwrap_or_default();
        Some(artefact(path, root, since_1970.as_micros() as i64, String::new()))
    })
}

fn artefact(path: PathBuf, root: &Path, when: i64, hostname: String) -> Artefact {
    Artefact { path, root: root.to_owned(), when, hostname, size: 0, identity: None }
}

/// `find_artefacts`: oldest first. `stick_root`: the root of the drive the
/// app runs from; `now`: Unix time in microseconds.
pub fn find_artefacts(
    state_dir: &Path,
    stick_root: Option<&Path>,
    older_than_days: Option<i64>,
    pc: Option<&str>,
    now: i64,
) -> Vec<Artefact> {
    const SECOND: i64 = 1_000_000;
    let mut found = Vec::new();
    let hosts = run_hosts(state_dir);
    for folder in STATE_FOLDERS {
        let root = state_dir.join(folder);
        for path in children(&root) {
            let name = name_of(&path);
            let Some(id) = run_id(&name) else { continue };
            let Some(when) = stamp(&id[..15], b'T') else { continue };
            found.push(artefact(path, &root, when * SECOND, hosts.get(id).cloned().unwrap_or_default()));
        }
    }
    found.extend(by_mtime(&state_dir.join("Logs"), &UNDATED_LOGS));
    // Written by PowerShell in local time.
    let local = |text: Option<&str>| local_to_unix(stamp(text?, b'_')?).map(|when| when * SECOND);
    if let Some(stick_root) = stick_root {
        let root = stick_root.join(STICK_BACKUPS);
        for path in children(&root) {
            let name = name_of(&path);
            let split = name.len().saturating_sub(15);
            let Some(when) = local(name.get(split..)) else { continue };
            if let Some(host) = name[..split].strip_suffix('_').filter(|host| !host.is_empty()) {
                found.push(artefact(path, &root, when, host.to_owned()));
            }
        }
        for root in children(&stick_root.join(STICK_REINSTALL_PREP)) {
            for path in children(&root) {
                let name = name_of(&path);
                let Some(when) = local(name.get(..15).filter(|_| name[15..].starts_with('_'))) else { continue };
                found.push(artefact(path, &root, when, name_of(&root)));
            }
        }
    }
    if let Some(days) = older_than_days {
        let cutoff = now.saturating_sub(days.saturating_mul(86_400 * SECOND));
        found.retain(|a| a.when < cutoff);
    }
    if let Some(pc) = pc.filter(|pc| !pc.is_empty()) {
        let pc = casefold(pystr::strip(pc));
        found.retain(|a| casefold(&a.hostname) == pc);
    }
    if !found.is_empty() {
        found.extend(by_mtime(&state_dir.join("Reports"), &VISITS));
    }
    for a in &mut found {
        a.size = size(&a.path);
        a.identity = identity(a).ok();
    }
    found.sort_by_cached_key(|a| (a.when, a.path.to_string_lossy().into_owned()));
    found
}

fn identity(a: &Artefact) -> io::Result<Identity> {
    Ok(Identity { root: id_of(&a.root)?, entry: id_of(&a.path)?, real_root: std::fs::canonicalize(&a.root)? })
}

/// `_remove`: deletes `path`, a real path in a held folder, never through a link.
fn remove(path: &Path) -> Result<(), String> {
    let failed = |e: io::Error| os_error(&e, path);
    let meta = std::fs::symlink_metadata(path).map_err(failed)?;
    if is_folder(&meta) && !is_link(&meta) {
        let _held = hold_folder(path).map_err(failed)?;
        // Only names: each entry is checked again when it is opened.
        let entries: Vec<_> = std::fs::read_dir(path).and_then(Iterator::collect).map_err(failed)?;
        for entry in entries {
            remove(&entry.path())?;
        }
    }
    // Checked and deleted through one handle.
    let delete = || {
        let itself = open_inside(path, DELETE | FILE_READ_ATTRIBUTES, SHARE_ALL)?;
        delete_open(&itself).or_else(|error| {
            // Read-only: copied from a client PC, or a Windows known folder.
            let meta = itself.metadata()?;
            if error.kind() != io::ErrorKind::PermissionDenied || meta.file_attributes() & ATTRIBUTE_READONLY == 0 {
                return Err(error);
            }
            let mut permissions = meta.permissions();
            #[allow(clippy::permissions_set_readonly_false)] // about Unix; this module is Windows only
            permissions.set_readonly(false);
            open_inside(path, FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES, SHARE_ALL)?.set_permissions(permissions)?;
            delete_open(&itself)
        })
    };
    delete().map_err(failed)
}

/// `purge`: deletes what [`find_artefacts`] listed; the deleted paths, and
/// the others with the reason.
pub fn purge(artefacts: &[Artefact]) -> (Vec<PathBuf>, Vec<(PathBuf, String)>) {
    let (mut deleted, mut failed) = (Vec::new(), Vec::new());
    for a in artefacts {
        let inside = a.path.parent() == Some(a.root.as_path());
        // The real folder is held first, then compared: what was checked is
        // what is deleted from, whatever happens to a junction above it.
        let same = |seen: &Identity, held: &File| {
            file_id(held).is_ok_and(|id| id == seen.root) && identity(a).is_ok_and(|now| now == *seen)
        };
        let checked = a.identity.as_ref().filter(|_| inside).and_then(|seen| {
            let held = hold_folder(&seen.real_root).ok()?;
            same(seen, &held).then_some((seen, held))
        });
        let result = match (&checked, a.path.file_name()) {
            (Some((seen, _held)), Some(name)) => remove(&seen.real_root.join(name)),
            _ => Err("not inside a PortableFix data folder, or changed since it was listed".into()),
        };
        match result {
            Ok(()) => {
                deleted.push(a.path.clone());
                let name = name_of(&a.path);
                if name_of(&a.root) == "Backups" && run_id(&name) == Some(name.as_str()) {
                    pfx_core::undo::forget_sha256(&name);
                }
            }
            Err(why) => failed.push((a.path.clone(), why)),
        }
    }
    let prep = |root: &&PathBuf| root.parent().is_some_and(|p| name_of(p) == STICK_REINSTALL_PREP);
    for root in artefacts.iter().map(|a| &a.root).filter(prep).collect::<BTreeSet<_>>() {
        // The <PC> folder, once empty: its name is client data too.
        let _ = std::fs::remove_dir(root);
    }
    (deleted, failed)
}

pub fn format_size(size: u64) -> String {
    let mut amount = size as f64;
    if size < 1024 {
        return format!("{size} B");
    }
    for unit in ["KB", "MB"] {
        amount /= 1024.0;
        if amount < 1024.0 {
            return format!("{amount:.1} {unit}");
        }
    }
    format!("{:.1} GB", amount / 1024.0)
}

/// One line of the listing.
pub fn describe(a: &Artefact) -> String {
    let when = local_iso(a.when.div_euclid(1_000_000)).as_deref().map_or_else(|| "?".into(), minute_text);
    let host = if a.hostname.is_empty() { "?" } else { &a.hostname };
    format!("{when}  {:>9}  {host}  {}", format_size(a.size), a.path.display())
}

/// `bitlocker_unprotected`: None when it cannot be told. manage-bde answers
/// in the exit code (0 protected, 1 not), its text is never read.
pub fn bitlocker_unprotected(path: &Path) -> Option<bool> {
    let text = path.to_str()?;
    let drive = text.get(..2).filter(|d| d.ends_with(':') && d.as_bytes()[0].is_ascii_alphabetic())?;
    let tool = format!(r"{}\manage-bde.exe", system_directory()?);
    let argv = [&tool, "-status", drive, "-ProtectionAsErrorLevel"].map(str::to_owned);
    match run_bounded(&argv, Duration::from_secs(15), &CancelHandle::default()).ok()?.exit_code {
        0 => Some(false),
        1 => Some(true),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_held_folder_and_those_above_it_cannot_be_renamed() {
        let top = std::env::temp_dir().join(format!("pfx-held-{}", std::process::id()));
        let folder = top.join("Logs");
        std::fs::create_dir_all(&folder).unwrap();
        let folder = folder.canonicalize().unwrap();
        let held = hold_folder(&folder).unwrap();
        assert!(std::fs::rename(&folder, top.join("swapped")).is_err());
        assert!(std::fs::rename(&top, top.with_extension("swapped")).is_err());
        assert!(std::fs::remove_dir(&folder).is_err());
        std::fs::write(folder.join("x"), "x").unwrap();
        std::fs::remove_file(folder.join("x")).unwrap();
        drop(held);
        std::fs::remove_dir_all(&top).unwrap();
    }

    /// What a purge meets when the folder it is emptying became a link after
    /// its entries were read: their paths now name files somewhere else.
    #[test]
    fn nothing_is_deleted_through_a_folder_that_became_a_link() {
        let top = std::env::temp_dir().join(format!("pfx-link-{}", std::process::id()));
        std::fs::create_dir_all(top.join("outside").join("sub")).unwrap();
        let top = top.canonicalize().unwrap();
        let (outside, link) = (top.join("outside"), top.join("link"));
        std::fs::write(outside.join("precious.txt"), "x").unwrap();
        std::fs::write(outside.join("sub").join("precious.txt"), "x").unwrap();
        if let Err(e) = std::os::windows::fs::symlink_dir(&outside, &link) {
            // Needs administrator rights, which the CI runner has.
            assert!(std::env::var_os("PFX_REQUIRE_ORACLE").is_none(), "{e}");
        } else {
            for name in ["precious.txt", "sub"] {
                assert!(link.join(name).exists());
                assert!(remove(&link.join(name)).unwrap_err().contains("changed while being deleted"), "{name}");
            }
            assert!(hold_folder(&link).is_err());
            remove(&link).unwrap();
        }
        assert!(outside.join("precious.txt").exists() && outside.join("sub").join("precious.txt").exists());
        assert!(!link.exists());
        remove(&outside).unwrap();
        std::fs::remove_dir(&top).unwrap();
    }

    #[test]
    fn only_run_names_are_runs() {
        assert_eq!(run_id("PC_20260924T100000-1a2b3c4d_client.html"), Some("20260924T100000-1a2b3c4d"));
        for name in ["", "20260924T100000-1A2B3C4D", "ž20260924T10000-1a2b3c4d", "žžžžžžžžžžžž"] {
            assert_eq!(run_id(name), None, "{name}");
        }
    }

    #[test]
    fn sizes_are_shown_like_python() {
        let shown = [0, 1023, 1024, 1024 * 1024, 5 << 30].map(format_size);
        assert_eq!(shown, ["0 B", "1023 B", "1.0 KB", "1.0 MB", "5.0 GB"]);
    }
}

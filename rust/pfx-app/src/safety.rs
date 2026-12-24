//! The two safety nets before a batch: `restore_point.py` (a system restore
//! point) and `hive_backup.py` (`reg save` of the machine hives before a
//! DESTRUCTIVE batch; never restored automatically, undo.ps1 only names it).
//!
//! This module decides what to run and what the result means. The caller
//! passes `run`, which starts the process: both commands need administrator
//! rights, and `pfx_core::exec` refuses to run elevated until P1.3.

use crate::json;
use pfx_core::audit::iso_utc;
use pfx_core::exec::powershell_executable;
use pfx_core::ops::ps_str;
use pfx_core::plan::{win_join, POWERSHELL_FLAGS};
use pfx_core::pyjson::repr;
use pfx_core::pystr::{splitlines, strip};
use pfx_core::value::Value;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// How a process ended. stdout and stderr are separate: stderr is the reason
/// shown to the technician.
#[derive(Debug, Clone, Default)]
pub struct Finished {
    pub exit_code: i64,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
    /// The technician cancelled (the process may still have ended by itself).
    pub cancelled: bool,
}

#[derive(Debug, Clone)]
pub enum RunError {
    /// The time was over and the whole process tree was ended.
    TimedOut,
    NotStarted(String),
}

pub type RunResult = Result<Finished, RunError>;

// --- restore point ---

/// A checkpoint still stuck after two minutes is a wedged VSS or System
/// Protection switched off, not a slow disk.
pub const RESTORE_POINT_TIMEOUT: Duration = Duration::from_secs(120);
/// Prefix of the one stdout line that carries the created point as JSON.
const RESULT_MARKER: &str = "PORTABLEFIX_RESTORE_POINT=";

const COMMAND_START: &str = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; \
    $key = 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\SystemRestore'; \
    $name = 'SystemRestorePointCreationFrequency'; \
    $desc = ";
/// Lifts Windows' 24-hour limit for this one call (without it a second point
/// is skipped with only a warning), then looks up the point just made. Why
/// each part is there: `restore_point.build_restore_point_command`.
const COMMAND_END: &str = "; \
    $old = (Get-ItemProperty -Path $key -Name $name -ErrorAction SilentlyContinue).$name; \
    Enable-ComputerRestore -Drive \"$env:SystemDrive\\\" -ErrorAction SilentlyContinue; \
    try { \
    New-ItemProperty -Path $key -Name $name -PropertyType DWord -Value 0 -Force -ErrorAction SilentlyContinue | Out-Null; \
    Checkpoint-Computer -Description $desc -RestorePointType MODIFY_SETTINGS \
    -ErrorAction Stop -WarningAction Stop \
    } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 } \
    finally { \
    if ($null -eq $old) { Remove-ItemProperty -Path $key -Name $name -ErrorAction SilentlyContinue } \
    else { Set-ItemProperty -Path $key -Name $name -Value $old -ErrorAction SilentlyContinue } \
    }; \
    try { \
    $rp = Get-ComputerRestorePoint -ErrorAction SilentlyContinue | Where-Object { $_.Description -eq $desc } \
    | Sort-Object SequenceNumber | Select-Object -Last 1; \
    if ($null -ne $rp -and $null -ne $rp.SequenceNumber) { \
    Write-Output ('PORTABLEFIX_RESTORE_POINT=' + \
    (@{ sequence = [long]$rp.SequenceNumber; created = [string]$rp.CreationTime; \
    description = [string]$rp.Description } | ConvertTo-Json -Compress)) \
    } \
    } catch { }";

/// `build_restore_point_command`.
pub fn restore_point_command(description: &str) -> String {
    [COMMAND_START, &ps_str(description), COMMAND_END].concat()
}

/// The point Windows made, as rstrui and Get-ComputerRestorePoint show it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RestorePoint {
    pub sequence_number: i64,
    pub creation_time: String,
    pub description: String,
}

/// `parse_restore_point_output`. None = the number is not known, never a
/// failed restore point.
pub fn parse_restore_point_output(stdout: &str) -> Option<RestorePoint> {
    let line = splitlines(stdout).into_iter().find_map(|line| strip(line).strip_prefix(RESULT_MARKER))?;
    let data = json::loads(line).ok()?;
    let Some(Value::Int(sequence)) = data.get("sequence") else { return None };
    // `str(data.get(key) or "")`.
    let text = |key| match data.get(key).filter(|value| value.is_truthy()) {
        Some(Value::Str(text)) => text.clone(),
        Some(other) => repr(other),
        None => String::new(),
    };
    Some(RestorePoint {
        // The command writes a [long]; anything longer is not its output.
        sequence_number: i64::try_from(*sequence).ok()?,
        creation_time: text("created"),
        description: text("description"),
    })
}

/// `RestorePointResult`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RestorePointResult {
    pub success: bool,
    /// Why it failed; empty on success.
    pub detail: String,
    pub cancelled: bool,
    pub point: Option<RestorePoint>,
}

/// The 24-hour limit in the registry: its type and bytes, None = not set.
pub type Throttle = Option<(u32, Vec<u8>)>;

/// `create_restore_point`. `run` starts the command without a window and, on
/// a timeout or a cancel, ends its whole process tree.
#[cfg(windows)]
pub fn create_restore_point(
    description: &str,
    run: impl FnOnce(&[String], Duration) -> RunResult,
) -> RestorePointResult {
    use pfx_core::win::{registry_raw, set_registry_raw, Hive};
    // pfx is a 64-bit program: the same view of HKLM as 64-bit PowerShell.
    const SUBKEY: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore";
    const VALUE: &str = "SystemRestorePointCreationFrequency";
    create_restore_point_with(
        description,
        run,
        || registry_raw(Hive::LocalMachine, SUBKEY, VALUE),
        |value| {
            let value = value.as_ref().map(|(kind, data)| (*kind, data.as_slice()));
            // Best effort: a refused write must not fail the batch.
            set_registry_raw(Hive::LocalMachine, SUBKEY, VALUE, value);
        },
    )
}

/// [`create_restore_point`] on any registry: `read` gives None when the limit
/// cannot be read, and then it is never written.
pub fn create_restore_point_with(
    description: &str,
    run: impl FnOnce(&[String], Duration) -> RunResult,
    read: impl Fn() -> Option<Throttle>,
    write: impl FnOnce(&Throttle),
) -> RestorePointResult {
    let failed = |detail: String| RestorePointResult { detail, ..Default::default() };
    let Some(powershell) = powershell_executable() else {
        return failed("PowerShell was not found on this system.".into());
    };
    let mut argv = vec![powershell];
    argv.extend(POWERSHELL_FLAGS.map(String::from));
    argv.extend(["-Command".to_owned(), restore_point_command(description)]);

    let before = read();
    let ended = run(&argv, RESTORE_POINT_TIMEOUT);
    // A killed PowerShell never reaches its `finally`, which would leave the
    // client's PC without the 24-hour limit: put the value back here.
    if let Some(before) = before {
        if read().as_ref() != Some(&before) {
            write(&before);
        }
    }
    match ended {
        Ok(end) if end.exit_code == 0 => RestorePointResult {
            success: true,
            point: parse_restore_point_output(&String::from_utf8_lossy(&end.stdout)),
            ..Default::default()
        },
        // Windows may still finish a snapshot its service already started.
        Ok(end) if end.cancelled => {
            RestorePointResult { cancelled: true, ..failed("Cancelled by the technician.".into()) }
        }
        Ok(end) => failed(strip(&String::from_utf8_lossy(&end.stderr)).to_owned()),
        Err(RunError::TimedOut) => {
            failed(format!("Checkpoint-Computer timed out after {}s.", RESTORE_POINT_TIMEOUT.as_secs()))
        }
        Err(RunError::NotStarted(why)) => failed(why),
    }
}

// --- registry backup ---

/// What decides whether Windows boots and what is installed. NTUSER.DAT is
/// locked by the user's session and no DESTRUCTIVE system action breaks it.
pub const HIVES: [&str; 2] = ["SOFTWARE", "SYSTEM"];
/// Per hive: reg.exe never waits for input, so this only ends a hung call.
pub const HIVE_SAVE_TIMEOUT: Duration = Duration::from_secs(300);

fn system32() -> String {
    #[cfg(windows)]
    if let Some(found) = pfx_core::win::system_directory() {
        return found;
    }
    r"C:\Windows\System32".into()
}

fn hive_file(dest_dir: &Path, hive: &str) -> PathBuf {
    dest_dir.join(format!("{hive}.hiv"))
}

/// `backup_dir`: a new folder per backup, so a second batch in the same
/// session never overwrites the older copy.
pub fn backup_dir(base_dir: &Path, run_id: &str, now: SystemTime) -> PathBuf {
    let secs = now.duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    // 2026-09-24T10:00:00 -> 20260924-100000
    let stamp = iso_utc(secs as i64, 0)[..19].replace(['-', ':'], "").replace('T', "-");
    let folder = base_dir.join("Backups").join(run_id);
    let mut candidate = folder.join(format!("hives-{stamp}"));
    let mut counter = 2;
    while candidate.exists() {
        candidate = folder.join(format!("hives-{stamp}-{counter}"));
        counter += 1;
    }
    candidate
}

/// One hive of `save_commands`; /y: never stop at reg.exe's overwrite prompt.
fn save_command(dest_dir: &Path, hive: &str) -> Vec<String> {
    let file = hive_file(dest_dir, hive).display().to_string();
    vec![win_join(&system32(), &["reg.exe"]), "save".into(), format!(r"HKLM\{hive}"), file, "/y".into()]
}

/// `command_text`: what ran, for the audit log.
pub fn command_text(dest_dir: &Path) -> String {
    HIVES.map(|hive| format!(r#"reg save HKLM\{hive} "{}" /y"#, hive_file(dest_dir, hive).display())).join("; ")
}

/// `estimate_bytes`: about what the backup will take, None when unknown.
pub fn estimate_bytes() -> Option<u64> {
    hive_bytes(&Path::new(&system32()).join("config"))
}

/// The size of the hive files in `config`.
pub fn hive_bytes(config: &Path) -> Option<u64> {
    HIVES.iter().map(|hive| std::fs::metadata(config.join(hive)).ok().map(|file| file.len())).sum()
}

/// `HiveBackupResult`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HiveBackupResult {
    pub success: bool,
    pub detail: String,
    pub dest_dir: PathBuf,
    pub files: Vec<PathBuf>,
}

/// `save_hives`: success only when every hive was written. reg.exe's text is
/// localized, so only its exit code and the file count.
pub fn save_hives(dest_dir: &Path, mut run: impl FnMut(&[String], Duration) -> RunResult) -> HiveBackupResult {
    let result = |detail: String, files| HiveBackupResult {
        success: detail.is_empty(),
        detail,
        dest_dir: dest_dir.to_owned(),
        files,
    };
    if let Err(error) = std::fs::create_dir_all(dest_dir) {
        return result(format!("Cannot create {}: {error}", dest_dir.display()), Vec::new());
    }
    let mut files = Vec::new();
    for hive in HIVES {
        let target = hive_file(dest_dir, hive);
        let ended = run(&save_command(dest_dir, hive), HIVE_SAVE_TIMEOUT);
        let written = target.is_file();
        files.push(target);
        let problem = match ended {
            Ok(end) if end.exit_code == 0 && written => continue,
            // Exit 1: not elevated, or the disk is full.
            Ok(end) => format!("failed (exit {}).", end.exit_code),
            Err(RunError::TimedOut) => format!("timed out after {}s.", HIVE_SAVE_TIMEOUT.as_secs()),
            Err(RunError::NotStarted(why)) => format!("could not start: {why}"),
        };
        // Half a backup is none, and it can be hundreds of MB on the stick.
        for file in &files {
            let _ = std::fs::remove_file(file);
        }
        let _ = std::fs::remove_dir(dest_dir); // only when now empty
        return result(format!(r"reg save HKLM\{hive} {problem}"), Vec::new());
    }
    result(String::new(), files)
}

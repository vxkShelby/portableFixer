//! What the app measures on this PC, read-only: the before/after snapshot of
//! a batch (`snapshot.take_snapshot`) and the facts read once at start
//! (`sysinfo.get_static_info`). Anything that cannot be read is None.
//!
//! The snapshot starts no process and is bounded: a folder walk stops at its
//! budget and gives a lower bound, the Recycle Bin gets [`Budgets::recycle_bin`].

use crate::preflight::run_built_in;
use crate::snapshot::round;
use crate::state::Env;
use pfx_core::audit::utc_now_iso;
use pfx_core::exec::RunError;
use pfx_core::pystr::{collapse_whitespace, splitlines, strip};
use pfx_core::target::Api;
use pfx_core::value::Value;
use pfx_core::win::{self, registry_raw, registry_subkeys, registry_text, registry_values, Hive, RegistryValue};
use std::collections::BTreeSet;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

/// How long the parts of a snapshot may take.
#[derive(Debug, Clone, Copy)]
pub struct Budgets {
    /// For each of the two temp folders.
    pub walk: Duration,
    pub walk_entries: usize,
    pub recycle_bin: Duration,
    pub inventory: Duration,
}

impl Default for Budgets {
    fn default() -> Self {
        Budgets {
            walk: Duration::from_millis(90),
            walk_entries: 40_000,
            recycle_bin: Duration::from_millis(60),
            inventory: Duration::from_millis(300),
        }
    }
}

const INVENTORY_MAX_ENTRIES: usize = 2000;
const MB: f64 = 1024.0 * 1024.0;
const GB: f64 = 1024.0 * MB;
const REG_BINARY: u32 = 3;
const REG_DWORD: u32 = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WalkResult {
    pub size_bytes: u64,
    pub files: u64,
    /// False: a budget ran out, the rest is a lower bound.
    pub complete: bool,
}

/// `walk_folder_size`: links and junctions are not followed. None when the
/// folder itself cannot be listed.
pub fn walk_folder_size(root: &Path, time: Duration, max_entries: usize) -> Option<WalkResult> {
    let deadline = Instant::now() + time;
    let mut found = WalkResult { size_bytes: 0, files: 0, complete: false };
    let mut entries = 0;
    let mut stack = vec![root.to_owned()];
    let mut first = true;
    while let Some(folder) = stack.pop() {
        let listing = match std::fs::read_dir(folder) {
            Ok(listing) => listing,
            Err(_) if first => return None,
            Err(_) => continue,
        };
        first = false;
        for entry in listing {
            let entry = entry.ok()?;
            entries += 1;
            if entries > max_entries || (entries % 256 == 0 && Instant::now() > deadline) {
                return Some(found);
            }
            // is_symlink() is also true for a junction.
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_dir() {
                stack.push(entry.path());
            } else if let (true, Ok(data)) = (kind.is_file(), entry.metadata()) {
                found.size_bytes += data.len();
                found.files += 1;
            }
        }
        if !stack.is_empty() && Instant::now() > deadline {
            return Some(found);
        }
    }
    Some(WalkResult { complete: true, ..found })
}

/// Bytes and items in this user's Recycle Bin on every local drive
/// (SHQueryRecycleBinW). Read from the folders because deny.toml keeps the
/// shell API out of this workspace.
fn recycle_bin() -> Option<(u64, u64)> {
    let sid = win::Win32Api.process_sid()?;
    let mut total = (0u64, 0u64);
    for drive in win::local_drives() {
        let (bytes, items) = bin_folder(Path::new(&format!(r"{drive}$Recycle.Bin\{sid}")))?;
        total = (total.0.checked_add(bytes)?, total.1 + items);
    }
    Some(total)
}

/// One drive's folder. As in the shell, a `$I` record (the size is at byte 8)
/// counts only while its `$R` file or folder is there.
fn bin_folder(folder: &Path) -> Option<(u64, u64)> {
    // No folder: nothing was deleted on that drive yet.
    let Ok(listing) = std::fs::read_dir(folder) else { return Some((0, 0)) };
    let (mut bytes, mut items) = (0u64, 0u64);
    for entry in listing {
        let path = entry.ok()?.path();
        let name = path.file_name()?.to_string_lossy();
        let Some(rest) = name.strip_prefix("$I") else { continue };
        if std::fs::symlink_metadata(path.with_file_name(format!("$R{rest}"))).is_err() {
            continue;
        }
        let mut head = [0u8; 16];
        std::fs::File::open(&path).ok()?.read_exact(&mut head).ok()?;
        bytes = bytes.checked_add(u64::from_le_bytes(head[8..].try_into().ok()?))?;
        items += 1;
    }
    Some((bytes, items))
}

/// `_with_timeout`: a probe that takes too long is left to end by itself.
fn with_timeout<T: Send + 'static>(probe: fn() -> Option<T>, timeout: Duration) -> Option<T> {
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || sender.send(probe()));
    receiver.recv_timeout(timeout).ok().flatten()
}

const USER_RUN: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
const RUN: &str = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run";
const RUN_32: &str = r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run";

/// (hive, Run key, the StartupApproved list that can switch its entries off).
const RUN_KEYS: [(Hive, &str, &str); 3] = [
    (Hive::CurrentUser, USER_RUN, r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"),
    (Hive::LocalMachine, RUN, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"),
    (Hive::LocalMachine, RUN_32, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32"),
];

/// `count_startup_entries`: entries of the Run keys that Task Manager did not
/// switch off (an odd first byte). `read` gives None for a refused key and
/// nothing for a missing one; None when every Run key was refused.
pub fn count_startup_entries(read: impl Fn(Hive, &str) -> Option<Vec<RegistryValue>>) -> Option<usize> {
    let mut total = None;
    for (hive, run_key, approved_key) in RUN_KEYS {
        let Some(values) = read(hive, run_key) else { continue };
        let approved = read(hive, approved_key).unwrap_or_default();
        let off = |name: &str| {
            let flag = approved.iter().find(|value| value.name == name);
            flag.is_some_and(|flag| flag.kind == REG_BINARY && flag.data.first().is_some_and(|byte| byte & 1 == 1))
        };
        let on = values.iter().filter(|value| !value.name.is_empty() && !off(&value.name)).count();
        total = Some(total.unwrap_or(0) + on);
    }
    total
}

/// The `%NAME%` part of `os.path.expandvars`; an unknown name stays as it is.
fn expand_variables(text: &str) -> String {
    let mut out = String::new();
    let mut rest = text;
    while let Some((before, after)) = rest.split_once('%') {
        out.push_str(before);
        let Some((name, tail)) = after.split_once('%') else {
            out.push('%');
            rest = after;
            continue;
        };
        match std::env::var_os(name).filter(|_| !name.is_empty() && !name.contains('=')) {
            Some(value) => out.push_str(&value.to_string_lossy()),
            None if name.is_empty() => out.push('%'),
            None => out.push_str(&format!("%{name}%")),
        }
        rest = tail;
    }
    out + rest
}

/// `_winreg_services`: automatic services whose program is outside the
/// Windows folder. None: over the time, or the list was refused.
fn third_party_services(system_root: &str, deadline: Instant) -> Option<Vec<String>> {
    const SERVICES: &str = r"SYSTEM\CurrentControlSet\Services";
    let system_root = system_root.to_lowercase();
    let mut found = Vec::new();
    for name in registry_subkeys(Hive::LocalMachine, SERVICES)? {
        if Instant::now() >= deadline {
            return None;
        }
        let key = format!(r"{SERVICES}\{name}");
        let number = |value| match registry_raw(Hive::LocalMachine, &key, value)?? {
            (REG_DWORD, data) => Some(u32::from_le_bytes(data.try_into().ok()?)),
            _ => None,
        };
        // 2 = automatic; 0x30 = runs in a process, not a driver.
        if number("Start") != Some(2) || number("Type").is_none_or(|kind| kind & 0x30 == 0) {
            continue;
        }
        let Some(image) = registry_text(Hive::LocalMachine, &key, "ImagePath") else { continue };
        // A value that is no text is no Windows path either.
        let image = image.unwrap_or_else(|| "?".into());
        let program = expand_variables(&image);
        let program = strip(&program).trim_start_matches('"').to_lowercase();
        if strip(&image).is_empty() || (!system_root.is_empty() && program.starts_with(&system_root)) {
            continue;
        }
        found.push(format!("Service: {name}"));
    }
    Some(found)
}

fn variable(env: Env, name: &str) -> Option<String> {
    env(name).filter(|value| !value.is_empty()).map(|value| value.to_string_lossy().into_owned())
}

fn windows_folder(env: Env) -> Option<String> {
    variable(env, "SystemRoot").or_else(|| variable(env, "windir"))
}

fn startup_files(env: Env) -> Vec<String> {
    let mut found = Vec::new();
    for base in ["ProgramData", "APPDATA"].iter().filter_map(|name| variable(env, name)) {
        let folder = Path::new(&base).join(r"Microsoft\Windows\Start Menu\Programs\Startup");
        let Ok(names) = std::fs::read_dir(folder).and_then(|files| {
            files.map(|file| Ok(file?.file_name().to_string_lossy().into_owned())).collect::<std::io::Result<Vec<_>>>()
        }) else {
            continue;
        };
        found.extend(names.iter().filter(|n| n.to_lowercase() != "desktop.ini").map(|n| format!("Startup: {n}")));
    }
    found
}

/// `_task_files`: scheduled tasks outside `\Microsoft`, from the task store.
/// None: a folder was refused (it needs administrator rights) or over the time.
fn task_files(system_root: &str, deadline: Instant) -> Option<Vec<String>> {
    let root = Path::new(system_root).join(r"System32\Tasks");
    let skip = root.as_os_str().to_string_lossy().chars().count();
    let mut found = Vec::new();
    let mut stack = vec![root];
    while let Some(folder) = stack.pop() {
        if Instant::now() >= deadline {
            return None;
        }
        for entry in std::fs::read_dir(folder).ok()? {
            let entry = entry.ok()?;
            let path = entry.path();
            let relative: String = path.to_string_lossy().chars().skip(skip).collect();
            if relative.to_lowercase().starts_with(r"\microsoft") {
                continue;
            }
            match entry.file_type() {
                Ok(kind) if kind.is_dir() => stack.push(path),
                Ok(kind) if kind.is_file() => found.push(format!("Task: {relative}")),
                _ => {}
            }
        }
    }
    Some(found)
}

/// `autostart_inventory`: names of what starts with Windows. None unless
/// every part was read in full: what is missing from a partial list would
/// look new at the next visit.
pub fn autostart_inventory(env: Env, time: Duration) -> Option<Vec<String>> {
    let deadline = Instant::now() + time;
    let system_root = windows_folder(env).unwrap_or_default();
    let mut found = BTreeSet::new();
    for (hive, source, key) in [
        (Hive::LocalMachine, "hklm", RUN),
        (Hive::LocalMachine, "hklm32", RUN_32),
        (Hive::CurrentUser, "user", USER_RUN),
    ] {
        let values = registry_values(hive, key)?;
        found.extend(values.iter().filter(|v| !v.name.is_empty()).map(|v| format!("Run ({source}): {}", v.name)));
    }
    found.extend(startup_files(env));
    found.extend(third_party_services(&system_root, deadline)?);
    found.extend(task_files(&system_root, deadline)?);
    Some(found.into_iter().take(INVENTORY_MAX_ENTRIES).collect())
}

/// `_default_temp_dirs`: the user's and Windows' own.
pub fn default_temp_dirs(env: Env) -> (Option<PathBuf>, Option<PathBuf>) {
    let user = variable(env, "TEMP").or_else(|| variable(env, "TMP")).map(PathBuf::from);
    let windows = windows_folder(env).map(|root| Path::new(&root).join("Temp"));
    let normal = |path: &PathBuf| {
        let full = std::path::absolute(path).unwrap_or_else(|_| path.clone());
        PathBuf::from(full.to_string_lossy().to_lowercase()) // compared by parts: no trailing separator
    };
    // Running as SYSTEM %TEMP% is Windows\Temp: count it once.
    let same = user.is_some() && user.as_ref().map(normal) == windows.as_ref().map(normal);
    (user.filter(|_| !same), windows)
}

/// `take_snapshot`, in Python's key order. `checks`: the last known "already
/// applied?" state of each action.
pub fn take_snapshot(env: Env, checks: Option<&Value>, budgets: &Budgets) -> Value {
    let started = Instant::now();
    let mut snap: Vec<(Value, Value)> = Vec::new();
    let mut put = |key: &str, value: Option<Value>| snap.push((Value::Str(key.into()), value.unwrap_or(Value::Null)));
    let int = |value: u64| Value::Int(value.into());
    let rounded = |value: f64, digits| Value::Float(round(value, digits));

    put("taken_at", Some(Value::Str(utc_now_iso())));
    let drive = env("SystemDrive").map_or_else(|| "C:".into(), |drive| drive.to_string_lossy().into_owned());
    let space = win::disk_space(&format!(r"{drive}\"));
    put("free_gb", space.map(|(free, _)| rounded(free as f64 / GB, 2)));
    put("total_gb", space.map(|(_, total)| rounded(total as f64 / GB, 2)));

    let (user_temp, windows_temp) = default_temp_dirs(env);
    for (prefix, folder) in [("temp_user", user_temp), ("temp_windows", windows_temp)] {
        let found = folder.and_then(|folder| walk_folder_size(&folder, budgets.walk, budgets.walk_entries));
        put(&format!("{prefix}_mb"), found.map(|f| rounded(f.size_bytes as f64 / MB, 1)));
        put(&format!("{prefix}_files"), found.map(|f| int(f.files)));
        put(&format!("{prefix}_complete"), found.map(|f| Value::Bool(f.complete)));
    }

    let bin = with_timeout(recycle_bin, budgets.recycle_bin);
    put("recycle_bin_mb", bin.map(|(bytes, _)| rounded(bytes as f64 / MB, 1)));
    put("recycle_bin_items", bin.map(|(_, items)| int(items)));
    put("startup_entries", count_startup_entries(registry_values).map(|n| int(n as u64)));
    let memory = win::physical_memory();
    let whole_mb = |bytes: u64| Value::Int((bytes as f64 / MB).round_ties_even() as i128);
    put("mem_available_mb", memory.map(|(available, _)| whole_mb(available)));
    put("mem_total_mb", memory.map(|(_, total)| whole_mb(total)));
    let autostart = autostart_inventory(env, budgets.inventory);
    put("autostart", autostart.map(|names| Value::Seq(names.into_iter().map(Value::Str).collect())));
    if let Some(checks) = checks.filter(|checks| checks.is_truthy()) {
        put("checks", Some(checks.clone()));
    }
    put("snapshot_ms", Some(rounded(started.elapsed().as_secs_f64() * 1000.0, 1)));
    Value::Map(snap)
}

/// `StaticInfo`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StaticInfo {
    pub os_name: String,
    pub cpu_name: String,
    pub cpu_cores: u32,
    pub local_ip: String,
    pub ram_speed_mhz: Option<i64>,
    /// One "Name: Health" line per drive.
    pub disk_health_summary: Option<String>,
}

/// What `get_static_info` asks PowerShell, and the address this PC would use
/// to reach the internet: Python asks the routing table with a UDP socket,
/// which clippy.toml forbids here. Nothing is sent. The modules are loaded by
/// path: searching for the commands reads every installed module, which took
/// half a minute on a PC with many (the CI runner).
const STATIC_PS: &str = "'Microsoft.PowerShell.Utility','CimCmdlets','NetTCPIP','Storage' | \
    ForEach-Object { Import-Module \"$PSHOME\\Modules\\$_\" -EA SilentlyContinue }; \
    (Find-NetRoute -RemoteIPAddress 8.8.8.8 -EA SilentlyContinue | Select-Object -First 1).IPAddress; \
    '---PF_SEP---'; \
    (Get-CimInstance Win32_PhysicalMemory | Select-Object -First 1 -ExpandProperty Speed); \
    '---PF_SEP---'; \
    (Get-PhysicalDisk | ForEach-Object { \"$($_.FriendlyName): $($_.HealthStatus)\" }) -join [char]10";
/// Python gives 20 s to the RAM and disk part alone.
const STATIC_PS_TIMEOUT: Duration = Duration::from_secs(30);

/// The rules of `_get_ram_speed_and_disk_health` for what PowerShell printed:
/// a speed that is no number makes both unknown.
pub fn parse_hardware(speed: &str, health: &str) -> (Option<i64>, Option<String>) {
    let speed = match strip(speed) {
        "" => None,
        text => match text.parse() {
            Ok(speed) => Some(speed),
            Err(_) => return (None, None),
        },
    };
    let status = |text: &str| match strip(text) {
        // Some builds print the enum's number.
        "0" => "Healthy".to_owned(),
        "1" => "Warning".to_owned(),
        "2" => "Unhealthy".to_owned(),
        other => other.to_owned(),
    };
    let lines: Vec<String> = splitlines(strip(health))
        .into_iter()
        .filter(|line| !strip(line).is_empty())
        .map(|line| match line.rsplit_once(':') {
            Some((name, health)) => format!("{}: {}", strip(name), status(health)),
            None => status(line),
        })
        .collect();
    (speed, (!lines.is_empty()).then(|| lines.join("\n")))
}

/// `get_static_info`'s Windows name. The registry still says "Windows 10" on
/// Windows 11; the build number tells them apart.
pub fn os_name(product: Option<&str>, build: Option<&str>, display_version: Option<&str>) -> String {
    let mut name = product.filter(|name| !name.is_empty()).unwrap_or("Windows").to_owned();
    if build.and_then(|build| build.parse::<u32>().ok()).is_some_and(|build| build >= 22000) {
        name = name.replace("Windows 10", "Windows 11");
    }
    match display_version.filter(|version| !version.is_empty()) {
        Some(version) => format!("{name} {version}"),
        None => name,
    }
}

/// `paths.os_version_text`: "Windows-11-10.0.26200-SP0". Windows 10 and later
/// have no service packs.
pub fn os_version(workstation: bool, [major, minor, build]: [u32; 3]) -> String {
    let release = match (workstation, build) {
        (true, 22000..) => "11",
        (true, _) => "10",
        (false, 26100..) => "2025Server",
        (false, 20348..) => "2022Server",
        (false, 17763..) => "2019Server",
        (false, _) => "2016Server",
    };
    format!("Windows-{release}-{major}.{minor}.{build}-SP0")
}

/// `sys.getwindowsversion().major >= 10`; the value exists since Windows 10. Not known is no.
pub fn is_windows_10_or_later() -> bool {
    const VERSION: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion";
    let major = registry_raw(Hive::LocalMachine, VERSION, "CurrentMajorVersionNumber").flatten();
    major.is_some_and(|(kind, data)| {
        kind == REG_DWORD && data.try_into().is_ok_and(|major| u32::from_le_bytes(major) >= 10)
    })
}

/// [`os_version`] of this PC; "Windows" when the registry does not say.
pub fn os_version_text() -> String {
    const VERSION: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion";
    const PRODUCT: &str = r"SYSTEM\CurrentControlSet\Control\ProductOptions";
    let number = |name| match registry_raw(Hive::LocalMachine, VERSION, name)?? {
        (REG_DWORD, data) => Some(u32::from_le_bytes(data.try_into().ok()?)),
        _ => None,
    };
    let read = || {
        let build = registry_text(Hive::LocalMachine, VERSION, "CurrentBuildNumber")??.parse().ok()?;
        let product = registry_text(Hive::LocalMachine, PRODUCT, "ProductType")??;
        let version = [number("CurrentMajorVersionNumber")?, number("CurrentMinorVersionNumber")?, build];
        Some(os_version(product == "WinNT", version))
    };
    read().unwrap_or_else(|| "Windows".into())
}

/// Address, RAM speed and disk health from [`STATIC_PS`]'s output. Of a run
/// that did not finish only a complete address counts: a disk may be missing.
fn parse_static(output: &str, finished: bool) -> (String, Option<i64>, Option<String>) {
    const SEPARATOR: &str = "---PF_SEP---";
    let (address, rest) = output.split_once(SEPARATOR).unwrap_or_default();
    let (speed, health) = rest.split_once(SEPARATOR).filter(|_| finished).unwrap_or_default();
    let (speed, disks) = parse_hardware(speed, health);
    let address = strip(address);
    (if address.is_empty() { "N/A" } else { address }.to_owned(), speed, disks)
}

/// `get_static_info`. Starts PowerShell: call it off the window's thread.
/// Without PowerShell the address is "N/A" and the last two are None.
pub fn static_info() -> StaticInfo {
    let read = |key, name| registry_text(Hive::LocalMachine, key, name).flatten().map(|text| strip(&text).to_owned());
    let windows = |name| read(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", name);
    let cpu = read(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString");

    let (finished, output) = match run_built_in(STATIC_PS, STATIC_PS_TIMEOUT) {
        Ok(end) => (end.exit_code >= 0, end.stdout),
        Err(RunError::TimedOut(stdout)) => (false, stdout),
        Err(RunError::NotStarted(_)) => (false, Vec::new()),
    };
    let (local_ip, ram_speed_mhz, disk_health_summary) = parse_static(&String::from_utf8_lossy(&output), finished);

    StaticInfo {
        os_name: os_name(
            windows("ProductName").as_deref(),
            windows("CurrentBuildNumber").as_deref(),
            windows("DisplayVersion").as_deref(),
        ),
        cpu_name: collapse_whitespace(cpu.as_deref().filter(|name| !name.is_empty()).unwrap_or("Unknown CPU")),
        cpu_cores: win::processor_count().max(1),
        local_ip,
        ram_speed_mhz,
        disk_health_summary,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_recycle_bin_record_counts_while_its_file_is_there() {
        let folder = std::env::temp_dir().join(format!("pfx-bin-{}", std::process::id()));
        assert_eq!(bin_folder(&folder), Some((0, 0)), "no folder yet");
        std::fs::create_dir_all(folder.join("$RBBBBBB")).unwrap();
        let record = |size: u64| [2u64.to_le_bytes(), size.to_le_bytes(), [0; 8]].concat();
        for (name, data) in [
            ("$IAAAAAA.txt", record(5)),
            ("$RAAAAAA.txt", b"12345".to_vec()),
            ("$IBBBBBB", record(1 << 33)), // a deleted folder
            ("$ICCCCCC.txt", record(7)),   // its file is gone
            ("desktop.ini", Vec::new()),
        ] {
            std::fs::write(folder.join(name), data).unwrap();
        }
        let found = bin_folder(&folder);
        std::fs::write(folder.join("$IAAAAAA.txt"), "short").unwrap();
        let damaged = bin_folder(&folder);
        std::fs::remove_dir_all(&folder).unwrap();
        assert_eq!((found, damaged), (Some(((1 << 33) + 5, 2)), None));
    }

    #[test]
    fn an_unfinished_answer_keeps_only_the_address() {
        let output = "10.0.0.5\n---PF_SEP---\n3200\n---PF_SEP---\nA: Healthy";
        assert_eq!(parse_static(output, true), ("10.0.0.5".into(), Some(3200), Some("A: Healthy".into())));
        assert_eq!(parse_static(output, false), ("10.0.0.5".into(), None, None));
        assert_eq!(parse_static("10.0.", false), ("N/A".into(), None, None));
    }

    #[test]
    fn variables_are_expanded_like_python() {
        let root = std::env::var("SystemRoot").unwrap();
        assert_eq!(expand_variables(r"%SystemRoot%\x %pfx none% %% 5%"), format!(r"{root}\x %pfx none% % 5%"));
    }

    #[test]
    fn a_probe_that_hangs_is_given_up() {
        let slow = || {
            std::thread::sleep(Duration::from_secs(5));
            Some(1)
        };
        assert_eq!(with_timeout(slow, Duration::from_millis(20)), None);
        assert_eq!(with_timeout(|| Some(1), Duration::from_secs(5)), Some(1));
    }
}

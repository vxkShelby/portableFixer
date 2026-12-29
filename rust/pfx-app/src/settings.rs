//! `portablefix/settings.py`: Data/settings.json, shared with the Python app.
//! Every field is checked by type, and a value that does not fit gives that
//! field's safe default - a `dry_run` that is not a bool means DRY-RUN on.

use crate::{branding, json};
use pfx_core::casefold::casefold;
use pfx_core::pystr;
use pfx_core::value::Value;
use std::path::{Path, PathBuf};

pub const DEFAULT_LANGUAGE: &str = "sk";
pub const SUPPORTED_LANGUAGES: [&str; 2] = ["sk", "en"];
/// "auto" follows the light/dark setting of Windows.
pub const DEFAULT_THEME: &str = "auto";
pub const SUPPORTED_THEMES: [&str; 3] = ["auto", "light", "dark"];
pub const MAX_CUSTOM_PRESETS: usize = 20;
pub const MAX_PRESET_NAME_LENGTH: usize = 40;
pub const MAX_TECHNICIAN_NAME_LENGTH: usize = 60;

/// `PRESETS`: the built-in presets, name -> action ids.
pub const PRESETS: [(&str, &[&str]); 3] = [
    (
        "quick_clean",
        &[
            "user_temp",
            "system_temp",
            "recycle_bin",
            "prefetch",
            "wer_reports",
            "thumbnail_cache",
            "directx_shader_cache",
            "browser_cache_sweep",
        ],
    ),
    (
        "full_diagnostic",
        &[
            "os_info",
            "computer_info",
            "bios_info",
            "cpu_info",
            "memory_info",
            "volumes",
            "physical_disks",
            "recent_hotfixes",
            "pending_reboot",
            "eventlog_critical_7d",
            "bsod_summary",
            "crash_bugcheck_triage",
            "whea_hardware_errors",
            "disk_reliability_counters",
            "defender_status",
            "top_cpu_processes",
            "sec_defender_status",
            "sec_firewall_status",
            "sec_uac_status",
            "battery_wear",
            "boot_safe_mode_status",
            "drv_problem_devices",
            "drv_gpu_info",
        ],
    ),
    (
        "privacy_debloat",
        &[
            "debloat_disable_telemetry",
            "debloat_disable_suggestions",
            "debloat_disable_web_search",
            "debloat_disable_copilot",
            "debloat_disable_widgets",
            "debloat_disable_advertising_id",
            "debloat_disable_diagtrack",
            "debloat_disable_ceip_tasks",
        ],
    ),
];

/// The fields of `settings.Settings`; what each one is for is written there.
#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub language: String,
    pub dry_run: bool,
    pub winget_ignored_ids: Vec<String>,
    /// Package id -> version, in the file's order.
    pub winget_updated_unknown: Vec<(String, String)>,
    pub winget_auto_check_minutes: i128,
    /// Name -> action ids, in the file's order.
    pub custom_presets: Vec<(String, Vec<String>)>,
    pub technician_name: String,
    pub quiet_mode: bool,
    pub redact_for_client: bool,
    pub branding_company: String,
    pub branding_company_id: String,
    pub branding_contact: String,
    pub branding_logo: String,
    pub allow_modified_modules: bool,
    pub sysinfo_collapsed: bool,
    pub first_run_seen: bool,
    pub home_mode: bool,
    pub theme: String,
    pub last_host: String,
    pub rust_engine: bool,
}

impl Default for Settings {
    /// Every field missing: the defaults.
    fn default() -> Self {
        Settings::from_value(&Value::Null)
    }
}

impl Settings {
    fn from_value(data: &Value) -> Settings {
        let is_true = |key| data.get(key) == Some(&Value::Bool(true));
        let one_of = |key, allowed: &[&str], default: &str| {
            data.get(key).and_then(Value::as_str).filter(|v| allowed.contains(v)).unwrap_or(default).to_owned()
        };
        Settings {
            language: one_of("language", &SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE),
            dry_run: data.get("dry_run") != Some(&Value::Bool(false)),
            winget_ignored_ids: strings(data.get("winget_ignored_ids")).unwrap_or_default(),
            winget_updated_unknown: entries(data.get("winget_updated_unknown"))
                .filter_map(|(id, version)| Some((id.to_owned(), version.as_str()?.to_owned())))
                .collect(),
            winget_auto_check_minutes: data
                .get("winget_auto_check_minutes")
                .and_then(Value::as_int)
                .unwrap_or(0)
                .max(0),
            custom_presets: entries(data.get("custom_presets"))
                .filter(|(name, _)| !pystr::strip(name).is_empty() && pystr::py_len(name) <= MAX_PRESET_NAME_LENGTH)
                .filter_map(|(name, ids)| Some((name.to_owned(), strings(Some(ids)).filter(|ids| !ids.is_empty())?)))
                .take(MAX_CUSTOM_PRESETS)
                .collect(),
            technician_name: branding::clean_text(data.get("technician_name"), MAX_TECHNICIAN_NAME_LENGTH),
            quiet_mode: is_true("quiet_mode"),
            redact_for_client: is_true("redact_for_client"),
            branding_company: branding::clean_text(data.get("branding_company"), branding::MAX_COMPANY_LENGTH),
            branding_company_id: branding::clean_text(data.get("branding_company_id"), branding::MAX_COMPANY_ID_LENGTH),
            branding_contact: branding::clean_text(data.get("branding_contact"), branding::MAX_CONTACT_LENGTH),
            branding_logo: branding::decode_logo(data.get("branding_logo")).map(|(_, logo)| logo).unwrap_or_default(),
            allow_modified_modules: is_true("allow_modified_modules"),
            sysinfo_collapsed: is_true("sysinfo_collapsed"),
            first_run_seen: is_true("first_run_seen"),
            home_mode: is_true("home_mode"),
            theme: one_of("theme", &SUPPORTED_THEMES, DEFAULT_THEME),
            last_host: data.get("last_host").and_then(Value::as_str).unwrap_or_default().to_owned(),
            rust_engine: data.get("rust_engine").is_none() || is_true("rust_engine"),
        }
    }

    /// `dataclasses.asdict`, in the order Python writes the keys; `rust_engine` only when it is off.
    fn to_value(&self) -> Value {
        let text = |s: &String| Value::Str(s.clone());
        let list = |items: &[String]| Value::Seq(items.iter().map(text).collect());
        let mut fields = vec![
            ("language", text(&self.language)),
            ("dry_run", Value::Bool(self.dry_run)),
            ("winget_ignored_ids", list(&self.winget_ignored_ids)),
            (
                "winget_updated_unknown",
                Value::Map(self.winget_updated_unknown.iter().map(|(id, v)| (text(id), text(v))).collect()),
            ),
            ("winget_auto_check_minutes", Value::Int(self.winget_auto_check_minutes)),
            (
                "custom_presets",
                Value::Map(self.custom_presets.iter().map(|(name, ids)| (text(name), list(ids))).collect()),
            ),
            ("technician_name", text(&self.technician_name)),
            ("quiet_mode", Value::Bool(self.quiet_mode)),
            ("redact_for_client", Value::Bool(self.redact_for_client)),
            ("branding_company", text(&self.branding_company)),
            ("branding_company_id", text(&self.branding_company_id)),
            ("branding_contact", text(&self.branding_contact)),
            ("branding_logo", text(&self.branding_logo)),
            ("allow_modified_modules", Value::Bool(self.allow_modified_modules)),
            ("sysinfo_collapsed", Value::Bool(self.sysinfo_collapsed)),
            ("first_run_seen", Value::Bool(self.first_run_seen)),
            ("home_mode", Value::Bool(self.home_mode)),
            ("theme", text(&self.theme)),
            ("last_host", text(&self.last_host)),
        ];
        if !self.rust_engine {
            fields.push(("rust_engine", Value::Bool(false)));
        }
        Value::Map(fields.into_iter().map(|(key, value)| (Value::Str(key.into()), value)).collect())
    }

    /// Back to DRY-RUN on another (or an unknown) PC; the same PC keeps the
    /// saved mode. True when a saved live mode was switched off.
    pub fn start_on_host(&mut self, host: &str) -> bool {
        let same = !host.is_empty() && casefold(host) == casefold(&self.last_host);
        self.last_host = host.to_owned();
        if same || self.dry_run {
            return false;
        }
        self.dry_run = true;
        true
    }
}

/// The strings of a list, None when it is not a list.
fn strings(value: Option<&Value>) -> Option<Vec<String>> {
    match value {
        Some(Value::Seq(items)) => Some(items.iter().filter_map(Value::as_str).map(str::to_owned).collect()),
        _ => None,
    }
}

/// The entries of a mapping, none when it is not one.
fn entries(value: Option<&Value>) -> impl Iterator<Item = (&str, &Value)> {
    let entries = match value {
        Some(Value::Map(entries)) => entries.as_slice(),
        _ => &[],
    };
    entries.iter().filter_map(|(key, value)| Some((key.as_str()?, value)))
}

pub fn settings_path(base_dir: &Path) -> PathBuf {
    base_dir.join("Data").join("settings.json")
}

/// The saved settings; the defaults when the file is missing or damaged.
pub fn load_settings(base_dir: &Path) -> Settings {
    let data = std::fs::read(settings_path(base_dir))
        .ok()
        .and_then(|bytes| String::from_utf8(bytes).ok())
        // An editor may add a byte order mark; Python skips it too.
        .and_then(|text| json::loads(text.strip_prefix('\u{feff}').unwrap_or(&text)).ok());
    Settings::from_value(&data.unwrap_or(Value::Null))
}

/// Writes the same bytes as Python's `save_settings`.
pub fn save_settings(base_dir: &Path, settings: &Settings) -> std::io::Result<()> {
    let path = settings_path(base_dir);
    std::fs::create_dir_all(base_dir.join("Data"))?;
    let mut text = json::dumps_indented(&settings.to_value());
    if cfg!(windows) {
        // Python writes the file in text mode.
        text = text.replace('\n', "\r\n");
    }
    // Written aside and renamed: a stick pulled out mid-write leaves the
    // previous settings.json whole.
    let tmp_path = path.with_file_name("settings.json.tmp");
    std::fs::write(&tmp_path, text)?;
    std::fs::rename(tmp_path, path)
}

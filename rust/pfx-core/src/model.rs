//! `portablefix/models.py`. Serialized field names are the Python
//! attribute names: `pfx catalog` and the Python dump compare key by key.

use crate::ops::Op;
use serde::Serialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum RiskLevel {
    #[serde(rename = "SAFE")]
    Safe,
    #[serde(rename = "MODERATE")]
    Moderate,
    #[serde(rename = "DESTRUCTIVE")]
    Destructive,
    #[serde(rename = "REQUIRES_REBOOT")]
    RequiresReboot,
}

impl RiskLevel {
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "SAFE" => Self::Safe,
            "MODERATE" => Self::Moderate,
            "DESTRUCTIVE" => Self::Destructive,
            "REQUIRES_REBOOT" => Self::RequiresReboot,
            _ => return None,
        })
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Safe => "SAFE",
            Self::Moderate => "MODERATE",
            Self::Destructive => "DESTRUCTIVE",
            Self::RequiresReboot => "REQUIRES_REBOOT",
        }
    }
}

/// The module group the window files a module under (`ModuleCategory`).
pub const CATEGORIES: [&str; 10] = [
    "DIAGNOSTICS",
    "CLEANUP",
    "REPAIR",
    "SECURITY",
    "ANTIVIRUS",
    "DRIVER_UPDATES",
    "WINGET",
    "UNINSTALLER",
    "DASHBOARD",
    "HARDWARE",
];

#[derive(Debug, Clone, Serialize)]
pub struct ActionDef {
    pub id: String,
    pub label_sk: String,
    pub label_en: String,
    pub risk: RiskLevel,
    pub command: String,
    pub description_sk: String,
    pub description_en: String,
    pub preview_command: Option<String>,
    pub undo_command: Option<String>,
    pub inactivity_timeout_sec: Option<u64>,
    pub hard_cap_sec: Option<u64>,
    pub exclude_from_select_all: bool,
    /// None = derived from the risk tier (preflight.changes_system).
    pub changes_system: Option<bool>,
    pub stresses_disk: bool,
    pub needs_internet: bool,
    pub bitlocker_sensitive: bool,
    pub restarts_pc: bool,
    pub restart_before_next: bool,
    /// Declarative operations (research G10); command, preview and check are generated.
    pub ops: Vec<Op>,
    pub items_command: Option<String>,
    pub check_command: Option<String>,
    pub cleanup_command: Option<String>,
    pub has_undo: bool,
}

impl ActionDef {
    pub fn label(&self, language: &str) -> &str {
        if language == "en" {
            &self.label_en
        } else {
            &self.label_sk
        }
    }

    pub fn description(&self, language: &str) -> &str {
        if language == "en" {
            &self.description_en
        } else {
            &self.description_sk
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ModuleDef {
    pub module_id: String,
    pub category: String,
    /// From UserModules/ (research G32).
    pub custom: bool,
    pub actions: Vec<ActionDef>,
}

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

    /// `cli._RISK_RANK`: what an accepted risk covers; REQUIRES_REBOOT counts as MODERATE.
    pub fn rank(self) -> u8 {
        match self {
            Self::Safe => 0,
            Self::Moderate | Self::RequiresReboot => 1,
            Self::Destructive => 2,
        }
    }
}

/// Where an action's text came from. Only the catalog loader can make
/// anything but the default, so an elevated [`crate::exec::run`] can tell a
/// plan built from trusted files from any other text.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Provenance(Origin);

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Origin {
    #[default]
    Unverified,
    Signed,
    ProtectedInstall,
}

impl Provenance {
    /// Parsed from the very bytes the signed manifest vouches for.
    pub(crate) const SIGNED: Provenance = Provenance(Origin::Signed);
    /// Loaded from under Program Files, where only an administrator can write (owner decision D13).
    pub(crate) const PROTECTED_INSTALL: Provenance = Provenance(Origin::ProtectedInstall);

    pub fn is_signed(self) -> bool {
        self.0 == Origin::Signed
    }

    /// An elevated process may run it.
    pub fn may_run_elevated(self) -> bool {
        self.0 != Origin::Unverified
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
    #[serde(skip)]
    pub provenance: Provenance,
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

//! PortableFix engine in Rust, phases 1 and 2a of the staged port (rust/README.md).
//!
//! Mirrors the Python engine, which stays the source of truth:
//!
//! * [`catalog`] - `portablefix/module_engine.py` + `models.py`: load
//!   `Modules/*/actions.yaml`, optionally from bytes checked against the
//!   signed manifest (S6: one read, hashed and parsed from the same bytes);
//! * [`ops`] - the generated command/preview/check of `ops:` actions
//!   (`portablefix/ops.py`) and the undo step generated from a state file;
//! * [`plan`] - `executor.build_execution_plan` and `action_service.prepare_plan`;
//! * [`ps_helpers`] - the shared PowerShell prelude (`portablefix/ps_helpers.py`);
//! * [`integrity`] - `signing.py`, `sha256sums.py`, `integrity.py`;
//! * [`symptoms`] - `portablefix/symptoms.py`: `Modules/symptoms.yaml` and the complaint matcher;
//! * [`exec`], [`output`] - `executor.PlanRun` and how it reads output (phase 2a);
//! * [`undo`], [`audit`] - `action_service.undo_outcome`, `undo.py`, `audit_log.py`;
//! * [`redaction`] - `portablefix/redaction.py`; [`pyjson`] - Python's `json`;
//! * [`update`] - the updater's checks (`updater.py`, `update_swap.py`), phase 2b;
//! * [`temp`], [`target`] - %TEMP% self-protection and target-user detection, phase 2b.
//!
//! Only [`exec`] starts processes and only `win` uses `unsafe`; nothing
//! opens a socket (rust/clippy.toml).

/// `version.APP_VERSION`, read from the Python source: a release raises it in one place.
pub fn app_version() -> &'static str {
    let source = include_str!("../../../portablefix/version.py");
    let quoted = source.split_once("APP_VERSION = \"").and_then(|(_, rest)| rest.split_once('"'));
    quoted.expect("version.py names the version").0
}

pub mod audit;
pub mod casefold;
pub mod catalog;
pub mod exec;
pub mod fold_table;
pub mod integrity;
pub mod model;
pub mod ops;
pub mod output;
pub mod plan;
pub mod ps_helpers;
pub mod pyjson;
pub mod pystr;
pub mod redaction;
pub mod symptoms;
pub mod target;
pub mod temp;
pub mod undo;
pub mod update;
pub mod value;
#[cfg(windows)]
pub mod win;

/// The constant PowerShell texts, generated from the Python modules by
/// `scripts/rust_oracle.py resources` so both sides run the same bytes.
pub(crate) mod resources {
    use serde::Deserialize;
    use std::sync::OnceLock;

    #[derive(Deserialize)]
    pub struct PsText {
        pub helpers: Vec<(String, String)>,
        pub harden_ps: String,
        pub undo_save_paths: String,
        pub undo_safe_paths: String,
        pub undo_restore_paths: String,
        pub ops_engine: Vec<String>,
        pub ops_apply: Vec<String>,
        pub ops_hive_funcs: Vec<String>,
    }

    pub fn ps_text() -> &'static PsText {
        static TEXT: OnceLock<PsText> = OnceLock::new();
        TEXT.get_or_init(|| {
            serde_json::from_str(include_str!("../resources/ps_text.json"))
                .expect("resources/ps_text.json is embedded at build time and valid")
        })
    }
}

//! `pfx-app` - what the window and the command line share: settings, state
//! folder, pre-flight, batch runner, reports, texts. No `unsafe`, no network,
//! and processes start only through `pfx_core::exec`.
#![forbid(unsafe_code)]

/// `version.APP_VERSION`, read from the Python source: a release raises it in one place.
pub fn app_version() -> &'static str {
    let source = include_str!("../../../portablefix/version.py");
    let quoted = source.split_once("APP_VERSION = \"").and_then(|(_, rest)| rest.split_once('"'));
    quoted.expect("version.py names the version").0
}

pub mod batch;
pub mod batch_resume;
pub mod branding;
pub mod handoff;
#[cfg(windows)]
pub mod install_registry;
pub mod json;
pub mod preflight;
pub mod report;
#[cfg(windows)]
pub mod retention;
pub mod safety;
pub mod settings;
pub mod snapshot;
pub mod state;
#[cfg(windows)]
pub mod sysinfo;
#[cfg(windows)]
pub mod visits;

#[cfg(test)]
mod tests {
    #[test]
    fn the_version_is_the_one_of_the_app() {
        assert!(super::app_version().split('.').all(|part| part.parse::<u32>().is_ok()), "{}", super::app_version());
    }
}

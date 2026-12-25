//! `pfx-app` - what the window and the command line share: settings, state
//! folder, pre-flight, batch runner, reports, texts. No `unsafe`, no network,
//! and processes start only through `pfx_core::exec`.
#![forbid(unsafe_code)]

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

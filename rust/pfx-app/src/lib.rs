//! `pfx-app` - what the window and the command line share: settings, state
//! folder, pre-flight, batch runner, reports, texts. No `unsafe`, no network,
//! and processes start only through `pfx_core::exec`.
#![forbid(unsafe_code)]

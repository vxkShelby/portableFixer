//! Differential test of the update verification (`pfx_core::update`)
//! against the real Python code: `scripts/rust_update_oracle.py` runs
//! `check_for_update`, `download_update`, `_safe_parts` and `stage_update`
//! on a generated corpus and records every verdict; Rust must agree on each
//! case. Skipped without PFX_UPDATE_ORACLE, except where PFX_REQUIRE_ORACLE=1.
//!
//! [`DEVIATIONS`] lists the cases where Rust is stricter on purpose (each
//! documented in update.rs and rust/README.md): there Rust must refuse and
//! Python must not agree - any other disagreement fails the test.

use base64::Engine;
use pfx_core::casefold;
use pfx_core::integrity::{sha256_hex, RELEASE_KEYS_B64};
use pfx_core::pyjson;
use pfx_core::update::{self, ReleaseCheck};
use serde_json::Value as Json;
use std::path::Path;

/// (section, case id, why Rust differs). Rust's verdict must be a refusal.
const DEVIATIONS: &[(&str, &str, &str)] = &[
    ("versions", "1.\u{663}\u{660}", "non-ASCII decimal digits are refused (Python reads them)"),
    ("versions", "1.\u{216b}", "a non-ASCII numeric character is refused (Python stops at it)"),
    ("versions", "1.\u{bd}", "a non-ASCII numeric character is refused (Python stops at it)"),
    ("versions", "\u{ff11}.30", "fullwidth digits are refused (Python reads them)"),
    ("releases", "tag-arabic-indic", "non-ASCII digits in the tag are refused"),
    ("releases", "tag-fullwidth", "non-ASCII digits in the tag are refused"),
    ("releases", "nan", "JSON NaN is refused (pyjson)"),
    ("releases", "lone-surrogate", "a lone surrogate escape is refused (serde_json)"),
    ("sha256", "signature-noncanonical-b64", "non-canonical base64 is refused (as in integrity.rs)"),
    ("packages", "tag-superscript", "a non-ASCII digit in the tag is refused (Python skips the tag check)"),
    ("packages", "version-arabic-indic", "non-ASCII digits in the signed version are refused"),
];

fn deviation(section: &str, id: &str) -> Option<&'static str> {
    DEVIATIONS.iter().find(|(s, i, _)| *s == section && *i == id).map(|d| d.2)
}

fn b64(s: &Json) -> Vec<u8> {
    base64::engine::general_purpose::STANDARD.decode(s.as_str().expect("base64 text")).expect("base64")
}

fn keys(case: &Json) -> Vec<[u8; 32]> {
    case["keys"].as_array().expect("keys").iter().map(|k| b64(k).try_into().expect("32-byte key")).collect()
}

fn str_of(j: &Json) -> &str {
    j.as_str().expect("a string")
}

/// An error text compared by its fixed prefix where the rest is Python's
/// exception text (`UnicodeDecodeError`, `int()` limits...).
fn same_error(rust: &str, python: &str) -> bool {
    for prefix in [update::UNREADABLE_PREFIX, update::UNPACK_PREFIX] {
        if python.starts_with(prefix) {
            return rust.starts_with(prefix);
        }
    }
    rust == python
}

#[derive(Default)]
struct Tally {
    agreed: usize,
    deviations: Vec<String>,
    mismatches: Vec<String>,
}

impl Tally {
    /// `refused`: Rust's verdict is a refusal (needed for a listed deviation).
    fn check(&mut self, section: &str, id: &str, same: bool, refused: bool, detail: String) {
        match (same, deviation(section, id)) {
            (true, None) => self.agreed += 1,
            (false, Some(why)) if refused => self.deviations.push(format!("{section}/{id}: {why}")),
            (true, Some(_)) => self.mismatches.push(format!("{section}/{id}: listed as a deviation but agrees")),
            _ => self.mismatches.push(format!("{section}/{id}: {detail}")),
        }
    }
}

fn release_verdict(got: &ReleaseCheck, want: &Json) -> bool {
    match (got, str_of(&want["kind"])) {
        (ReleaseCheck::Latest, "latest") => true,
        (ReleaseCheck::Failed(r), "failed") => {
            let reason = str_of(&want["reason"]);
            if [update::NO_TAG, update::NO_TRUSTED_PACKAGE].contains(&reason) {
                r == reason
            } else {
                r.starts_with("error: ")
            }
        }
        (ReleaseCheck::Newer(info), "newer") => {
            info.version == str_of(&want["version"])
                && info.package_url == str_of(&want["package_url"])
                && info.sha256_url.as_deref() == want["sha256_url"].as_str()
                && pyjson::dumps(&info.notes, true) == str_of(&want["notes_json"])
        }
        _ => false,
    }
}

#[test]
fn rust_update_verification_matches_python() {
    let Ok(path) = std::env::var("PFX_UPDATE_ORACLE") else {
        assert!(
            std::env::var_os("PFX_REQUIRE_ORACLE").is_none(),
            "PFX_REQUIRE_ORACLE is set but PFX_UPDATE_ORACLE is not"
        );
        eprintln!(
            "SKIPPED: set PFX_UPDATE_ORACLE to the output of `python scripts/rust_update_oracle.py <file> <dir>`"
        );
        return;
    };
    let oracle: Json = serde_json::from_str(&std::fs::read_to_string(path).expect("oracle file")).expect("oracle JSON");
    let mut t = Tally::default();

    // The tables Rust embeds, against the runner's Python.
    let keys_py: Vec<&str> = oracle["release_keys"].as_array().unwrap().iter().map(str_of).collect();
    assert_eq!(keys_py, RELEASE_KEYS_B64, "the pinned release keys differ from signing.PUBLIC_KEYS");
    let hosts: Vec<&str> = oracle["trusted_hosts"].as_array().unwrap().iter().map(str_of).collect();
    let mut ours = update::TRUSTED_HOSTS.to_vec();
    ours.sort_unstable();
    assert_eq!(hosts, ours, "the download host allow-list differs");
    let nfkc: Vec<u64> = oracle["nfkc_forbidden"].as_array().unwrap().iter().map(|c| c.as_u64().unwrap()).collect();
    assert_eq!(nfkc, update::NFKC_FORBIDDEN.iter().map(|&c| u64::from(c)).collect::<Vec<_>>(), "NFKC table");
    let fold: Vec<(u64, &str)> =
        oracle["casefold"].as_array().unwrap().iter().map(|r| (r[0].as_u64().unwrap(), str_of(&r[1]))).collect();
    assert_eq!(fold, casefold::TABLE.iter().map(|&(c, f)| (u64::from(c), f)).collect::<Vec<_>>(), "casefold table");

    for case in oracle["versions"].as_array().unwrap() {
        let (remote, local) = (str_of(&case["remote"]), str_of(&case["local"]));
        let got = update::is_newer(remote, local);
        let same = match (&got, case["is_newer"].as_bool()) {
            (Ok(g), Some(w)) => *g == w,
            (Err(_), None) => true,
            _ => false,
        };
        t.check("versions", remote, same, got.is_err(), format!("Rust {got:?}, Python {}", case["is_newer"]));
    }

    for case in oracle["urls"].as_array().unwrap() {
        let url = str_of(&case["url"]);
        let got = update::is_trusted_url(url);
        let same = match (&got, case["trusted"].as_bool()) {
            (Ok(g), Some(w)) => *g == w,
            (Err(_), None) => true,
            _ => false,
        };
        t.check("urls", url, same, !matches!(got, Ok(true)), format!("Rust {got:?}, Python {}", case["trusted"]));
    }

    for case in oracle["releases"].as_array().unwrap() {
        let id = str_of(&case["id"]);
        let got = update::check_release(&b64(&case["raw_b64"]), str_of(&case["current"]));
        let same = release_verdict(&got, &case["verdict"]);
        let refused = matches!(got, ReleaseCheck::Failed(_));
        t.check("releases", id, same, refused, format!("Rust {got:?}, Python {}", case["verdict"]));
    }

    let sha = &oracle["sha256"];
    let package_sha = sha256_hex(&b64(&sha["package_b64"]));
    assert_eq!(str_of(&sha["no_sha_url"]), update::NO_SHA256);
    for case in sha["cases"].as_array().unwrap() {
        let id = str_of(&case["id"]);
        let got = match update::expected_package_sha256(&b64(&case["raw_b64"]), &keys(case)) {
            Ok(h) if h == package_sha => "ok",
            Ok(_) => update::HASH_MISMATCH,
            Err(e) => e,
        };
        let want = str_of(&case["verdict"]);
        t.check("sha256", id, got == want, got != "ok", format!("Rust {got:?}, Python {want:?}"));
    }

    for case in oracle["names"].as_array().unwrap() {
        let name = str_of(&case["name"]);
        let got = update::safe_parts(name);
        let same = match (&got, case.get("parts")) {
            (Ok(parts), Some(want)) => {
                parts.iter().map(String::as_str).collect::<Vec<_>>()
                    == want.as_array().unwrap().iter().map(str_of).collect::<Vec<_>>()
            }
            (Err(e), None) => e == str_of(&case["error"]),
            _ => false,
        };
        t.check("names", name, same, got.is_err(), format!("Rust {got:?}, Python {case}"));
    }

    let entry_errors = [
        "unsafe path in the update package",
        "the update package has more than one top-level folder",
        "file outside the package folder",
        "duplicate entry in the update package",
        "the update package is empty",
    ];
    let entries_of = |case: &Json| -> Vec<(String, u64)> {
        case["entries"].as_array().unwrap().iter().map(|e| (str_of(&e[0]).to_owned(), e[1].as_u64().unwrap())).collect()
    };
    for case in oracle["zips"].as_array().unwrap() {
        let id = str_of(&case["id"]);
        let got = update::check_zip_entries(&entries_of(case));
        let python = case["error"].as_str().unwrap_or("");
        let same = match &got {
            Err(e) => e == python,
            Ok(summary) => {
                const MIB: u128 = 1024 * 1024;
                let space = python.strip_prefix("not enough free space next to the install: ");
                !entry_errors.iter().any(|p| python.starts_with(p))
                    && space.is_none_or(|rest| {
                        rest.starts_with(&format!("{} MB needed", update::needed_free_space(summary.total) / MIB))
                    })
            }
        };
        t.check("zips", id, same, got.is_err(), format!("Rust {got:?}, Python {python:?}"));
    }

    for case in oracle["packages"].as_array().unwrap() {
        let id = str_of(&case["id"]);
        assert!(update::check_zip_entries(&entries_of(case)).is_ok(), "packages/{id}: the zip's entries");
        let got = update::verify_stage(
            Path::new(str_of(&case["root"])),
            str_of(&case["current"]),
            case["tag"].as_str(),
            &keys(case),
        );
        let same = match (&got, case.get("error")) {
            (Err(e), Some(want)) => same_error(e, str_of(want)),
            (Ok(v), None) => v.as_deref() == case["version"].as_str(),
            _ => false,
        };
        let python = case.get("error").unwrap_or(&case["version"]);
        t.check("packages", id, same, got.is_err(), format!("Rust {got:?}, Python {python}"));
    }

    eprintln!(
        "update differential: {} cases agree, {} documented deviations (Rust stricter), {} mismatches",
        t.agreed,
        t.deviations.len(),
        t.mismatches.len()
    );
    for d in &t.deviations {
        eprintln!("  deviation {d}");
    }
    assert!(t.mismatches.is_empty(), "mismatches:\n{}", t.mismatches.join("\n"));
    assert_eq!(t.deviations.len(), DEVIATIONS.len(), "a listed deviation has no case");
}

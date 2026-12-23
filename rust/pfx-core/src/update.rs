//! Update verification (`updater.check_for_update`, the checks in
//! `updater.download_update`, `update_swap._safe_parts`, the entry loop of
//! `update_swap._extract_and_verify`, `_verify_layout`, `_verify_manifest`
//! and the tag rule of `stage_update`, `version.parse_version`/`is_newer`).
//!
//! Pure verification: no network, no download, no extraction, no swap. The
//! swap stays PowerShell (`update_swap.py`, RUST_REWRITE_PROPOSAL.md
//! section 4). Everything here takes bytes or reads files read-only, and
//! every check runs in the order Python runs it, with Python's messages.
//!
//! Stricter than Python on purpose (each one refuses where Python would
//! go on; listed in rust/README.md and in the differential test):
//! * a version with a non-ASCII digit-like character is an error (Python
//!   reads any Unicode decimal digit and crashes on superscripts);
//! * the signature's base64 must be canonical (as in [`crate::integrity`]);
//! * JSON `NaN`/`Infinity` and lone surrogates are refused ([`crate::pyjson`]);
//! * a bracketed host is checked with Rust's IPv6 parser, not `ipaddress`.

use crate::casefold::casefold;
use crate::integrity::{
    parse_manifest_version, parse_sha256sums_text, real_files, rel_posix, sha256_file, verified_body,
};
use crate::pyjson::repr;
use crate::pystr::split_whitespace;
use crate::value::Value;
use std::cmp::Ordering;
use std::path::Path;

pub const PACKAGE_ASSET: &str = "portablefix-portable.zip";
pub const SHA256_ASSET: &str = "portablefix-portable.zip.sha256";
/// `updater._TRUSTED_DOWNLOAD_HOSTS`.
pub const TRUSTED_HOSTS: [&str; 2] = ["github.com", "objects.githubusercontent.com"];
pub const MANIFEST_EXE: &str = "App/PortableFix.exe";
pub const SWAP_FOLDERS: [&str; 3] = ["App", "Modules", "Vendor"];
/// `update_swap._FREE_SPACE_FACTOR` / `_FREE_SPACE_EXTRA`.
const FREE_SPACE_FACTOR: f64 = 1.1;
const FREE_SPACE_EXTRA: u128 = 20 * 1024 * 1024;
/// Python's `int()` refuses longer digit strings (`sys.get_int_max_str_digits()`).
const INT_MAX_STR_DIGITS: usize = 4300;
/// Upper bounds for what the CLI reads into memory (Python has none). The
/// real files are ~4 KB (release JSON without notes), 100 bytes and ~200 KB.
pub const MAX_RELEASE_JSON: u64 = 8 << 20;
pub const MAX_SHA256_ASSET: u64 = 64 << 10;
pub const MAX_SHA256SUMS: u64 = 16 << 20;

pub const NO_TAG: &str = "release without a tag";
pub const NO_TRUSTED_PACKAGE: &str = "newer release without a trusted package";
pub const NO_SHA256: &str = "Release has no SHA256 manifest - refusing to install.";
pub const NOT_SIGNED: &str = "SHA256 manifest is not signed with the PortableFix release key - refusing to install.";
pub const MALFORMED: &str = "SHA256 manifest is empty or malformed - refusing to install.";
pub const HASH_MISMATCH: &str = "Downloaded package does not match expected SHA256.";
pub const UNPACK_PREFIX: &str = "could not unpack the update: ";
pub const UNREADABLE_PREFIX: &str = "the update's SHA256SUMS is unreadable: ";

/// Characters whose NFKC form contains one of `/?#@:` (Python 3.12,
/// Unicode 15.0); `urllib.parse._checknetloc` refuses a netloc holding one.
/// The differential test compares the list with the runner's Python.
pub const NFKC_FORBIDDEN: [u32; 19] = [
    0x2047, 0x2048, 0x2049, 0x2100, 0x2101, 0x2105, 0x2106, 0x2A74, 0xFE13, 0xFE16, 0xFE55, 0xFE56, 0xFE5F, 0xFE6B,
    0xFF03, 0xFF0F, 0xFF1A, 0xFF1F, 0xFF20,
];

// --- versions ----------------------------------------------------------------

/// `version.parse_version`: every component as its decimal digits without
/// leading zeros (Python ints are unbounded, so no integer type here),
/// padded to three. Err where Python's `int()` raises, and (stricter) for
/// any non-ASCII numeric character.
pub fn parse_version(v: &str) -> Result<Vec<String>, String> {
    let v = v.trim_start_matches(['v', 'V']);
    let mut parts = Vec::new();
    for p in v.split('.') {
        let mut digits = String::new();
        for ch in p.chars() {
            if ch.is_ascii_digit() {
                digits.push(ch);
            } else if !ch.is_ascii() && ch.is_numeric() {
                return Err(format!(
                    "non-ASCII digit {} in version {}",
                    repr(&Value::Str(ch.into())),
                    repr(&Value::Str(v.into()))
                ));
            } else {
                break;
            }
        }
        if digits.len() > INT_MAX_STR_DIGITS {
            return Err(format!("version component longer than {INT_MAX_STR_DIGITS} digits"));
        }
        let trimmed = digits.trim_start_matches('0');
        parts.push(if trimmed.is_empty() { "0".to_owned() } else { trimmed.to_owned() });
    }
    while parts.len() < 3 {
        parts.push("0".into());
    }
    Ok(parts)
}

fn cmp_versions(a: &[String], b: &[String]) -> Ordering {
    for (x, y) in a.iter().zip(b) {
        let o = x.len().cmp(&y.len()).then_with(|| x.cmp(y));
        if o != Ordering::Equal {
            return o;
        }
    }
    a.len().cmp(&b.len())
}

/// `version.is_newer(remote, local)`.
pub fn is_newer(remote: &str, local: &str) -> Result<bool, String> {
    Ok(cmp_versions(&parse_version(remote)?, &parse_version(local)?) == Ordering::Greater)
}

// --- URLs --------------------------------------------------------------------

/// `updater._is_trusted_download_url` for a str: `urllib.parse.urlparse`'s
/// scheme and hostname (Python 3.12), https and an allow-listed host only.
/// Err where urlparse raises ValueError.
pub fn is_trusted_url(url: &str) -> Result<bool, String> {
    let url: String =
        url.trim_start_matches(|c: char| c <= ' ').chars().filter(|c| !matches!(c, '\t' | '\r' | '\n')).collect();
    let mut scheme = "";
    let mut rest = url.as_str();
    if let Some(i) = url.find(':') {
        let head = &url[..i];
        if i > 0
            && head.starts_with(|c: char| c.is_ascii_alphabetic())
            && head.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c))
        {
            scheme = head;
            rest = &url[i + 1..];
        }
    }
    let mut netloc = "";
    if let Some(after) = rest.strip_prefix("//") {
        netloc = &after[..after.find(['/', '?', '#']).unwrap_or(after.len())];
        if netloc.contains('[') != netloc.contains(']') {
            return Err("Invalid IPv6 URL".into());
        }
        if netloc.contains('[') {
            check_bracketed_netloc(netloc)?;
        }
    }
    if !netloc.is_ascii() {
        let forbidden = netloc.chars().filter(|c| !"@:#?".contains(*c)).any(|c| NFKC_FORBIDDEN.contains(&(c as u32)));
        if forbidden {
            return Err("netloc contains invalid characters under NFKC normalization".into());
        }
    }
    let Some(host) = hostname(netloc) else { return Ok(false) };
    Ok(scheme.eq_ignore_ascii_case("https") && TRUSTED_HOSTS.contains(&host.as_str()))
}

/// `SplitResult.hostname`: lower case up to a `%` zone id.
fn hostname(netloc: &str) -> Option<String> {
    let hostinfo = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let host = match hostinfo.split_once('[') {
        Some((_, bracketed)) => bracketed.split_once(']').map_or(bracketed, |(h, _)| h),
        None => hostinfo.split_once(':').map_or(hostinfo, |(h, _)| h),
    };
    if host.is_empty() {
        return None;
    }
    Some(match host.split_once('%') {
        Some((h, zone)) => format!("{}%{zone}", h.to_lowercase()),
        None => host.to_lowercase(),
    })
}

/// `urllib.parse._check_bracketed_netloc` / `_check_bracketed_host`.
fn check_bracketed_netloc(netloc: &str) -> Result<(), String> {
    let invalid = || Err("Invalid IPv6 URL".to_owned());
    let hostinfo = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let host = match hostinfo.split_once('[') {
        Some((before, bracketed)) => {
            if !before.is_empty() {
                return invalid();
            }
            let (host, port) = bracketed.split_once(']').unwrap_or((bracketed, ""));
            if !port.is_empty() && !port.starts_with(':') {
                return invalid();
            }
            host
        }
        None => hostinfo.split_once(':').map_or(hostinfo, |(h, _)| h),
    };
    if let Some(future) = host.strip_prefix('v') {
        // \Av[a-fA-F0-9]+\..+\Z
        let hex = future.chars().take_while(char::is_ascii_hexdigit).count();
        let tail = &future[hex..];
        let ok = hex > 0 && tail.len() > 1 && tail.starts_with('.') && !tail.contains('\n');
        return if ok { Ok(()) } else { Err("IPvFuture address is invalid".into()) };
    }
    if host.parse::<std::net::Ipv4Addr>().is_ok() {
        return Err("An IPv4 address cannot be in brackets".into());
    }
    // IPv6Address: an optional non-empty %scope without a second '%'.
    let addr = match host.split_once('%') {
        Some((_, scope)) if scope.is_empty() || scope.contains('%') => return Err("invalid scope".into()),
        Some((addr, _)) => addr,
        None => host,
    };
    addr.parse::<std::net::Ipv6Addr>()
        .map(|_| ())
        .map_err(|_| format!("{} does not appear to be an IPv4 or IPv6 address", repr(&Value::Str(host.into()))))
}

/// `_is_trusted_download_url(value)` for any JSON value: urlparse treats a
/// falsy non-str like "" and raises for a truthy one.
fn is_trusted_value(v: &Value) -> Result<bool, String> {
    match v {
        Value::Str(s) => is_trusted_url(s),
        other if !other.is_truthy() => Ok(false),
        other => Err(format!("urlparse({})", repr(other))),
    }
}

// --- the release JSON ----------------------------------------------------------

#[derive(Debug, Clone, PartialEq)]
pub struct UpdateInfo {
    pub version: String,
    pub package_url: String,
    /// None for a missing, falsy or untrusted URL (the download then refuses).
    pub sha256_url: Option<String>,
    pub notes: Value,
}

#[derive(Debug, Clone, PartialEq)]
pub enum ReleaseCheck {
    Newer(UpdateInfo),
    /// This is the latest version.
    Latest,
    /// [`NO_TAG`], [`NO_TRUSTED_PACKAGE`], or "error: ..." where Python's
    /// `check_for_update` catches an exception.
    Failed(String),
}

fn error(what: impl std::fmt::Display) -> String {
    format!("error: {what}")
}

/// `dict.get(key, default)` that raises (AttributeError) on a non-dict.
fn dict_get<'a>(v: &'a Value, key: &str) -> Result<Option<&'a Value>, String> {
    match v {
        Value::Map(_) => Ok(v.get(key)),
        other => Err(error(format!("{} has no .get", repr(other)))),
    }
}

/// `next((a for a in assets if a.get("name", "").lower() == name), None)`.
fn find_asset<'a>(assets: &'a Value, name: &str) -> Result<Option<&'a Value>, String> {
    let items: &[Value] = match assets {
        Value::Seq(items) => items,
        Value::Map(m) if m.is_empty() => &[],
        Value::Str(s) if s.is_empty() => &[],
        // Iterating a dict gives its keys, a str its characters: neither has .get.
        Value::Map(_) | Value::Str(_) => return Err(error("an asset is not a mapping")),
        other => return Err(error(format!("assets {} are not iterable", repr(other)))),
    };
    for asset in items {
        let asset_name = match dict_get(asset, "name")? {
            None => String::new(),
            Some(Value::Str(s)) => s.to_lowercase(),
            Some(other) => return Err(error(format!("asset name {} has no .lower", repr(other)))),
        };
        if asset_name == name {
            return Ok(Some(asset));
        }
    }
    Ok(None)
}

/// `check_for_update` after the download of the release JSON.
pub fn check_release(raw: &[u8], current_version: &str) -> ReleaseCheck {
    check_release_inner(raw, current_version).unwrap_or_else(ReleaseCheck::Failed)
}

fn check_release_inner(raw: &[u8], current_version: &str) -> Result<ReleaseCheck, String> {
    let text = std::str::from_utf8(raw).map_err(error)?;
    let data = crate::pyjson::loads(text).map_err(error)?;
    let tag = dict_get(&data, "tag_name")?.cloned().unwrap_or(Value::Str(String::new()));
    if !tag.is_truthy() {
        return Ok(ReleaseCheck::Failed(NO_TAG.into()));
    }
    let Value::Str(tag) = tag else { return Err(error("the tag is not a str")) };
    if !is_newer(&tag, current_version).map_err(error)? {
        return Ok(ReleaseCheck::Latest);
    }
    let empty = Value::Seq(Vec::new());
    let assets = dict_get(&data, "assets")?.unwrap_or(&empty);
    let zip_asset = find_asset(assets, PACKAGE_ASSET)?;
    let Some(zip_asset) = zip_asset else { return Ok(ReleaseCheck::Failed(NO_TRUSTED_PACKAGE.into())) };
    let package_url = zip_asset.get("browser_download_url").ok_or_else(|| error("KeyError browser_download_url"))?;
    if !is_trusted_value(package_url).map_err(error)? {
        return Ok(ReleaseCheck::Failed(NO_TRUSTED_PACKAGE.into()));
    }
    let Value::Str(package_url) = package_url else { unreachable!("only a str can be trusted") };
    let sha256_url = match find_asset(assets, SHA256_ASSET)? {
        Some(a) => Some(a.get("browser_download_url").ok_or_else(|| error("KeyError browser_download_url"))?),
        None => None,
    };
    let sha256_url = match sha256_url {
        Some(url) if url.is_truthy() => match (is_trusted_value(url).map_err(error)?, url) {
            (true, Value::Str(s)) => Some(s.clone()),
            _ => None,
        },
        _ => None,
    };
    Ok(ReleaseCheck::Newer(UpdateInfo {
        version: tag.trim_start_matches(['v', 'V']).to_owned(),
        package_url: package_url.clone(),
        sha256_url,
        notes: dict_get(&data, "body")?.cloned().unwrap_or(Value::Str(String::new())),
    }))
}

/// The checks `download_update` runs on the `.sha256` asset: the signed
/// body's first token, a 64-digit lower-case hex SHA-256.
pub fn expected_package_sha256(raw: &[u8], keys: &[[u8; 32]]) -> Result<String, &'static str> {
    let body = verified_body(raw, keys).ok_or(NOT_SIGNED)?;
    let text = String::from_utf8_lossy(body);
    let expected = split_whitespace(&text).first().map(|t| t.to_lowercase()).unwrap_or_default();
    if expected.len() != 64 || !expected.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err(MALFORMED);
    }
    Ok(expected)
}

// --- the package -------------------------------------------------------------------

/// Names Windows maps to devices (`update_swap._RESERVED_NAMES`).
fn is_reserved(stem: &str) -> bool {
    if ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"].contains(&stem) {
        return true;
    }
    let mut chars = stem.chars();
    let prefix: String = chars.by_ref().take(3).collect();
    let rest: Vec<char> = chars.collect();
    (prefix == "COM" || prefix == "LPT") && rest.len() == 1 && "123456789¹²³".contains(rest[0])
}

/// `update_swap._safe_parts`: the components of a zip entry or manifest
/// path, or Python's "unsafe path" message.
pub fn safe_parts(name: &str) -> Result<Vec<String>, String> {
    let unsafe_path = || format!("unsafe path in the update package: {}", repr(&Value::Str(name.into())));
    let normalized = name.replace('\\', "/");
    if normalized.is_empty() || normalized.starts_with('/') {
        return Err(unsafe_path());
    }
    let mut parts: Vec<&str> = normalized.split('/').collect();
    if parts.last() == Some(&"") {
        parts.pop();
    }
    if parts.is_empty() {
        return Err(unsafe_path());
    }
    for part in &parts {
        let bad = matches!(*part, "" | "." | "..")
            || part.chars().any(|c| "<>:\"|?*".contains(c) || (c as u32) < 32)
            || part.ends_with(['.', ' '])
            || is_reserved(&part.split('.').next().unwrap_or("").trim_end_matches(' ').to_uppercase());
        if bad {
            return Err(unsafe_path());
        }
    }
    Ok(parts.into_iter().map(str::to_owned).collect())
}

#[derive(Debug, Clone, PartialEq)]
pub struct ZipSummary {
    pub top: String,
    pub files: usize,
    /// The sum of the declared sizes (zip64 sizes can add up past u64).
    pub total: u128,
}

/// The entry loop of `_extract_and_verify` over (name, declared size):
/// safe names, one top-level folder, no file at the top, no two entries
/// Windows would map to one file, not empty.
pub fn check_zip_entries(entries: &[(String, u64)]) -> Result<ZipSummary, String> {
    let mut seen = std::collections::HashSet::new();
    let mut top: Option<String> = None;
    let (mut files, mut total) = (0usize, 0u128);
    for (name, size) in entries {
        let parts = safe_parts(name)?;
        let is_dir = name.replace('\\', "/").ends_with('/');
        match &top {
            None => top = Some(parts[0].clone()),
            Some(t) if *t != parts[0] => return Err("the update package has more than one top-level folder".into()),
            Some(_) => {}
        }
        if is_dir {
            continue;
        }
        let quoted = repr(&Value::Str(name.clone()));
        if parts.len() < 2 {
            return Err(format!("file outside the package folder: {quoted}"));
        }
        if !seen.insert(casefold(&parts.join("/"))) {
            return Err(format!("duplicate entry in the update package: {quoted}"));
        }
        files += 1;
        total += u128::from(*size);
    }
    if files == 0 {
        return Err("the update package is empty".into());
    }
    Ok(ZipSummary { top: top.expect("an entry was seen"), files, total })
}

/// The free space `_extract_and_verify` asks for: `int(total * 1.1) + 20 MiB`.
pub fn needed_free_space(total: u128) -> u128 {
    (total as f64 * FREE_SPACE_FACTOR) as u128 + FREE_SPACE_EXTRA
}

/// `_VERSION_RE.fullmatch` (`[vV]?\d+(\.\d+)*`, ASCII digits; a non-ASCII
/// digit-like character is an error, like in [`parse_version`]).
fn is_version_tag(tag: &str) -> Result<bool, String> {
    if tag.chars().any(|c| !c.is_ascii() && c.is_numeric()) {
        return Err(format!("non-ASCII digit in the tag {}", repr(&Value::Str(tag.into()))));
    }
    let body = tag.strip_prefix(['v', 'V']).unwrap_or(tag);
    Ok(!body.is_empty() && body.split('.').all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit())))
}

/// The whole file, or an error when it is larger than `cap` bytes.
pub fn read_capped(path: &Path, cap: u64) -> std::io::Result<Vec<u8>> {
    use std::io::Read;
    let mut data = Vec::new();
    std::fs::File::open(path)?.take(cap + 1).read_to_end(&mut data)?;
    if data.len() as u64 > cap {
        return Err(std::io::Error::other(format!("larger than {cap} bytes")));
    }
    Ok(data)
}

/// `_verify_layout`, `_verify_manifest` (as the shipped, frozen app runs it)
/// and `stage_update`'s tag rule, on an extracted package folder `root`
/// (the one holding App\). Ok = `staged.version`: the tag if given, else
/// the signed manifest's version. Data/SHA256SUMS is read once; the
/// signature, the version and every hash come from those bytes.
pub fn verify_stage(
    root: &Path,
    current_version: &str,
    tag: Option<&str>,
    keys: &[[u8; 32]],
) -> Result<Option<String>, String> {
    if !root.join("App").join("PortableFix.exe").is_file() {
        return Err("the update package has no App\\PortableFix.exe".into());
    }
    for name in ["Modules", "Vendor"] {
        let folder = root.join(name);
        let empty = match std::fs::read_dir(&folder) {
            Ok(mut d) => d.next().is_none(),
            Err(_) => true,
        };
        if !folder.is_dir() || empty {
            return Err(format!("the update package has no {name} folder, or it is empty"));
        }
    }
    let sums = root.join("Data").join("SHA256SUMS");
    if !sums.is_file() {
        return Err("the update package has no Data\\SHA256SUMS".into());
    }
    if !root.join("PortableFix.cmd").is_file() {
        return Err("the update package has no PortableFix.cmd".into());
    }
    let raw = read_capped(&sums, MAX_SHA256SUMS).map_err(|e| format!("{UNREADABLE_PREFIX}{e}"))?;
    let signed = verified_body(&raw, keys)
        .ok_or_else(|| "the update's SHA256SUMS is not signed with the PortableFix release key".to_owned())?;
    let text = std::str::from_utf8(signed).map_err(|e| format!("{UNREADABLE_PREFIX}{e}"))?;
    let manifest = parse_sha256sums_text(text);
    let manifest_version = parse_manifest_version(text);
    let unpack = |e: String| format!("{UNPACK_PREFIX}{e}");
    match &manifest_version {
        None => return Err("the update's SHA256SUMS names no version - it could be an older release".into()),
        Some(v) if !is_newer(v, current_version).map_err(unpack)? => {
            return Err(format!(
                "the update's SHA256SUMS says version {v}, not newer than the running {current_version}"
            ))
        }
        Some(_) => {}
    }
    if manifest.get(MANIFEST_EXE).is_none() {
        return Err("the update's SHA256SUMS does not cover App/PortableFix.exe".into());
    }
    for (rel, expected) in manifest.iter() {
        let path = safe_parts(rel)?.iter().fold(root.to_path_buf(), |p, part| p.join(part));
        if !path.is_file() {
            return Err(format!("{rel} is listed in SHA256SUMS but missing from the package"));
        }
        if sha256_file(&path).map_err(|e| unpack(e.to_string()))? != expected {
            return Err(format!("{rel} does not match SHA256SUMS - damaged or tampered package"));
        }
    }
    for top in SWAP_FOLDERS {
        let mut links = Vec::new();
        let mut files = real_files(&root.join(top), &mut links);
        files.sort();
        // A link has no business in a package (zipfile never makes one): refused like an unlisted file.
        for path in links.iter().chain(&files) {
            let rel = rel_posix(root, path).unwrap_or_default();
            if manifest.get(&rel).is_none() || links.contains(path) {
                return Err(format!("{rel} is in the package but not in SHA256SUMS"));
            }
        }
    }
    let tag = tag.filter(|t| !t.is_empty());
    if let (Some(t), Some(mv)) = (tag, &manifest_version) {
        if is_version_tag(t).map_err(unpack)?
            && parse_version(t).map_err(unpack)? != parse_version(mv).map_err(unpack)?
        {
            return Err(format!("the release is tagged {t} but its SHA256SUMS says version {mv}"));
        }
    }
    Ok(tag.map(str::to_owned).or(manifest_version))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn versions_compare_like_python() {
        assert!(is_newer("v1.25.0", "1.24.0").unwrap());
        assert!(!is_newer("1.24", "1.24.0").unwrap());
        assert!(is_newer("1.24.0.1", "1.24.0").unwrap());
        assert!(is_newer("1.100", "1.99").unwrap());
        assert!(!is_newer("1.0rc1", "1.0").unwrap());
        assert!(is_newer("99999999999999999999999.0", "1.0").unwrap());
        assert!(is_newer("1.\u{b2}", "1.0").is_err());
        assert!(is_newer(&"9".repeat(4301), "1").is_err());
        assert!(is_newer(&"9".repeat(4300), "1").unwrap());
    }

    #[test]
    fn only_https_on_the_allow_list_is_trusted() {
        assert!(is_trusted_url("https://github.com/x").unwrap());
        assert!(is_trusted_url("HTTPS://GitHub.COM:443/x").unwrap());
        assert!(is_trusted_url(" \thttps://objects.githubusercontent.com/x").unwrap());
        assert!(!is_trusted_url("http://github.com/x").unwrap());
        assert!(!is_trusted_url("https://github.com.evil.example/x").unwrap());
        assert!(!is_trusted_url("https://github.com\\@evil.example/x").unwrap());
        assert!(is_trusted_url("https://evil.example@github.com/x").unwrap());
        assert!(is_trusted_url("https://github.com\u{ff20}x/").is_err());
        assert!(is_trusted_url("https://[::1/").is_err());
        assert!(is_trusted_url("https://[1.2.3.4]/").is_err());
        assert!(!is_trusted_url("https://[::1]/").unwrap());
    }

    #[test]
    fn unsafe_names_are_refused() {
        for bad in
            ["", "/a", "a/../b", "a/./b", "C:/x", "a/b.", "a/b ", "a/CON.txt", "a/com\u{b9}", "a/x\u{1}y", "a//b"]
        {
            assert!(safe_parts(bad).is_err(), "{bad:?}");
        }
        assert_eq!(safe_parts("P\\App\\x.exe").unwrap(), ["P", "App", "x.exe"]);
        assert_eq!(safe_parts("P/App/").unwrap(), ["P", "App"]);
        assert!(safe_parts("P/CONSOLE").is_ok());
    }

    #[test]
    fn entry_rules() {
        let e = |names: &[&str]| names.iter().map(|n| ((*n).to_owned(), 1u64)).collect::<Vec<_>>();
        assert!(check_zip_entries(&e(&["P/", "P/a"])).is_ok());
        assert!(check_zip_entries(&e(&["P/a", "Q/a"])).unwrap_err().contains("more than one"));
        assert!(check_zip_entries(&e(&["a"])).unwrap_err().contains("outside"));
        assert!(check_zip_entries(&e(&["P/Stra\u{df}e", "P/STRASSE"])).unwrap_err().contains("duplicate"));
        assert!(check_zip_entries(&e(&["P/"])).unwrap_err().contains("empty"));
        assert_eq!(needed_free_space(0), 20 * 1024 * 1024);
    }
}

//! Release integrity (`signing.py`, `sha256sums.py`, `integrity.py`).
//!
//! `Data/SHA256SUMS` is "<sha256>  <rel/path>" lines plus a version line,
//! signed by one last line `ed25519:<base64 signature over every byte before
//! that line>`. Only the signed part is ever used: [`verified_body`] returns
//! it and nothing after the signature line counts.
//!
//! Verification is `verify_strict` (rejects small-order keys and
//! non-canonical signatures), at least as strict as libsodium, which
//! PyNaCl uses on the Python side.

use base64::Engine;
use ed25519_dalek::{Signature, VerifyingKey};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::io::Read;
use std::path::{Path, PathBuf};

/// The public halves of the release keys (`signing.PUBLIC_KEYS`); a
/// signature by any one of them is accepted. Compiled in: never read from
/// disk or the environment, where it could be planted.
pub const RELEASE_KEYS_B64: [&str; 1] = ["O9lzLtsl2uQhIDcnXDNAZT2KJvRtLeoM1gFfkqozDTU="];
pub const SIG_PREFIX: &[u8] = b"ed25519:";
pub const MANIFEST: &str = "Data/SHA256SUMS";
pub const MANIFEST_VERSION_PREFIX: &str = "#portablefix-version:";
/// App/ is checked too (reported only); Vendor/ DLLs load into the process.
pub const TARGET_DIRS: [&str; 3] = ["App", "Modules", "Vendor"];
pub const BLOCKING_DIRS: [&str; 2] = ["Modules", "Vendor"];
pub const ALL_MODULES: &str = "*";

pub fn release_keys() -> Vec<[u8; 32]> {
    RELEASE_KEYS_B64
        .iter()
        .map(|k| {
            let bytes = base64::engine::general_purpose::STANDARD.decode(k).expect("valid compiled-in key");
            bytes.try_into().expect("32-byte key")
        })
        .collect()
}

/// rel path -> lower-case hex digest, in manifest order; a later line for
/// the same path replaces the value but keeps the place (a Python dict).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Hashes(Vec<(String, String)>);

impl Hashes {
    pub fn get(&self, rel: &str) -> Option<&str> {
        self.0.iter().find(|(k, _)| k == rel).map(|(_, v)| v.as_str())
    }
    pub fn iter(&self) -> impl Iterator<Item = (&str, &str)> {
        self.0.iter().map(|(k, v)| (k.as_str(), v.as_str()))
    }
    fn insert(&mut self, key: String, value: String) {
        match self.0.iter_mut().find(|(k, _)| *k == key) {
            Some(entry) => entry.1 = value,
            None => self.0.push((key, value)),
        }
    }
}

/// (body, base64 signature) when the last non-empty line is a signature line.
fn split(data: &[u8]) -> Option<(&[u8], &[u8])> {
    let end = data.iter().rposition(|&b| b != b'\r' && b != b'\n').map_or(0, |i| i + 1);
    let stripped = &data[..end];
    let cut = stripped.iter().rposition(|&b| b == b'\n').map_or(0, |i| i + 1);
    let mut line = &stripped[cut..];
    while let [rest @ .., b'\r'] = line {
        line = rest;
    }
    line.strip_prefix(SIG_PREFIX).map(|sig| (&data[..cut], sig))
}

/// The signed part of `data` - only what the signature covers - or None
/// when there is no signature or none of `keys` verifies it. Callers must
/// use the returned bytes, never `data`.
pub fn verified_body<'a>(data: &'a [u8], keys: &[[u8; 32]]) -> Option<&'a [u8]> {
    let (body, sig_b64) = split(data)?;
    let sig_bytes = base64::engine::general_purpose::STANDARD.decode(sig_b64).ok()?;
    let signature = Signature::from_slice(&sig_bytes).ok()?;
    keys.iter()
        .filter_map(|k| VerifyingKey::from_bytes(k).ok())
        .any(|k| k.verify_strict(body, &signature).is_ok())
        .then_some(body)
}

/// [`verified_body`] of the manifest of an app folder: only one of this very
/// version. An older release is signed too, and with its files put on the
/// stick its old actions and scripts would run. Every read of [`MANIFEST`]
/// that is trusted goes through here, so a swap between two reads gains nothing.
fn installed_body<'a>(data: &'a [u8], keys: &[[u8; 32]]) -> Option<&'a [u8]> {
    let body = verified_body(data, keys)?;
    let version = parse_manifest_version(&String::from_utf8_lossy(body))?;
    let ours = crate::update::parse_version(crate::app_version());
    (crate::update::parse_version(&version).ok()? == ours.ok()?).then_some(body)
}

/// `parse_sha256sums_text`: Python `splitlines`/`strip`/`split(None, 1)`
/// semantics, lines that do not split in two are skipped (that is how the
/// version and signature lines stay invisible to old clients).
pub fn parse_sha256sums_text(text: &str) -> Hashes {
    use crate::pystr::{is_space, splitlines, strip};
    let mut result = Hashes::default();
    for line in splitlines(text) {
        let line = strip(line);
        // A comment (the version line among them) is never an entry, as in sha256sums.py.
        if line.starts_with('#') {
            continue;
        }
        let Some(cut) = line.find(is_space) else { continue };
        let digest = &line[..cut];
        let rel = strip(&line[cut..]);
        if rel.is_empty() {
            continue;
        }
        result.insert(rel.to_owned(), strip(digest).to_lowercase());
    }
    result
}

pub fn parse_manifest_version(text: &str) -> Option<String> {
    crate::pystr::splitlines(text)
        .into_iter()
        .map(crate::pystr::strip)
        .find_map(|l| l.strip_prefix(MANIFEST_VERSION_PREFIX))
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
}

pub fn sha256_hex(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// SHA-256 of a file, streamed (lower-case hex).
pub fn sha256_file(path: &Path) -> std::io::Result<String> {
    let mut file = std::fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 65536];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            return Ok(hex(&hasher.finalize()));
        }
        hasher.update(&buf[..n]);
    }
}

/// `path` relative to `base`, with `/` separators.
pub fn rel_posix(base: &Path, path: &Path) -> Option<String> {
    let rel = path.strip_prefix(base).ok()?;
    let parts: Vec<String> = rel.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect();
    Some(parts.join("/"))
}

/// Files under `root`, never descending into a symlink or junction (Rust's
/// `is_symlink` is true for both on Windows); each one skipped goes to `links`.
pub(crate) fn real_files(root: &Path, links: &mut Vec<PathBuf>) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else { continue };
        for entry in entries.filter_map(Result::ok) {
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_symlink() {
                links.push(entry.path());
            } else if kind.is_dir() {
                stack.push(entry.path());
            } else if kind.is_file() {
                files.push(entry.path());
            }
        }
    }
    files
}

/// `check_integrity`: files under `dirs` that differ from the manifest, are
/// not in it, or are listed but gone, plus every link found. When
/// `required`, a missing, unreadable or unsigned manifest, or one of another version, is the one finding
/// [`MANIFEST`] (fail closed); otherwise the check is skipped.
pub fn check_integrity(base: &Path, dirs: &[&str], required: bool, keys: &[[u8; 32]]) -> Vec<String> {
    let Ok(raw) = std::fs::read(base.join(MANIFEST)) else {
        return if required { vec![MANIFEST.into()] } else { vec![] };
    };
    let body = if required { installed_body(&raw, keys) } else { Some(raw.as_slice()) };
    let Some(body) = body else { return vec![MANIFEST.into()] };
    let Ok(text) = std::str::from_utf8(body) else {
        return if required { vec![MANIFEST.into()] } else { vec![] };
    };
    let expected = parse_sha256sums_text(text);
    let mut mismatches = Vec::new();
    let mut seen = HashSet::new();
    let mut links = Vec::new();
    for target in dirs {
        let dir = base.join(target);
        if !dir.exists() {
            continue;
        }
        for file in real_files(&dir, &mut links) {
            let Some(rel) = rel_posix(base, &file) else { continue };
            seen.insert(rel.clone());
            match (expected.get(&rel), sha256_file(&file)) {
                (None, _) => mismatches.push(rel),
                // Unreadable (locked, stick pulled): not a verified file when required.
                (Some(_), Err(_)) if required => mismatches.push(rel),
                (Some(_), Err(_)) => {}
                (Some(want), Ok(got)) if want != got => mismatches.push(rel),
                (Some(_), Ok(_)) => {}
            }
        }
    }
    for (rel, _) in expected.iter() {
        if !seen.contains(rel) && dirs.contains(&rel.split('/').next().unwrap_or("")) {
            mismatches.push(rel.to_owned());
        }
    }
    if required {
        mismatches.extend(links.iter().filter_map(|l| rel_posix(base, l)));
    }
    mismatches
}

/// `check_integrity` passes vacuously when the signed manifest lists no
/// file under a folder that is not there (review M6): a stick holding only
/// some old, validly signed manifest would read "ok". These are the extra
/// findings for `pfx verify`: no `Modules/` folder, or a manifest without
/// one `Modules/*/actions.yaml`. (A verified load needs no such rule: a
/// module the manifest does not list is never loaded.)
pub fn undersized(base: &Path, keys: &[[u8; 32]]) -> Vec<String> {
    let mut findings = Vec::new();
    if !base.join("Modules").is_dir() {
        findings.push("Modules/ (missing)".to_owned());
    }
    let listed =
        signed_hashes(base, keys).iter().any(|(rel, _)| rel.starts_with("Modules/") && rel.ends_with("/actions.yaml"));
    if !listed {
        findings.push(format!("{MANIFEST} (lists no Modules/*/actions.yaml)"));
    }
    findings
}

/// rel path -> sha256 from the signed part of the manifest; empty when
/// missing, not signed by a release key or of another version.
pub fn signed_hashes(base: &Path, keys: &[[u8; 32]]) -> Hashes {
    std::fs::read(base.join(MANIFEST))
        .ok()
        .and_then(|raw| installed_body(&raw, keys).map(|b| parse_sha256sums_text(&String::from_utf8_lossy(b))))
        .unwrap_or_default()
}

/// `paths.is_protected_install`: the resolved folder when it is under
/// Program Files (both views, from HKLM - never %ProgramFiles%, which a
/// standard user can set), else None. Anything unknown is not protected.
pub fn protected_install(dir: &Path) -> Option<PathBuf> {
    let resolved = crate::temp::resolve(dir)?;
    let folded = crate::casefold::casefold(&resolved.to_string_lossy());
    let under = program_files_dirs().iter().any(|root| {
        let root = crate::casefold::casefold(root.trim_end_matches('\\'));
        !root.is_empty() && folded.strip_prefix(&root).is_some_and(|rest| rest.is_empty() || rest.starts_with('\\'))
    });
    under.then_some(resolved)
}

/// `paths._program_files_dirs`.
pub(crate) fn program_files_dirs() -> Vec<String> {
    #[cfg(windows)]
    return ["ProgramFilesDir", "ProgramFilesDir (x86)"]
        .iter()
        .filter_map(|name| {
            crate::win::registry_text(
                crate::win::Hive::LocalMachine,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                name,
            )?
        })
        .collect();
    #[cfg(not(windows))]
    Vec::new()
}

fn blocked_dirs(base: &Path, folder: &str, dirs: &[&str], keys: &[[u8; 32]]) -> HashSet<String> {
    let mut blocked = HashSet::new();
    for rel in check_integrity(base, dirs, true, keys) {
        let parts: Vec<&str> = rel.split('/').collect();
        if parts[0] != folder || parts.len() < 3 {
            return HashSet::from([ALL_MODULES.to_owned()]);
        }
        blocked.insert(parts[1].to_owned());
    }
    blocked
}

/// Modules/ folders that do not match the signed manifest, or
/// {[`ALL_MODULES`]} when the manifest is untrusted or a shared file is off.
pub fn blocked_module_dirs(base: &Path, keys: &[[u8; 32]]) -> HashSet<String> {
    blocked_dirs(base, "Modules", &BLOCKING_DIRS, keys)
}

/// S6 (G3): UserModules/ folders the signed manifest does not cover.
pub fn blocked_user_module_dirs(base: &Path, keys: &[[u8; 32]]) -> HashSet<String> {
    blocked_dirs(base, "UserModules", &["UserModules"], keys)
}

/// `action_service._verified_scanners_copy` (S6 G4): scanners.ps1 is read
/// once, those bytes are checked against the signed Data/SHA256SUMS and
/// written to a new file in `dest_dir` (the Windows Temp folder, whose
/// files a standard user can neither read nor change when an administrator
/// made them). The caller deletes the copy after the run.
pub fn verified_scanners_copy(app_dir: &Path, keys: &[[u8; 32]], dest_dir: &Path) -> Result<PathBuf, String> {
    let rel = crate::plan::SCANNERS_LIB_REL;
    let expected = signed_hashes(app_dir, keys).get(rel).map(str::to_owned);
    let data = std::fs::read(app_dir.join(rel)).map_err(|e| format!("{rel}: {e}"))?;
    if expected.as_deref() != Some(sha256_hex(&data).as_str()) {
        return Err(format!("{rel} does not match the signed Data/SHA256SUMS - not run"));
    }
    use std::hash::{BuildHasher, RandomState};
    use std::io::Write;
    for attempt in 0u32..16 {
        // RandomState is seeded from the OS's random source (tempfile.mkstemp's role).
        let suffix = RandomState::new().hash_one((std::process::id(), attempt));
        let path = dest_dir.join(format!("PortableFix-scanners-{suffix:016x}.ps1"));
        // create_new = O_EXCL: never opens a file someone planted under that name.
        match std::fs::OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut file) => {
                file.write_all(&data).map_err(|e| format!("{}: {e}", path.display()))?;
                return Ok(path);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("{}: {e}", path.display())),
        }
    }
    Err(format!("no free file name in {}", dest_dir.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::{Signer, SigningKey};

    /// tests/signing_keys.py: TEST_SEED = bytes(range(32)).
    fn test_key() -> SigningKey {
        SigningKey::from_bytes(&std::array::from_fn(|i| i as u8))
    }

    fn keys() -> Vec<[u8; 32]> {
        vec![test_key().verifying_key().to_bytes()]
    }

    /// The manifest of this version with these lines, signed.
    fn sign_manifest(lines: &str) -> Vec<u8> {
        sign(format!("{MANIFEST_VERSION_PREFIX}{}\n{lines}", crate::app_version()).as_bytes())
    }

    /// `signing.sign`.
    fn sign(body: &[u8]) -> Vec<u8> {
        let sig = test_key().sign(body).to_bytes();
        [body, SIG_PREFIX, base64::engine::general_purpose::STANDARD.encode(sig).as_bytes(), b"\n"].concat()
    }

    #[test]
    fn signature_matches_pynacl_for_the_same_seed() {
        // python -c "from tests.signing_keys import sign_for_tests; print(sign_for_tests(b'a  b\n'))"
        assert_eq!(
            String::from_utf8(sign(b"a  b\n")).unwrap(),
            "a  b\ned25519:HrTbIK57xVurjFYi/OrM3RB2lhiU13cMkZBud1/AAydlZBMLwSaFsbGr/0D7M2iorldeWzKHMb8oEQThTd3LDw==\n"
        );
    }

    #[test]
    fn only_the_signed_part_counts() {
        let signed = sign(b"#portablefix-version:1.24.0\nabc  Modules/x\n");
        assert_eq!(verified_body(&signed, &keys()), Some(&b"#portablefix-version:1.24.0\nabc  Modules/x\n"[..]));
        // Trailing blank lines after the signature are fine, CRLF too.
        let mut crlf = signed.clone();
        crlf.truncate(crlf.len() - 1);
        crlf.extend_from_slice(b"\r\n\r\n");
        assert!(verified_body(&crlf, &keys()).is_some());
        // Anything appended after the signature line breaks it.
        let mut appended = signed.clone();
        appended.extend_from_slice(b"def  Modules/evil\n");
        assert_eq!(verified_body(&appended, &keys()), None);
        // A changed body, another key, a broken or missing signature.
        let mut changed = signed.clone();
        changed[0] = b'$';
        assert_eq!(verified_body(&changed, &keys()), None);
        assert_eq!(verified_body(&signed, &release_keys()), None);
        assert_eq!(verified_body(b"abc  x\ned25519:!!!\n", &keys()), None);
        assert_eq!(verified_body(b"abc  x\ned25519:AAAA\n", &keys()), None);
        assert_eq!(verified_body(b"abc  x\n", &keys()), None);
        assert_eq!(verified_body(b"", &keys()), None);
    }

    #[test]
    fn manifest_parsing_matches_python() {
        let h = parse_sha256sums_text(
            "#portablefix-version:1.2\n ABC  Modules/a b.yaml \r\nlonely\n\ndef\tVendor/x\n  # a comment\nAAA  Modules/a b.yaml\n",
        );
        assert_eq!(h.get("Modules/a b.yaml"), Some("aaa"));
        assert_eq!(h.get("Vendor/x"), Some("def"));
        assert_eq!(h.iter().count(), 2);
        assert_eq!(parse_manifest_version("x\n  #portablefix-version:1.24.0 \n"), Some("1.24.0".into()));
        assert_eq!(parse_manifest_version("#portablefix-version:\n"), None);
    }

    fn tree(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("pfx-integrity-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        for (rel, data) in [("Modules/m01/actions.yaml", "a"), ("Modules/m02/actions.yaml", "b"), ("Vendor/v.dll", "c")]
        {
            let path = dir.join(rel);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, data).unwrap();
        }
        std::fs::create_dir_all(dir.join("Data")).unwrap();
        let lines: String = ["Modules/m01/actions.yaml", "Modules/m02/actions.yaml", "Vendor/v.dll"]
            .iter()
            .map(|rel| format!("{}  {rel}\n", sha256_file(&dir.join(rel)).unwrap()))
            .collect();
        std::fs::write(dir.join(MANIFEST), sign_manifest(&lines)).unwrap();
        dir
    }

    #[test]
    fn integrity_check_blocks_what_changed() {
        let dir = tree("check");
        assert!(check_integrity(&dir, &TARGET_DIRS, true, &keys()).is_empty());
        assert!(blocked_module_dirs(&dir, &keys()).is_empty());
        std::fs::write(dir.join("Modules/m02/actions.yaml"), "changed").unwrap();
        std::fs::write(dir.join("Modules/m01/extra.ps1"), "planted").unwrap();
        let mut found = check_integrity(&dir, &TARGET_DIRS, true, &keys());
        found.sort();
        assert_eq!(found, ["Modules/m01/extra.ps1", "Modules/m02/actions.yaml"]);
        assert_eq!(blocked_module_dirs(&dir, &keys()), HashSet::from(["m01".into(), "m02".into()]));
        // A shared file off blocks every module; so does an untrusted manifest.
        std::fs::remove_file(dir.join("Vendor/v.dll")).unwrap();
        assert_eq!(blocked_module_dirs(&dir, &keys()), HashSet::from([ALL_MODULES.into()]));
        assert_eq!(check_integrity(&dir, &TARGET_DIRS, true, &release_keys()), [MANIFEST]);
        assert!(signed_hashes(&dir, &release_keys()).iter().next().is_none());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_manifest_of_another_version_or_none_loads_nothing() {
        use crate::catalog::{load_catalog, load_catalog_elevated};
        let dir = tree("version");
        let yaml = "module_id: m01\nactions: []\n";
        std::fs::write(dir.join("Modules/m01/actions.yaml"), yaml).unwrap();
        let lines: String = ["Modules/m01/actions.yaml", "Modules/m02/actions.yaml", "Vendor/v.dll"]
            .iter()
            .map(|rel| format!("{}  {rel}\n", sha256_file(&dir.join(rel)).unwrap()))
            .collect();
        let loaded = || {
            let allowed = load_catalog_elevated(&dir, true, &keys()).0.len();
            assert_eq!(load_catalog(&dir, true, &keys()).0.len(), allowed);
            assert_eq!(load_catalog_elevated(&dir, false, &keys()).0.len(), allowed);
            allowed
        };
        std::fs::write(dir.join(MANIFEST), sign_manifest(&lines)).unwrap();
        assert_eq!(loaded(), 1);
        let refused = || {
            assert_eq!(loaded(), 0);
            assert_eq!(check_integrity(&dir, &TARGET_DIRS, true, &keys()), [MANIFEST]);
            assert!(signed_hashes(&dir, &keys()).iter().next().is_none());
            assert!(verified_scanners_copy(&dir, &keys(), &dir).is_err());
        };
        for version in ["1.0.0", "999.0", "x", ""] {
            let body = format!("{MANIFEST_VERSION_PREFIX}{version}\n{lines}");
            std::fs::write(dir.join(MANIFEST), sign(body.as_bytes())).unwrap();
            refused();
        }
        // Right version, no signature; then nothing that can be read.
        let unsigned = format!("{MANIFEST_VERSION_PREFIX}{}\n{lines}", crate::app_version());
        std::fs::write(dir.join(MANIFEST), unsigned).unwrap();
        refused();
        std::fs::remove_file(dir.join(MANIFEST)).unwrap();
        refused();
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn an_empty_or_foreign_signed_manifest_is_not_ok() {
        let dir = tree("undersized");
        assert!(undersized(&dir, &keys()).is_empty());
        // Review M6 (was Suspected): a validly signed file of another kind -
        // the zip's `<hex>  PortableFix-Portable.zip` - used as SHA256SUMS.
        let foreign = format!("{}  PortableFix-Portable.zip\n", "ab".repeat(32));
        std::fs::write(dir.join(MANIFEST), sign_manifest(&foreign)).unwrap();
        assert!(!check_integrity(&dir, &TARGET_DIRS, true, &keys()).is_empty(), "fails closed: files not listed");
        assert_eq!(blocked_module_dirs(&dir, &keys()), HashSet::from([ALL_MODULES.into()]));
        assert_eq!(undersized(&dir, &keys()).len(), 1);
        // The vacuous case: the folders gone, the foreign manifest still "matches".
        std::fs::remove_dir_all(dir.join("Modules")).unwrap();
        std::fs::remove_dir_all(dir.join("Vendor")).unwrap();
        assert!(check_integrity(&dir, &TARGET_DIRS, true, &keys()).is_empty(), "what verify used to call ok");
        assert_eq!(undersized(&dir, &keys()).len(), 2);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_scanners_copy_holds_the_verified_bytes() {
        let base = tree("scanners");
        let rel = crate::plan::SCANNERS_LIB_REL;
        std::fs::create_dir_all(base.join(rel).parent().unwrap()).unwrap();
        std::fs::write(base.join(rel), b"function Invoke-Scan {}").unwrap();
        let body = format!("{}  {rel}\n", sha256_hex(b"function Invoke-Scan {}"));
        std::fs::write(base.join(MANIFEST), sign_manifest(&body)).unwrap();
        let out = base.join("out");
        std::fs::create_dir_all(&out).unwrap();
        let copy = verified_scanners_copy(&base, &keys(), &out).unwrap();
        assert_eq!(std::fs::read(&copy).unwrap(), b"function Invoke-Scan {}");
        std::fs::write(base.join(rel), b"evil").unwrap();
        assert!(verified_scanners_copy(&base, &keys(), &out).unwrap_err().contains("does not match"));
        assert!(verified_scanners_copy(&base, &[[7; 32]], &out).is_err(), "unsigned for this key");
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn verified_load_parses_the_bytes_it_hashed() {
        use crate::catalog::{load_all_modules, LoadPolicy};
        let dir = tree("load");
        let yaml = "module_id: m01\nactions: []\n";
        std::fs::write(dir.join("Modules/m01/actions.yaml"), yaml).unwrap();
        let mut hashes = signed_hashes(&dir, &keys());
        hashes.insert("Modules/m01/actions.yaml".into(), sha256_hex(yaml.as_bytes()));
        let policy = LoadPolicy { verified: Some((dir.clone(), hashes)), ..Default::default() };
        let (modules, errors) = load_all_modules(&dir.join("Modules"), None, &policy);
        assert_eq!(modules.len(), 1, "{errors:?}");
        // m02 still holds "b", which matches but is not valid YAML for a module.
        assert_eq!(errors.len(), 1);
        std::fs::write(dir.join("Modules/m01/actions.yaml"), "module_id: m01\nactions: [x]\n").unwrap();
        let (modules, errors) = load_all_modules(&dir.join("Modules"), None, &policy);
        assert!(modules.is_empty());
        assert!(errors[0].contains("changed after the integrity check"), "{errors:?}");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}

//! `portablefix/branding.py`: the technician's own company, contact and logo in
//! the report.

use base64::alphabet::STANDARD;
use base64::engine::{DecodePaddingMode, Engine, GeneralPurpose, GeneralPurposeConfig};
use pfx_core::pystr;
use pfx_core::value::Value;
use std::io::Read;
use std::path::Path;

pub const MAX_LOGO_BYTES: usize = 256 * 1024;
pub const MAX_COMPANY_LENGTH: usize = 120;
pub const MAX_COMPANY_ID_LENGTH: usize = 40;
pub const MAX_CONTACT_LENGTH: usize = 300;

/// `base64.b64decode(value, validate=True)`: padding is required, unused bits
/// in the last character are ignored.
const PY_BASE64: GeneralPurpose = GeneralPurpose::new(
    &STANDARD,
    GeneralPurposeConfig::new()
        .with_decode_padding_mode(DecodePaddingMode::RequireCanonical)
        .with_decode_allow_trailing_bits(true),
);

/// `LogoError`: why a picked file is no logo.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LogoError {
    TooLarge,
    NotImage,
    Unreadable,
}

impl LogoError {
    /// The end of its text's key, `branding_logo_<code>`.
    pub fn code(self) -> &'static str {
        match self {
            LogoError::TooLarge => "too_large",
            LogoError::NotImage => "not_image",
            LogoError::Unreadable => "unreadable",
        }
    }
}

/// `logo_mime`: by the first bytes, not by the file's name.
fn logo_mime(data: &[u8]) -> Option<&'static str> {
    if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some("image/png")
    } else if data.starts_with(b"\xff\xd8\xff") {
        Some("image/jpeg")
    } else {
        None
    }
}

/// `load_logo_file`: a picked file as the base64 text of the settings. Never
/// reads more than a logo may have.
pub fn load_logo_file(path: &Path) -> Result<String, LogoError> {
    let mut data = Vec::new();
    std::fs::File::open(path)
        .and_then(|file| file.take(MAX_LOGO_BYTES as u64 + 1).read_to_end(&mut data))
        .map_err(|_| LogoError::Unreadable)?;
    if data.len() > MAX_LOGO_BYTES {
        return Err(LogoError::TooLarge);
    }
    logo_mime(&data).ok_or(LogoError::NotImage)?;
    Ok(PY_BASE64.encode(&data))
}

/// `decode_logo`: (mime type, base64) of a stored logo, None when it is
/// missing or not a PNG/JPEG within the limit.
pub fn decode_logo(value: Option<&Value>) -> Option<(&'static str, String)> {
    let text = value?.as_str()?;
    if text.len() > MAX_LOGO_BYTES.div_ceil(3) * 4 {
        return None;
    }
    let data = PY_BASE64.decode(text).ok()?;
    let mime = logo_mime(&data)?;
    // Encoded again, so what goes into the page is exactly base64.
    (data.len() <= MAX_LOGO_BYTES).then(|| (mime, PY_BASE64.encode(&data)))
}

/// `clean_text`: a string, trimmed and cut to `limit` characters; else "".
pub fn clean_text(value: Option<&Value>, limit: usize) -> String {
    value.and_then(Value::as_str).map_or_else(String::new, |s| pystr::strip(s).chars().take(limit).collect())
}

/// `clean_branding`: the report's branding, only what is set.
pub fn clean_branding(raw: &Value) -> Value {
    let mut cleaned = Vec::new();
    for (key, limit) in
        [("company", MAX_COMPANY_LENGTH), ("company_id", MAX_COMPANY_ID_LENGTH), ("contact", MAX_CONTACT_LENGTH)]
    {
        let text = clean_text(raw.get(key), limit);
        if !text.is_empty() {
            cleaned.push((key, text));
        }
    }
    if let Some((mime, logo)) = decode_logo(raw.get("logo")) {
        cleaned.extend([("logo_mime", mime.to_owned()), ("logo", logo)]);
    }
    Value::Map(cleaned.into_iter().map(|(key, text)| (Value::Str(key.into()), Value::Str(text))).collect())
}

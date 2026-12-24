//! The checks of `branding.py` that the settings need; the report's part of
//! that module comes with the report data (P1.8).

use base64::alphabet::STANDARD;
use base64::engine::{DecodePaddingMode, Engine, GeneralPurpose, GeneralPurposeConfig};
use pfx_core::pystr;
use pfx_core::value::Value;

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

/// `decode_logo`: (mime type, base64) of a stored logo, None when it is
/// missing or not a PNG/JPEG within the limit.
pub fn decode_logo(value: Option<&Value>) -> Option<(&'static str, String)> {
    let text = value?.as_str()?;
    if text.len() > MAX_LOGO_BYTES.div_ceil(3) * 4 {
        return None;
    }
    let data = PY_BASE64.decode(text).ok()?;
    let mime = if data.starts_with(b"\x89PNG\r\n\x1a\n") {
        "image/png"
    } else if data.starts_with(b"\xff\xd8\xff") {
        "image/jpeg"
    } else {
        return None;
    };
    // Encoded again, so what goes into the page is exactly base64.
    (data.len() <= MAX_LOGO_BYTES).then(|| (mime, PY_BASE64.encode(&data)))
}

/// `clean_text`: a string, trimmed and cut to `limit` characters; else "".
pub fn clean_text(value: Option<&Value>, limit: usize) -> String {
    value.and_then(Value::as_str).map_or_else(String::new, |s| pystr::strip(s).chars().take(limit).collect())
}

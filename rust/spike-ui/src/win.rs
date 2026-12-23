//! What Slint 1.19.1 does not give: High Contrast colours, the Windows text size, light or dark.
use windows_sys::Win32::Graphics::Gdi::*;
use windows_sys::Win32::System::Registry::*;
use windows_sys::Win32::UI::Accessibility::{HCF_HIGHCONTRASTON, HIGHCONTRASTW};
use windows_sys::Win32::UI::WindowsAndMessaging::{SystemParametersInfoW, SPI_GETHIGHCONTRAST};

pub fn high_contrast() -> bool {
    let mut hc: HIGHCONTRASTW = unsafe { std::mem::zeroed() };
    hc.cbSize = size_of::<HIGHCONTRASTW>() as u32;
    // SAFETY: hc is a valid HIGHCONTRASTW with cbSize set.
    let ok = unsafe { SystemParametersInfoW(SPI_GETHIGHCONTRAST, hc.cbSize, (&raw mut hc).cast(), 0) };
    ok != 0 && hc.dwFlags & HCF_HIGHCONTRASTON != 0
}

pub fn sys(index: SYS_COLOR_INDEX) -> slint::Color {
    // SAFETY: no pointers involved.
    let c = unsafe { GetSysColor(index) };
    slint::Color::from_rgb_u8(c as u8, (c >> 8) as u8, (c >> 16) as u8)
}

fn hkcu_dword(key: &str, name: &str) -> Option<u32> {
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let (key, name, mut value, mut size) = (wide(key), wide(name), 0u32, 4u32);
    // SAFETY: both strings end in NUL; value and size describe the same 4 bytes.
    let rc = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            key.as_ptr(),
            name.as_ptr(),
            RRF_RT_REG_DWORD,
            std::ptr::null_mut(),
            (&raw mut value).cast(),
            &mut size,
        )
    };
    (rc == 0).then_some(value)
}

pub fn dark() -> bool {
    hkcu_dword("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", "AppsUseLightTheme") == Some(0)
}

/// Settings > Accessibility > Text size, 1.0 to 2.25.
pub fn text_scale() -> f32 {
    hkcu_dword("Software\\Microsoft\\Accessibility", "TextScaleFactor").unwrap_or(100).clamp(100, 225) as f32 / 100.0
}

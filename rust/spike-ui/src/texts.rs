//! key, Slovak, English. Existing keys carry the wording of portablefix/i18n.py.
pub const TEXTS: &[(&str, &str, &str)] = &[
    ("category_diagnostics", "Diagnostika", "Diagnostics"),
    ("category_cleanup", "Čistenie", "Cleanup"),
    ("category_repair", "Oprava systému", "System repair"),
    ("category_security", "Zabezpečenie", "Security"),
    ("category_antivirus", "Antivírus", "Antivirus"),
    ("category_driver_updates", "Aktualizácia ovládačov", "Driver updates"),
    ("category_winget", "Winget aktualizácie", "Winget updates"),
    ("category_uninstaller", "Odinštalovanie programov", "Uninstall programs"),
    ("category_dashboard", "Prehľad", "Dashboard"),
    ("category_hardware", "Testy hardvéru", "Hardware tests"),
    ("risk_all", "Každé riziko", "Any risk"),
    ("risk_0", "Bezpečné", "Safe"),
    ("risk_1", "Mení nastavenia", "Changes settings"),
    ("risk_2", "Nevratné", "Irreversible"),
    ("risk_3", "Vyžaduje reštart", "Needs restart"),
    ("tab_actions", "Akcie", "Actions"),
    ("tab_updates", "Aktualizácie programov", "Program updates"),
    ("tab_console", "Výstup", "Output"),
    ("tab_about", "O programe", "About"),
    ("a11y_actions", "Zoznam akcií", "Action list"),
    ("search_actions", "Hľadať akciu...", "Search actions..."),
    ("winget_search_placeholder", "Hľadať program...", "Search programs..."),
    ("a11y_winget_list", "Zoznam dostupných aktualizácií", "Available updates"),
    ("a11y_console", "Výstup akcií", "Action output"),
    ("shown", "Zobrazené", "Shown"),
    ("selected", "Vybrané", "Selected"),
    ("col_name", "Názov", "Name"),
    ("col_current", "Nainštalovaná", "Installed"),
    ("col_new", "Dostupná", "Available"),
    ("col_source", "Zdroj", "Source"),
    ("sort_by", "Zoradiť podľa", "Sort by"),
    ("console_text", "Jeden text", "One text"),
    ("console_list", "Zoznam riadkov", "List of lines"),
    ("console_fill", "Vypísať 20 000 riadkov", "Print 20,000 lines"),
    ("console_progress", "Priebeh (\\r)", "Progress (\\r)"),
    ("console_copy", "Kopírovať označené", "Copy selection"),
    ("copied", "Skopírované", "Copied"),
    ("theme_0", "Podľa systému", "Follow system"),
    ("theme_1", "Svetlý", "Light"),
    ("theme_2", "Tmavý", "Dark"),
    ("theme_label", "Vzhľad", "Appearance"),
    ("lang_switch", "English", "Slovenčina"),
    (
        "about_text",
        "Skúšobné okno P0.2 – nie je to vydaná verzia. Nič nespúšťa ani nemení.",
        "P0.2 test window - not a release. It runs nothing and changes nothing.",
    ),
];

pub fn tr(lang: i32, key: &str) -> &'static str {
    match TEXTS.iter().find(|t| t.0 == key) {
        Some(t) if lang == 0 => t.1,
        Some(t) => t.2,
        None => "??",
    }
}

#[test]
fn every_key_the_window_uses_has_both_texts() {
    let ui = include_str!("../ui/app.slint");
    let keys: Vec<_> = ui.split("Tr.s(\"").skip(1).map(|r| r.split('"').next().unwrap()).collect();
    assert!(keys.len() > 15);
    for k in keys {
        assert!(
            TEXTS
                .iter()
                .any(|t| (t.0 == k || k.ends_with('_') && t.0.starts_with(k)) && !t.1.is_empty() && !t.2.is_empty()),
            "{k}"
        );
    }
}

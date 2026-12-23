"""Research G27: offline symptom -> preset suggestions (portablefix/symptoms.py)."""

from pathlib import Path

import pytest
import yaml

from portablefix import symptoms
from portablefix.models import ActionDef, RiskLevel
from portablefix.module_engine import load_all_modules

MODULES_DIR = Path(__file__).resolve().parent.parent / "Modules"
SYMPTOMS_PATH = MODULES_DIR / symptoms.SYMPTOMS_FILE


@pytest.fixture(scope="module")
def catalog() -> dict[str, ActionDef]:
    modules, errors = load_all_modules(MODULES_DIR)
    assert errors == []
    return {a.id: a for m in modules for a in m.actions}


@pytest.fixture(scope="module")
def table(catalog):
    loaded, errors = symptoms.load(SYMPTOMS_PATH, catalog)
    assert errors == []
    return loaded


def _top(table, text):
    found = symptoms.suggest(table, text)
    return found[0].symptom.id if found else None


# --- the shipped file ---------------------------------------------------------

def test_shipped_file_loads_clean_against_the_catalog(catalog):
    table, errors = symptoms.load(SYMPTOMS_PATH, catalog)
    assert errors == []
    assert len(table.symptoms) >= 3


def test_every_shipped_diagnostic_is_safe_and_every_fix_exists(table, catalog):
    for symptom in table.symptoms:
        assert symptom.diagnostics, symptom.id
        for aid in symptom.diagnostics:
            assert catalog[aid].risk is RiskLevel.SAFE, f"{symptom.id}: {aid}"
        for aid in symptom.fixes:
            assert aid in catalog, f"{symptom.id}: {aid}"


@pytest.mark.parametrize("complaint, expected", [
    ("Outlook sa neotvára", "outlook_wont_open"),
    ("outlook sa neotvara", "outlook_wont_open"),
    ("OUTLOOK SA NEOTVÁRAJÚ", "outlook_wont_open"),
    ("nejde internet", "no_internet"),
    ("internet nefunguje", "no_internet"),
    ("pomaly sa spúšťa", "slow_startup"),
    ("počítač strašne dlho nabieha", "slow_startup"),
    ("slow boot", "slow_startup"),
    ("my email is not working", "outlook_wont_open"),
    ("wifi stále vypadáva", "wifi_drops"),
    ("počítač je strašne pomalý", "slow_pc"),
    ("sám sa reštartuje", "blue_screen"),
    ("málo miesta na disku", "disk_full"),
    ("vyskakujú reklamy", "virus_suspected"),
    ("tlačiareň netlačí", "printer_not_working"),
    ("printer won't print", "printer_not_working"),
    ("nejde mikrofón", "no_sound"),
    ("nerozpozná USB kľúč", "usb_device_not_recognized"),
    ("druhý monitor nejde", "display_problems"),
    ("excel padá", "office_apps_crash"),
    ("vyžaduje .NET Framework 3.5", "dotnet35_needed"),
    ("pýta BitLocker kľúč", "bitlocker_recovery"),
    ("zmizla mi plocha", "temp_profile"),
    ("nevidím NAS", "network_share_unreachable"),
    ("nejde vzdialená plocha", "remote_desktop_fails"),
    ("chyba certifikátu", "wrong_time_certificates"),
    ("zálohovať dáta", "backup_before_reinstall"),
    ("koniec podpory windows 10", "win10_end_of_support"),
    ("reklamy v štart menu", "start_menu_ads"),
    ("počítač sa v noci zobudí", "unwanted_wake"),
    ("laptop wakes up by itself at night", "unwanted_wake"),
    ("nejde do spánku", "wont_sleep"),
    ("battery drains while asleep", "drains_asleep"),
    ("chýba bootmgr", "wont_boot"),
    ("no bootable device", "wont_boot"),
    ("zmizli ikony", "explorer_thumbnails"),
    ("po aktualizácii nefunguje tlač", "after_update_problem"),
    ("stopped working after update", "after_update_problem"),
    ("potrebujem vzdialenú pomoc", "remote_help"),
    ("start quick assist", "remote_help"),
    ("prečo mi neponúka 26H2", "feature_update_not_offered"),
    ("some settings are managed by your organization", "managed_by_organization"),
    ("prehliadač spravuje organizácia", "browser_hijacked"),
    ("nejde mi PIN", "pin_not_working"),
    ("OneDrive nesynchronizuje", "onedrive_not_syncing"),
    ("excel nie je aktivovaný", "office_unlicensed"),
    ("windows nie je aktivovaný", "windows_not_activated"),
    ("hra vyžaduje Secure Boot", "game_wont_launch_anticheat"),
    ("Xbox app won't install games", "xbox_app_install_fails"),
    ("VCRUNTIME140_1.dll was not found", "missing_dll"),
    ("word nemôže uložiť do dokumentov", "app_blocked_from_saving"),
    ("klávesnica píše iné znaky", "keyboard_wrong_layout"),
    ("nefunguje klávesnica", "usb_device_not_recognized"),
    # A pasted error code, alone or with the text around it.
    ("0x80073712", "windows_update_fails"),
    ("chyba aktualizácie (0X800F0922)", "windows_update_fails"),
    ("Install error - 0x80070643", "windows_update_fails"),
    ("error code: 0x80073d26", "xbox_app_install_fails"),
    ("0x80090016", "pin_not_working"),
    ("WslRegisterDistribution failed with error: 0x80370102", "virtual_machine_wont_start"),
])
def test_client_complaints_find_their_symptom(table, complaint, expected):
    assert _top(table, complaint) == expected


def test_disk_failing_never_suggests_the_full_surface_scan(table, catalog):
    # chkdsk /r reads every sector of a drive that may be dying - the fixes
    # of "disk failing" are the backup and the (short, online) spot fix only.
    symptom = next(s for s in table.symptoms if s.id == "disk_failing")
    assert symptom.fixes == ("backup_user_data_external", "disk_spotfix")
    assert catalog["disk_full_scan_reboot"].stresses_disk  # the reason it is not listed


def test_printer_not_working_offers_the_gentlest_fix_first(table):
    # Review M11: the queue purge first; the full wipe (it also removes Print
    # to PDF) only after the offline ghosts, then the virtual printers back.
    symptom = next(s for s in table.symptoms if s.id == "printer_not_working")
    assert symptom.fixes == ("net_print_spooler_reset", "print_remove_offline_printers",
                             "print_reset_print_system", "print_restore_virtual_printers")


# The ten actions added by the catalog review (wave 1) and P-15's launcher.
NEW_ACTIONS = ["wu_pause_updates_7d", "wu_full_reset", "sec_local_accounts_report", "print_restore_virtual_printers",
               "boot_winre_enable", "system_protection_enable", "winget_app_installer_repair", "wake_disarm_devices",
               "wake_timers_disable", "usb_selective_suspend_disable", "quick_assist_launch"]


def test_every_action_id_in_the_raw_file_exists_and_the_new_actions_are_reachable(catalog):
    # Raw YAML, not the loaded table: check_catalog would silently drop a typo.
    raw = yaml.safe_load(SYMPTOMS_PATH.read_text(encoding="utf-8"))
    referenced = set()
    for entry in raw["symptoms"]:
        for aid in entry.get("diagnostics", []) + entry.get("fixes", []):
            assert aid in catalog, f"{entry['id']}: {aid}"
            referenced.add(aid)
    assert [aid for aid in NEW_ACTIONS if aid not in referenced] == []


def test_update_fixes_go_from_the_full_reset_to_the_offline_source(table):
    by_id = {s.id: s for s in table.symptoms}
    fixes = by_id["windows_update_fails"].fixes
    assert fixes[0] == "wu_full_reset" and "wu_reset_cache" not in fixes
    assert fixes.index("dism_restorehealth") + 1 == fixes.index("dism_restorehealth_from_source")
    assert by_id["system_files_damaged"].fixes == ("dism_restorehealth", "dism_restorehealth_from_source", "sfc_scannow")
    assert by_id["after_update_problem"].fixes == ("wu_pause_updates_7d", "wu_uninstall_last_update")


def test_shipped_file_covers_the_common_complaints(table):
    # The value of G27 is breadth - a handful of toy entries is not it.
    assert len(table.symptoms) >= 40


def test_negations_alone_do_not_link_symptoms(table):
    # "no"/"nie" used to be strong terms: "no sound" also found "no internet".
    assert [m.symptom.id for m in symptoms.suggest(table, "no sound")] == ["no_sound"]
    assert "disk_full" not in [m.symptom.id for m in symptoms.suggest(table, "windows nie je aktivovaný")]


def test_backup_data_does_not_suggest_the_clock(table):
    # "date" stemmed is "dat" - the same as "dáta"; it is not a clock synonym.
    assert "wrong_time_certificates" not in [m.symptom.id for m in symptoms.suggest(table, "zálohovať dáta")]


def test_a_generic_word_alone_matches_nothing(table):
    assert symptoms.suggest(table, "nejde") == []
    assert symptoms.suggest(table, "nefunguje to") == []


def test_empty_and_stop_word_queries_match_nothing(table):
    assert symptoms.suggest(table, "") == []
    assert symptoms.suggest(table, "   ") == []
    assert symptoms.suggest(table, "sa to je") == []


def test_matched_words_are_the_technicians_own(table):
    match = symptoms.suggest(table, "Outlook sa neotvára")[0]
    assert match.matched_words == ("Outlook", "neotvára")


# --- normalization ------------------------------------------------------------

def test_fold_removes_diacritics_and_case():
    assert symptoms.fold("Tlačiareň NEJDE, ľšťžýáíé") == "tlaciaren nejde, lstzyaie"


def test_stem_strips_one_suffix_and_keeps_three_letters():
    assert symptoms.stem("spustenie") == "spust"
    assert symptoms.stem("pomaly") == "pomal"
    assert symptoms.stem("pomala") == "pomal"  # not "pom": a long ending needs a longer rest
    assert symptoms.stem("net") == "net"


def test_words_drop_stop_words_and_join_apostrophes():
    assert [t for _, t in symptoms.words("Outlook won't open")] == ["outlook", "wont", "open"]
    assert [t for _, t in symptoms.words("počítač sa to")] == []


# --- the loader ---------------------------------------------------------------

def _entry(**overrides):
    entry = {
        "id": "printer_offline", "title_sk": "Tlačiareň", "title_en": "Printer",
        "why_sk": "Preto.", "why_en": "Because.",
        "phrases_sk": ["nejde tlačiareň"], "phrases_en": ["printer offline"],
        "diagnostics": ["safe_one"], "fixes": ["moderate_one"],
    }
    entry.update(overrides)
    return entry


def _action(aid, risk):
    return ActionDef(id=aid, label_sk=aid, label_en=aid, risk=risk, command="Write-Output x")


FAKE_CATALOG = {
    "safe_one": _action("safe_one", RiskLevel.SAFE),
    "moderate_one": _action("moderate_one", RiskLevel.MODERATE),
}


def test_a_non_safe_diagnostic_is_dropped_with_an_error():
    table, errors = symptoms.parse({"symptoms": [_entry(diagnostics=["moderate_one", "safe_one"])]})
    assert errors == []
    errors = symptoms.check_catalog(table, FAKE_CATALOG)
    assert any("moderate_one" in e and "not SAFE" in e for e in errors)
    assert table.symptoms[0].diagnostics == ("safe_one",)


def test_a_symptom_without_a_usable_diagnostic_is_skipped():
    table, _ = symptoms.parse({"symptoms": [_entry(diagnostics=["moderate_one", "nope"])]})
    errors = symptoms.check_catalog(table, FAKE_CATALOG)
    assert table.symptoms == []
    assert any("unknown diagnostic 'nope'" in e for e in errors)
    assert symptoms.suggest(table, "nejde tlačiareň") == []


def test_unknown_fix_is_dropped():
    table, _ = symptoms.parse({"symptoms": [_entry(fixes=["gone", "moderate_one"])]})
    errors = symptoms.check_catalog(table, FAKE_CATALOG)
    assert errors == ["symptom 'printer_offline': unknown fix 'gone'"]
    assert table.symptoms[0].fixes == ("moderate_one",)


def test_one_malformed_symptom_does_not_hide_the_others():
    table, errors = symptoms.parse({"symptoms": [_entry(id="Bad Id"), _entry(), _entry()]})
    assert [s.id for s in table.symptoms] == ["printer_offline"]
    assert len(errors) == 2  # the bad id, the duplicate


def test_colliding_synonym_variants_are_reported():
    _, errors = symptoms.parse({
        "synonyms": {"spusta": ["spustenie"], "otvara": ["spusti"]},
        "symptoms": [_entry()],
    })
    assert any("already a variant" in e for e in errors)


def test_synonyms_apply_to_query_and_phrases():
    table, _ = symptoms.parse({
        "synonyms": {"tlaciaren": ["printer", "tlac"]},
        "weak": ["nejde"],
        "symptoms": [_entry(phrases_sk=["nejde tlačiareň"], phrases_en=[])],
    })
    assert _top(table, "printer nejde") == "printer_offline"
    assert _top(table, "tlač nejde") == "printer_offline"


def test_a_bare_yaml_boolean_word_is_reported_not_coerced():
    # `weak: [no]` loads as [False]; it must not become the word "false".
    table, errors = symptoms.parse(yaml.safe_load("weak: [no, nejde]\nsynonyms: {zvuk: [off, audio]}\nsymptoms: []"))
    assert table.weak == frozenset({"nejd"})
    assert any("weak" in e and "quote" in e for e in errors)
    assert any("synonyms.zvuk" in e for e in errors)


def test_missing_file_is_an_empty_table(tmp_path):
    table, errors = symptoms.load(tmp_path / "nope.yaml")
    assert table.symptoms == [] and errors == []


def test_broken_file_is_an_empty_table_and_an_error(tmp_path):
    path = tmp_path / "symptoms.yaml"
    path.write_text("symptoms: [unclosed", encoding="utf-8")
    table, errors = symptoms.load(path)
    assert table.symptoms == []
    assert len(errors) == 1


def test_symptoms_file_is_not_mistaken_for_a_module():
    # Modules/*/actions.yaml is the module glob; the top-level file is not one.
    modules, errors = load_all_modules(MODULES_DIR)
    assert errors == []
    assert all(m.module_id != "symptoms" for m in modules)


# --- the plan -----------------------------------------------------------------

def test_plan_lists_risks_and_flags_approval():
    table, _ = symptoms.parse({"symptoms": [_entry()]})
    symptoms.check_catalog(table, FAKE_CATALOG)
    result = symptoms.plan(table.symptoms[0], FAKE_CATALOG, "en")
    assert result["diagnostics"] == [{"id": "safe_one", "label": "safe_one", "risk": "SAFE"}]
    assert result["fixes"] == [{"id": "moderate_one", "label": "moderate_one", "risk": "MODERATE"}]
    assert result["needs_approval"] is True
    assert result["title"] == "Printer" and result["why"] == "Because."


def test_plan_without_fixes_needs_no_approval():
    table, _ = symptoms.parse({"symptoms": [_entry(fixes=[])]})
    symptoms.check_catalog(table, FAKE_CATALOG)
    assert symptoms.plan(table.symptoms[0], FAKE_CATALOG, "sk")["needs_approval"] is False


def test_wifi_drops_attaches_the_wifi_history_report(table, catalog):
    # N6: three days of connect/disconnect events are the evidence for "wifi
    # keeps dropping" - a SAFE report action, not a fix.
    symptom = next(s for s in table.symptoms if s.id == "wifi_drops")
    assert "net_wifi_history_report" in symptom.diagnostics
    assert catalog["net_wifi_history_report"].risk.value == "SAFE"


# --- Review 2 recipe corrections ----------------------------------------------

def _fixes(table, symptom_id):
    return list(next(s for s in table.symptoms if s.id == symptom_id).fixes)


def test_review2_recipes_put_each_fix_where_it_works(table):
    # M2-3: the pause runs before the uninstall stops the batch for a restart.
    assert _fixes(table, "after_update_problem") == ["wu_pause_updates_7d", "wu_uninstall_last_update"]
    # M2-4: one Windows Update reset, not two.
    assert "wu_reset_cache" not in _fixes(table, "windows_update_fails")
    # M2-16: wake timers do not keep a PC awake.
    assert "wake_timers_disable" not in _fixes(table, "wont_sleep")
    # M2-8: the plain-text Wi-Fi export is restored and deleted after the reset's restart.
    no_internet = _fixes(table, "no_internet")
    assert no_internet[-2:] == ["net_full_reset", "net_wifi_restore_after_reset"]


# --- wave 3 (WP5) -------------------------------------------------------------

def test_every_shipped_phrase_finds_its_own_symptom_first(table):
    wrong = [(s.id, phrase, _top(table, phrase)) for s in table.symptoms for phrase in s.phrases
             if _top(table, phrase) != s.id]
    assert wrong == []


def test_wave3_evidence_is_attached(table):
    by_id = {s.id: s for s in table.symptoms}
    for sid, aid in [("windows_update_fails", "wu_failure_code_triage"), ("windows_update_fails", "boot_esp_free_space_report"),
                     ("network_share_unreachable", "net_smb_client_block_events_report"),
                     ("overheating", "thermal_throttle_report"), ("games_low_fps", "game_settings_report"),
                     ("display_problems", "drv_gpu_tdr_report"), ("display_problems", "game_settings_report"),
                     ("outlook_wont_open", "outlook_new_vs_classic_report")]:
        assert aid in by_id[sid].diagnostics, f"{sid}: {aid}"


def test_no_symptom_selects_turning_memory_integrity_off(table, catalog):
    # It lowers security: opt-in by hand only, the low-FPS text just mentions it.
    for symptom in table.symptoms:
        assert "tune_memory_integrity_off_for_gaming" not in symptom.fixes, symptom.id
    games = next(s for s in table.symptoms if s.id == "games_low_fps")
    action = catalog["tune_memory_integrity_off_for_gaming"]
    assert action.label_sk in games.why_sk and action.label_en in games.why_en


def test_no_symptom_selects_the_secure_boot_certificate_task(table, catalog):
    # The restart after the certificate change can ask for the BitLocker key
    # again and nothing takes firmware certificates back: by hand only.
    for symptom in table.symptoms:
        assert "boot_secureboot_ca2023_task_repair" not in symptom.fixes, symptom.id
    bitlocker = next(s for s in table.symptoms if s.id == "bitlocker_recovery")
    action = catalog["boot_secureboot_ca2023_task_repair"]
    assert action.label_sk in bitlocker.why_sk and action.label_en in bitlocker.why_en

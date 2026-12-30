from portablefix.i18n import _STRINGS, translate


def test_translate_known_key_sk():
    assert translate("app_title", "sk") == "PortableFix"


def test_translate_known_key_en_differs_from_sk():
    sk = translate("readonly_banner", "sk")
    en = translate("readonly_banner", "en")
    assert sk != en
    assert "administrator" in en.lower() or "admin" in en.lower()


def test_translate_unknown_language_falls_back_to_sk():
    assert translate("app_title", "de") == translate("app_title", "sk")


def test_translate_unknown_key_returns_key_itself():
    assert translate("no_such_key", "sk") == "no_such_key"


def test_sk_and_en_dicts_have_identical_keys():
    assert _STRINGS["sk"].keys() == _STRINGS["en"].keys()


def test_plural_follows_slovak_forms():
    from portablefix.i18n import count_noun, plural

    assert [plural(n, "a", "b", "c") for n in (0, 1, 2, 4, 5, 21)] == ["c", "a", "b", "b", "c", "c"]
    assert [count_noun("action", n, "sk") for n in (1, 3, 5)] == ["akcia", "akcie", "akcií"]
    assert [count_noun("action", n, "en") for n in (1, 3)] == ["action", "actions"]


# --- keys built at run time -------------------------------------------------
# translate() returns the key itself when it is missing, so a typo or a new
# enum value would show e.g. "health_area_foo" in the UI. Every f-string key
# family the code builds is enumerated from the same constants the code uses.

import re
from pathlib import Path


def _generated_keys():
    from portablefix import branding, intake, panel_safety, pfjson, preflight, uninstall_plan, updater, winget_updates
    from portablefix.gui import style
    from portablefix.gui.mw_dashboard import _HEALTH_STATE_ORDER
    from portablefix.models import ModuleCategory, RiskLevel

    def consts(module, prefix):
        return [v for k, v in vars(module).items() if k.startswith(prefix) and isinstance(v, str)]

    preflight_src = Path(preflight.__file__).read_text(encoding="utf-8")
    preflight_codes = set(re.findall(r'Issue\("(\w+)"', preflight_src)) | {"disk_failing", "disk_warning"}
    silent_kinds = set(consts(uninstall_plan, "KIND_")) - {
        uninstall_plan.KIND_NONE, uninstall_plan.KIND_UNSAFE, uninstall_plan.KIND_INTERACTIVE,
    }
    families = {
        "health_area_": pfjson.AREAS,
        "health_state_": [*_HEALTH_STATE_ORDER, "unchecked"],
        "preflight_": preflight_codes,
        "preflight_reboot_": consts(preflight, "REBOOT_"),
        "intake_flag_": intake.CONDITION_FLAGS,
        "intake_backup_": intake.BACKUP_CHOICES,
        "intake_password_": intake.PASSWORD_CHOICES,
        "outtake_check_": intake.OUTTAKE_CHECKS,
        "outtake_result_": intake.CHECK_RESULTS,
        "branding_logo_": consts(branding, "LOGO_"),
        "theme_": style.THEMES,
        "uninstaller_kind_": silent_kinds,
        "uninstaller_protected_": consts(panel_safety, "PROTECTED_"),
        "uninstaller_outcome_": set(consts(uninstall_plan, "OUTCOME_")) - {uninstall_plan.OUTCOME_OK},
        "update_reason_": consts(updater, "REASON_"),
        "winget_fail_": set(winget_updates._UPDATE_FAILURE_REASONS.values()),
        "risk_label_": [r.value for r in RiskLevel],
        "page_desc_": [c.value for c in ModuleCategory],
        "first_run_point_": ("mode", "risk", "undo"),
        "noun_": [f"{n}_{f}" for n in ("action", "fix", "package", "core", "problem") for f in ("one", "few", "many")],
    }
    for prefix, values in families.items():
        assert values, prefix  # an empty family would make the check vacuous
        for value in values:
            yield prefix + value


def test_every_runtime_built_key_exists_in_both_languages():
    missing = sorted({key for key in _generated_keys() for lang in ("sk", "en") if key not in _STRINGS[lang]})
    assert missing == []


def test_every_literal_key_passed_to_translate_exists():
    root = Path(__file__).resolve().parent.parent / "portablefix"
    pattern = re.compile(r"""(?:\b_t|\btranslate|\b_tn)\(\s*["']([a-z][a-z0-9_]*[a-z0-9])["']""")
    missing = sorted(
        f"{path.name}: {key}"
        for path in root.rglob("*.py")
        for key in pattern.findall(path.read_text(encoding="utf-8"))
        if key not in _STRINGS["sk"]
    )
    assert missing == []


def test_dry_run_jargon_only_where_it_is_explained_or_labels_console_lines():
    # Improvement 17: the mode is "Preview only". DRY-RUN stays on the switch,
    # in the texts that explain it and next to "[DRY-RUN]" console output.
    allowed = {
        "mode_preview", "wizard_dry_run_title", "wizard_dry_run_body", "first_run_point_mode",
        "handoff_diag_dry_run_note", "uninstaller_dry_run_notice", "winget_update_dry_run_notice",
        "winget_std_dry_run_notice",
    }
    for lang, strings in _STRINGS.items():
        assert {key for key, text in strings.items() if "DRY-RUN" in text} <= allowed, lang
        assert not [k for k, text in strings.items() if "Sťažnosť klienta" in text or "client complaint box" in text]


def test_slovak_copy_uses_formal_address():
    # Review G14: the UI addresses the technician formally ("Skontrolujte")
    # and has no "appka"/"bod obnovy".
    informal = re.compile(
        r"\b(skontroluj|skús|spusti|klikni|použi|vyber|reštartuj|stiahni|stiahneš|uvoľni|pošli|nahlás|nedávaj"
        r"|rozbaľ|ponechaj|vypni|upravuješ|nezopakuješ|nenainštaluješ|appk\w*|bod obnovy|len náhľad)\b",
        re.IGNORECASE,
    )
    found = sorted(f"{key}: {m.group(0)}" for key, text in _STRINGS["sk"].items() for m in informal.finditer(text))
    assert found == []
    assert _STRINGS["sk"]["preset_privacy_debloat"] != _STRINGS["en"]["preset_privacy_debloat"]

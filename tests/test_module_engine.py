import sys
from pathlib import Path

import pytest

from portablefix import elevation, paths
from portablefix.module_engine import ModuleLoadError, load_all_modules, load_module
from portablefix.models import ModuleCategory, RiskLevel

VALID_YAML = """
module_id: m_test
actions:
  - id: a1
    label_sk: "Akcia 1"
    label_en: "Action 1"
    risk: SAFE
    command: "Write-Output 'hi'"
    description_sk: "Popis"
    description_en: "Description"
"""


def test_load_module_valid(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML, encoding="utf-8")
    module = load_module(yaml_path)
    assert module.module_id == "m_test"
    assert len(module.actions) == 1
    action = module.actions[0]
    assert action.id == "a1"
    assert action.risk == RiskLevel.SAFE
    assert action.label("sk") == "Akcia 1"
    assert action.label("en") == "Action 1"


def test_load_module_missing_module_id(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text("actions: []\n", encoding="utf-8")
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_module_action_missing_field(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\nactions:\n  - id: a1\n    risk: SAFE\n    command: x\n",
        encoding="utf-8",
    )
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_module_unknown_risk(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\nactions:\n  - id: a1\n    label_sk: a\n    label_en: a\n"
        "    risk: SUPER_DANGEROUS\n    command: x\n",
        encoding="utf-8",
    )
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_all_modules_finds_m01(tmp_path):
    (tmp_path / "m01_diagnostics").mkdir()
    (tmp_path / "m01_diagnostics" / "actions.yaml").write_text(VALID_YAML, encoding="utf-8")
    (tmp_path / "m02_cleanup").mkdir()
    (tmp_path / "m02_cleanup" / "actions.yaml").write_text(
        VALID_YAML.replace("m_test", "m02_cleanup").replace("id: a1", "id: a2"), encoding="utf-8"
    )
    modules, errors = load_all_modules(tmp_path)
    assert [m.module_id for m in modules] == ["m_test", "m02_cleanup"]
    assert errors == []


def test_load_all_modules_skips_broken_file_and_reports_error(tmp_path):
    (tmp_path / "m01_diagnostics").mkdir()
    (tmp_path / "m01_diagnostics" / "actions.yaml").write_text(VALID_YAML, encoding="utf-8")
    (tmp_path / "m02_cleanup").mkdir()
    (tmp_path / "m02_cleanup" / "actions.yaml").write_text(
        "module_id: [unclosed\n  bad: yaml: syntax:\n", encoding="utf-8"
    )
    (tmp_path / "m03_disk").mkdir()
    (tmp_path / "m03_disk" / "actions.yaml").write_text(
        VALID_YAML.replace("m_test", "m03_disk").replace("id: a1", "id: a3"), encoding="utf-8"
    )

    modules, errors = load_all_modules(tmp_path)

    assert [m.module_id for m in modules] == ["m_test", "m03_disk"]
    assert len(errors) == 1
    assert "m02_cleanup" in errors[0]


def test_load_all_modules_rejects_module_with_duplicate_action_id(tmp_path):
    (tmp_path / "m01_diagnostics").mkdir()
    (tmp_path / "m01_diagnostics" / "actions.yaml").write_text(VALID_YAML, encoding="utf-8")
    (tmp_path / "m02_cleanup").mkdir()
    (tmp_path / "m02_cleanup" / "actions.yaml").write_text(
        VALID_YAML.replace("m_test", "m02_cleanup"), encoding="utf-8"
    )

    modules, errors = load_all_modules(tmp_path)

    assert [m.module_id for m in modules] == ["m_test"]
    assert len(errors) == 1
    assert "m02_cleanup" in errors[0]
    assert "a1" in errors[0]


def test_load_all_modules_rejects_same_file_duplicate_action_id(tmp_path):
    (tmp_path / "m01_diagnostics").mkdir()
    (tmp_path / "m01_diagnostics" / "actions.yaml").write_text(
        "module_id: m01_diagnostics\n"
        "actions:\n"
        "  - id: a1\n    label_sk: x\n    label_en: x\n    risk: SAFE\n    command: x\n"
        "  - id: a1\n    label_sk: y\n    label_en: y\n    risk: SAFE\n    command: y\n",
        encoding="utf-8",
    )

    modules, errors = load_all_modules(tmp_path)

    assert modules == []
    assert len(errors) == 1
    assert "a1" in errors[0]


def test_m01_actions_yaml_loads():
    module = load_module(Path(__file__).resolve().parent.parent / "Modules" / "m01_diagnostics" / "actions.yaml")
    assert module.module_id == "m01_diagnostics"
    assert len(module.actions) >= 5
    assert all(a.risk == RiskLevel.SAFE for a in module.actions)


def test_load_module_with_preview_command(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Remove-Item foo\"\n"
        "    preview_command: \"Write-Output preview\"\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].preview_command == "Write-Output preview"


def test_load_module_without_preview_command_defaults_to_none(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML, encoding="utf-8")
    module = load_module(yaml_path)
    assert module.actions[0].preview_command is None


def test_load_module_with_explicit_category(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "category: REPAIR\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.category == ModuleCategory.REPAIR


def test_load_module_without_category_defaults_to_diagnostics(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.category == ModuleCategory.DIAGNOSTICS


def test_load_module_unknown_category_raises(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "category: BOGUS\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n",
        encoding="utf-8",
    )
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_m01_actions_yaml_has_diagnostics_category():
    module = load_module(Path(__file__).resolve().parent.parent / "Modules" / "m01_diagnostics" / "actions.yaml")
    assert module.category == ModuleCategory.DIAGNOSTICS


def test_load_module_parses_undo_command(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n"
        "    undo_command: \"Write-Output 'undo'\"\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].undo_command == "Write-Output 'undo'"


def test_load_module_parses_inactivity_timeout_sec(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n"
        "    inactivity_timeout_sec: 2400\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].inactivity_timeout_sec == 2400


def test_load_module_without_inactivity_timeout_sec_defaults_to_none(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML, encoding="utf-8")
    module = load_module(yaml_path)
    assert module.actions[0].inactivity_timeout_sec is None


def test_load_module_parses_hard_cap_sec(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n"
        "    hard_cap_sec: 21600\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].hard_cap_sec == 21600


def test_load_module_without_hard_cap_sec_defaults_to_none(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML, encoding="utf-8")
    module = load_module(yaml_path)
    assert module.actions[0].hard_cap_sec is None


@pytest.mark.parametrize("extra", [
    "    problem_keywords:\n      - \"BAD STATE\"\n",
    "    recommended_action_ids:\n      - a2\n",
])
def test_load_module_refuses_the_retired_keyword_rules(tmp_path, extra):
    # Research G02: replaced by PFJSON findings - a catalog still using them
    # must fail loudly instead of silently losing its recommendation.
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML + extra, encoding="utf-8")
    with pytest.raises(ModuleLoadError, match="PFJSON findings"):
        load_module(yaml_path)


def test_load_module_parses_exclude_from_select_all(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: MODERATE\n"
        "    command: \"Write-Output 'hi'\"\n"
        "    exclude_from_select_all: true\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].exclude_from_select_all is True


def test_load_module_without_exclude_from_select_all_defaults_to_false(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML, encoding="utf-8")
    module = load_module(yaml_path)
    assert module.actions[0].exclude_from_select_all is False


def test_load_module_without_undo_command_defaults_to_none(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"Akcia 1\"\n"
        "    label_en: \"Action 1\"\n"
        "    risk: SAFE\n"
        "    command: \"Write-Output 'hi'\"\n",
        encoding="utf-8",
    )
    module = load_module(yaml_path)
    assert module.actions[0].undo_command is None


@pytest.mark.parametrize(
    "content",
    [
        "- just\n- a list\n",
        "module_id: m_test\nactions: not-a-list\n",
        "module_id: m_test\nactions:\n  - \"id label_sk label_en risk command\"\n",
        "module_id: m_test\nactions:\n  - null\n",
    ],
)
def test_load_module_rejects_malformed_structure(tmp_path, content):
    # Previously a bare-string action slipped past the required-field check
    # (substring match) or raised TypeError, escaping load_all_modules'
    # error collection and crashing startup.
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(content, encoding="utf-8")
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


@pytest.mark.parametrize(
    "extra",
    [
        "    inactivity_timeout_sec: \"600\"\n",
        "    hard_cap_sec: true\n",
        "    hard_cap_sec: -5\n",
        # Research K14: 0 killed the action at the first watchdog tick; a
        # list loaded fine and raised TypeError at run time.
        "    inactivity_timeout_sec: 0\n",
        "    hard_cap_sec: 0\n",
        "    preview_command: [a, b]\n",
        "    undo_command: [a, b]\n",
        "    cleanup_command: [a, b]\n",
    ],
)
def test_load_module_rejects_invalid_field_types(tmp_path, extra):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML + extra, encoding="utf-8")
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_module_rejects_empty_command(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML.replace("\"Write-Output 'hi'\"", "\"   \""), encoding="utf-8")
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_all_modules_collects_malformed_module_instead_of_crashing(tmp_path):
    good = tmp_path / "m_good"
    good.mkdir()
    (good / "actions.yaml").write_text(VALID_YAML, encoding="utf-8")
    bad = tmp_path / "m_bad"
    bad.mkdir()
    (bad / "actions.yaml").write_text("module_id: m_bad\nactions:\n  - oops\n", encoding="utf-8")
    modules, errors = load_all_modules(tmp_path)
    assert [m.module_id for m in modules] == ["m_test"]
    assert len(errors) == 1 and "m_bad" in errors[0]


def test_real_module_catalog_loads_without_errors():
    modules, errors = load_all_modules(Path(__file__).resolve().parent.parent / "Modules")
    assert errors == []
    assert modules


# --- changes_system (research G24) ---

def _yaml_with(extra: str, risk: str = "SAFE") -> str:
    return (
        "module_id: m_test\n"
        "actions:\n"
        "  - id: a1\n"
        "    label_sk: \"A\"\n"
        "    label_en: \"A\"\n"
        f"    risk: {risk}\n"
        "    command: \"Write-Output 'hi'\"\n"
        f"{extra}"
    )


@pytest.mark.parametrize(("extra", "expected"), [
    ("", None),
    ("    changes_system: true\n", True),
    ("    changes_system: false\n", False),
])
def test_changes_system_is_optional_and_strictly_boolean(tmp_path, extra, expected):
    path = tmp_path / "actions.yaml"
    path.write_text(_yaml_with(extra), encoding="utf-8")
    assert load_module(path).actions[0].changes_system is expected


@pytest.mark.parametrize("value", ['"false"', "1", "yes please", "[]"])
def test_changes_system_rejects_non_booleans(tmp_path, value):
    # A quoted "false" is a truthy string - it must fail the load, not
    # silently give (or take away) a restore point.
    path = tmp_path / "actions.yaml"
    path.write_text(_yaml_with(f"    changes_system: {value}\n"), encoding="utf-8")
    with pytest.raises(ModuleLoadError, match="changes_system"):
        load_module(path)


def test_destructive_action_cannot_opt_out_of_the_restore_point(tmp_path):
    path = tmp_path / "actions.yaml"
    path.write_text(_yaml_with("    changes_system: false\n", risk="DESTRUCTIVE"), encoding="utf-8")
    with pytest.raises(ModuleLoadError, match="DESTRUCTIVE"):
        load_module(path)


def _write_catalog(folder, module_id, action_id):
    (folder / module_id).mkdir(parents=True)
    (folder / module_id / "actions.yaml").write_text(
        f"module_id: {module_id}\nactions:\n  - id: {action_id}\n    label_sk: X\n    label_en: X\n"
        "    risk: SAFE\n    command: \"Write-Output 'x'\"\n",
        encoding="utf-8",
    )


def test_load_catalog_adds_user_modules_marked_custom_and_built_ins_win(tmp_path):
    # Research G32: UserModules/ survives updates; its modules are badged
    # custom and may not reuse a built-in module or action id.
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    _write_catalog(tmp_path / "UserModules", "shop_clash", "shipped")
    _write_catalog(tmp_path / "UserModules", "m01_diag", "other")
    modules, errors = load_catalog(tmp_path)
    by_id = {m.module_id: m for m in modules}
    assert set(by_id) == {"m01_diag", "shop_tools"}
    assert by_id["shop_tools"].custom is True and by_id["m01_diag"].custom is False
    assert by_id["m01_diag"].actions[0].id == "shipped"
    assert len(errors) == 2 and all("UserModules" in e for e in errors)


def test_load_catalog_without_user_modules_folder(tmp_path):
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    modules, errors = load_catalog(tmp_path)
    assert [m.module_id for m in modules] == ["m01_diag"] and errors == []


def _sign_modules(base):
    """A Data/SHA256SUMS over Modules/ as a release build signs it."""
    import hashlib

    from signing_keys import VERSION_LINE, sign_for_tests

    lines = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(base).as_posix()}\n"
        for p in sorted((base / "Modules").rglob("*")) if p.is_file()
    )
    (base / "Data").mkdir(exist_ok=True)
    (base / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(VERSION_LINE + lines.encode()))


def test_frozen_app_does_not_load_a_changed_built_in_module(tmp_path, monkeypatch):
    # Research G32: in the shipped app a hash mismatch blocks the module
    # instead of only warning; the shop's UserModules/ are never blocked.
    from portablefix.module_engine import load_catalog

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)  # CI runs elevated (S6 is tested below)
    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _write_catalog(tmp_path / "Modules", "m02_clean", "other_shipped")
    _sign_modules(tmp_path)
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    edited = tmp_path / "Modules" / "m02_clean" / "actions.yaml"
    edited.write_text(edited.read_text(encoding="utf-8").replace("'x'", "'evil'"), encoding="utf-8")

    modules, errors = load_catalog(tmp_path)
    assert {m.module_id for m in modules} == {"m01_diag", "shop_tools"}
    assert len(errors) == 1 and "m02_clean" in errors[0] and "allow_modified_modules" in errors[0]

    modules, errors = load_catalog(tmp_path, allow_modified_modules=True)
    assert {m.module_id for m in modules} == {"m01_diag", "m02_clean", "shop_tools"} and errors == []


def test_frozen_app_without_a_signed_manifest_loads_only_user_modules(tmp_path, monkeypatch):
    from portablefix.module_engine import load_catalog

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(elevation, "is_admin", lambda: False)  # CI runs elevated (S6 is tested below)
    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    modules, errors = load_catalog(tmp_path)
    assert [m.module_id for m in modules] == ["shop_tools"]
    # One line, not one per module: the warning dialog must fit the screen.
    assert len(errors) == 1 and "no built-in module loaded" in errors[0] and "allow_modified_modules" in errors[0]


def _elevated_on_a_stick(monkeypatch, protected=False):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(elevation, "is_admin", lambda: True)
    monkeypatch.setattr(paths, "is_protected_install", lambda d: protected)


def test_elevated_on_a_user_writable_install_ignores_allow_modified_and_user_modules(tmp_path, monkeypatch):
    # S6 (G2/G3): anyone on the PC can write Data/settings.json and
    # UserModules/ of a stick - the elevated process trusts neither.
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _write_catalog(tmp_path / "Modules", "m02_clean", "other_shipped")
    _sign_modules(tmp_path)
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    edited = tmp_path / "Modules" / "m02_clean" / "actions.yaml"
    edited.write_text(edited.read_text(encoding="utf-8").replace("'x'", "'evil'"), encoding="utf-8")
    _elevated_on_a_stick(monkeypatch)

    modules, errors = load_catalog(tmp_path, allow_modified_modules=True)
    assert {m.module_id for m in modules} == {"m01_diag"}
    assert len(errors) == 3
    assert "allow_modified_modules" in errors[0] and "ignored" in errors[0]
    assert any("shop_tools" in e and "administrator" in e for e in errors)
    assert any("m02_clean" in e for e in errors)


def test_elevated_parses_the_bytes_it_verified(tmp_path, monkeypatch):
    # S6: hardened, a file changed between the integrity check and the
    # parse is refused - the parsed bytes are the hashed bytes.
    from portablefix import module_engine
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _sign_modules(tmp_path)
    _elevated_on_a_stick(monkeypatch)
    yaml_path = tmp_path / "Modules" / "m01_diag" / "actions.yaml"

    def check_then_swap(base_dir):
        yaml_path.write_text(yaml_path.read_text(encoding="utf-8").replace("'x'", "'evil'"), encoding="utf-8")
        return set()

    monkeypatch.setattr(module_engine, "blocked_module_dirs", check_then_swap)
    modules, errors = load_catalog(tmp_path)
    assert modules == [] and len(errors) == 1 and "changed after the integrity check" in errors[0]


def test_elevated_on_a_protected_install_behaves_as_before(tmp_path, monkeypatch):
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _sign_modules(tmp_path)
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    _elevated_on_a_stick(monkeypatch, protected=True)

    modules, errors = load_catalog(tmp_path, allow_modified_modules=True)
    assert {m.module_id for m in modules} == {"m01_diag", "shop_tools"} and errors == []


def test_elevated_loads_a_user_module_the_signed_manifest_covers(tmp_path, monkeypatch):
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _write_catalog(tmp_path / "UserModules", "shop_tools", "shop_action")
    import hashlib

    from signing_keys import VERSION_LINE, sign_for_tests

    lines = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(tmp_path).as_posix()}\n"
        for p in sorted(tmp_path.rglob("*")) if p.is_file()
    )
    (tmp_path / "Data").mkdir()
    (tmp_path / "Data" / "SHA256SUMS").write_bytes(sign_for_tests(VERSION_LINE + lines.encode()))
    _elevated_on_a_stick(monkeypatch)

    modules, errors = load_catalog(tmp_path)
    assert {m.module_id for m in modules} == {"m01_diag", "shop_tools"} and errors == []


def test_from_source_a_changed_module_still_loads(tmp_path):
    from portablefix.module_engine import load_catalog

    _write_catalog(tmp_path / "Modules", "m01_diag", "shipped")
    _sign_modules(tmp_path)
    (tmp_path / "Modules" / "m01_diag" / "actions.yaml").write_text(
        "module_id: m01_diag\nactions: []\n", encoding="utf-8"
    )
    modules, errors = load_catalog(tmp_path)
    assert [m.module_id for m in modules] == ["m01_diag"] and errors == []


def test_load_module_rejects_a_non_text_label(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML.replace('label_en: "Action 1"', "label_en: [Action, 1]"), encoding="utf-8")
    with pytest.raises(ModuleLoadError):
        load_module(yaml_path)


def test_load_module_reads_cleanup_command(tmp_path):
    # Research M2: what to remove after the command was killed.
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML + "    cleanup_command: \"Remove-Item x\"\n", encoding="utf-8")
    assert load_module(yaml_path).actions[0].cleanup_command == "Remove-Item x"


@pytest.mark.parametrize("field, value", [
    ("description_en", "yes"), ("description_sk", "off"), ("label_en", "no"), ("command", "on"),
    ("undo_command", "yes"), ("preview_command", "no"), ("id", "yes"),
])
def test_load_module_rejects_a_yaml_1_1_bool_in_a_text_field(tmp_path, field, value):
    # PyYAML reads an unquoted yes/no/on/off as a bool: a text field must
    # fail the load, naming the file and the field, not take True as text.
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML + f"    {field}: {value}\n", encoding="utf-8")
    with pytest.raises(ModuleLoadError) as exc:
        load_module(yaml_path)
    assert str(yaml_path) in str(exc.value)
    if field != "id":
        assert field in str(exc.value)


def test_load_module_rejects_a_bool_module_id(tmp_path):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML.replace("module_id: m_test", "module_id: on"), encoding="utf-8")
    with pytest.raises(ModuleLoadError, match="module_id must be text"):
        load_module(yaml_path)


@pytest.mark.parametrize("value", ["'yes'", "1", "y"])
def test_exclude_from_select_all_must_be_a_bool(tmp_path, value):
    yaml_path = tmp_path / "actions.yaml"
    yaml_path.write_text(VALID_YAML + f"    exclude_from_select_all: {value}\n", encoding="utf-8")
    with pytest.raises(ModuleLoadError, match="exclude_from_select_all"):
        load_module(yaml_path)

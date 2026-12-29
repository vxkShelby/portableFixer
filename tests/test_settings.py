import json
from pathlib import Path

import pytest

from portablefix.settings import Settings, load_settings, save_settings, settings_path


def test_load_settings_defaults_when_missing(tmp_path):
    settings = load_settings(tmp_path)
    assert settings == Settings(language="sk", dry_run=True)


def test_save_then_load_round_trip(tmp_path):
    save_settings(tmp_path, Settings(language="en", dry_run=False))
    loaded = load_settings(tmp_path)
    assert loaded == Settings(language="en", dry_run=False)


def test_load_settings_fills_missing_keys(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"language": "en"}), encoding="utf-8")
    loaded = load_settings(tmp_path)
    assert loaded == Settings(language="en", dry_run=True)


def test_load_settings_returns_defaults_on_corrupted_file(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe{not json at all")
    loaded = load_settings(tmp_path)
    assert loaded == Settings()


def test_load_settings_returns_defaults_on_json_python_cannot_hold(tmp_path):
    for value in ("1" * 4301, "[" * 100_000):  # ValueError, RecursionError
        _write_raw(tmp_path, '{"language": "en", "x": ' + value + "}")
        assert load_settings(tmp_path) == Settings()


def test_winget_ignored_and_auto_check_round_trip(tmp_path):
    save_settings(tmp_path, Settings(winget_ignored_ids=["Vendor.App"], winget_auto_check_minutes=30))
    loaded = load_settings(tmp_path)
    assert loaded.winget_ignored_ids == ["Vendor.App"]
    assert loaded.winget_auto_check_minutes == 30


def test_the_rust_engine_is_on_unless_the_file_says_otherwise(tmp_path):
    for data, on in (({}, True), ({"language": "en"}, True), ({"rust_engine": True}, True), ({"rust_engine": False}, False),
                     ({"rust_engine": "false"}, False), ({"rust_engine": None}, False)):
        _write_raw(tmp_path, json.dumps(data))
        settings = load_settings(tmp_path)
        assert settings.rust_engine is on, data
        save_settings(tmp_path, settings)
        assert load_settings(tmp_path).rust_engine is on, data
        assert json.loads(settings_path(tmp_path).read_text(encoding="utf-8")).get("rust_engine") is (None if on else False)


def _write_raw(tmp_path, payload: str):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")


def test_load_settings_returns_defaults_when_top_level_is_not_an_object(tmp_path):
    _write_raw(tmp_path, "[1, 2, 3]")
    assert load_settings(tmp_path) == Settings()


def test_live_mode_is_kept_on_the_same_pc_and_dropped_on_another(tmp_path):
    save_settings(tmp_path, Settings(dry_run=False, last_host="PC-A"))
    same = load_settings(tmp_path)
    assert same.start_on_host("pc-a") is False and same.dry_run is False
    other = load_settings(tmp_path)
    assert other.start_on_host("PC-B") is True
    assert other.dry_run is True and other.last_host == "PC-B"
    # A file from before last_host, or an unreadable name: the safe mode.
    assert Settings(dry_run=False).start_on_host("PC-A") is True
    assert Settings(dry_run=False).start_on_host("") is True
    # Already in preview: nothing to announce.
    assert Settings(last_host="PC-A").start_on_host("PC-B") is False


def test_load_settings_string_dry_run_keeps_dry_run_on(tmp_path):
    # "false" is a truthy string; a malformed value must never turn DRY-RUN off.
    _write_raw(tmp_path, json.dumps({"dry_run": "false"}))
    assert load_settings(tmp_path).dry_run is True


def test_load_settings_sanitizes_invalid_field_types(tmp_path):
    _write_raw(
        tmp_path,
        json.dumps(
            {
                "language": "de",
                "winget_ignored_ids": ["Vendor.App", 42, None],
                "winget_auto_check_minutes": "30",
            }
        ),
    )
    loaded = load_settings(tmp_path)
    assert loaded.language == "sk"
    assert loaded.winget_ignored_ids == ["Vendor.App"]
    assert loaded.winget_auto_check_minutes == 0


def test_load_settings_rejects_negative_or_bool_auto_check_minutes(tmp_path):
    _write_raw(tmp_path, json.dumps({"winget_auto_check_minutes": -5}))
    assert load_settings(tmp_path).winget_auto_check_minutes == 0
    _write_raw(tmp_path, json.dumps({"winget_auto_check_minutes": True}))
    assert load_settings(tmp_path).winget_auto_check_minutes == 0


def test_save_settings_leaves_no_temp_file_behind(tmp_path):
    save_settings(tmp_path, Settings(language="en"))
    files = sorted(p.name for p in settings_path(tmp_path).parent.iterdir())
    assert files == ["settings.json"]


def test_custom_presets_round_trip(tmp_path):
    presets = {"Môj servis": ["user_temp", "recycle_bin"], "Rýchla kontrola": ["os_info"]}
    save_settings(tmp_path, Settings(custom_presets=presets))
    loaded = load_settings(tmp_path)
    assert loaded.custom_presets == presets
    assert list(loaded.custom_presets) == ["Môj servis", "Rýchla kontrola"]


def test_custom_presets_are_sanitized(tmp_path):
    _write_raw(
        tmp_path,
        json.dumps(
            {
                "custom_presets": {
                    "ok": ["a", 1, None, "b"],
                    "": ["a"],
                    "   ": ["a"],
                    "x" * 41: ["a"],
                    "not_a_list": "a",
                    "empty": [],
                }
            }
        ),
    )
    assert load_settings(tmp_path).custom_presets == {"ok": ["a", "b"]}
    _write_raw(tmp_path, json.dumps({"custom_presets": ["a"]}))
    assert load_settings(tmp_path).custom_presets == {}


def test_custom_presets_are_capped(tmp_path):
    _write_raw(tmp_path, json.dumps({"custom_presets": {f"p{i}": ["a"] for i in range(50)}}))
    assert len(load_settings(tmp_path).custom_presets) == 20


def test_technician_name_round_trip_and_sanitized(tmp_path):
    save_settings(tmp_path, Settings(technician_name="Ján Technik"))
    assert load_settings(tmp_path).technician_name == "Ján Technik"
    _write_raw(tmp_path, json.dumps({"technician_name": 42}))
    assert load_settings(tmp_path).technician_name == ""
    _write_raw(tmp_path, json.dumps({"technician_name": "x" * 100}))
    assert len(load_settings(tmp_path).technician_name) == 60


def test_quiet_mode_defaults_off_round_trips_and_rejects_non_bool(tmp_path):
    # Off by default = today's behaviour (G33); only a real JSON bool turns it on.
    assert Settings().quiet_mode is False
    assert load_settings(tmp_path).quiet_mode is False
    save_settings(tmp_path, Settings(quiet_mode=True))
    assert load_settings(tmp_path).quiet_mode is True
    for raw in ("true", "false", 1, 0, None, [], {}):
        _write_raw(tmp_path, json.dumps({"quiet_mode": raw}))
        assert load_settings(tmp_path).quiet_mode is False, raw
    _write_raw(tmp_path, json.dumps({"quiet_mode": False}))
    assert load_settings(tmp_path).quiet_mode is False


def test_redact_for_client_defaults_off_round_trips_and_rejects_non_bool(tmp_path):
    # Off by default (G20): the technician's own report stays complete.
    assert Settings().redact_for_client is False
    assert load_settings(tmp_path).redact_for_client is False
    save_settings(tmp_path, Settings(redact_for_client=True))
    assert load_settings(tmp_path).redact_for_client is True
    for raw in ("true", 1, None, []):
        _write_raw(tmp_path, json.dumps({"redact_for_client": raw}))
        assert load_settings(tmp_path).redact_for_client is False, raw


def test_theme_defaults_to_auto_round_trips_and_ignores_unknown_values(tmp_path):
    assert Settings().theme == "auto"
    assert load_settings(tmp_path).theme == "auto"
    for theme in ("light", "dark", "auto"):
        save_settings(tmp_path, Settings(theme=theme))
        assert load_settings(tmp_path).theme == theme
    for raw in ("Light", "solarized", 1, None, [], True):
        _write_raw(tmp_path, json.dumps({"theme": raw}))
        assert load_settings(tmp_path).theme == "auto", raw


def test_winget_updated_unknown_round_trip_and_old_file(tmp_path):
    save_settings(tmp_path, Settings(winget_updated_unknown={"Blizzard.BattleNet": "2.1"}))
    assert load_settings(tmp_path).winget_updated_unknown == {"Blizzard.BattleNet": "2.1"}
    path = settings_path(tmp_path)
    path.write_text(json.dumps({"language": "en"}), encoding="utf-8")  # a file from before the key existed
    assert load_settings(tmp_path).winget_updated_unknown == {}


def test_winget_updated_unknown_tolerates_wrong_types(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"winget_updated_unknown": {"A.B": "1.0", "C.D": 5, "E.F": None}}), encoding="utf-8")
    assert load_settings(tmp_path).winget_updated_unknown == {"A.B": "1.0"}
    for bad in (["A.B"], "A.B", 7, None):
        path.write_text(json.dumps({"winget_updated_unknown": bad}), encoding="utf-8")
        assert load_settings(tmp_path).winget_updated_unknown == {}


def test_a_damaged_settings_file_is_kept_aside_not_written_over(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"technician_name": "Ja', encoding="utf-8")
    save_settings(tmp_path, load_settings(tmp_path))
    assert path.with_name("settings.json.bad").read_text(encoding="utf-8") == '{"technician_name": "Ja'
    assert load_settings(tmp_path) == Settings()


def test_a_settings_file_that_cannot_be_read_is_not_written_over(tmp_path, monkeypatch):
    save_settings(tmp_path, Settings(technician_name="Jana"))

    def held(self, *args, **kwargs):
        raise PermissionError(13, "held by a scanner")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", held)
        settings = load_settings(tmp_path)
    with pytest.raises(OSError):
        save_settings(tmp_path, settings)
    assert load_settings(tmp_path).technician_name == "Jana"


def test_a_settings_file_with_a_byte_order_mark_is_read(tmp_path):
    path = settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"technician_name": "Jana"}', encoding="utf-8-sig")
    assert load_settings(tmp_path).technician_name == "Jana"

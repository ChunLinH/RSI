import json

import pytest

from rsi_monitor.ui.preferences import OVERLAY_FIELDS, UiPreferences, UiPreferencesStore


@pytest.mark.parametrize("hidden_fields", [frozenset(), frozenset({"price", "speed"}), OVERLAY_FIELDS])
def test_ui_preferences_round_trip(tmp_path, hidden_fields) -> None:
    store = UiPreferencesStore(tmp_path / "preferences.json")
    preferences = UiPreferences(
        chart_auto_hide=False,
        chart_indicator="kdj",
        show_call_auction=False,
        quote_panel_collapsed=True,
        overlay_sort_mode="change_percent",
        overlay_hidden_fields=hidden_fields,
        rsi_alerts_enabled=False,
    )

    store.save(preferences)

    assert store.load(UiPreferences(True, "rsi")) == preferences


@pytest.mark.parametrize(
    "updated_fields, expected_hidden_fields",
    [
        ({}, {"code"}),
        ({"overlay_hidden_fields": "price", "rsi_alerts_enabled": "false"}, {"code"}),
        ({"overlay_hidden_fields": ["unknown"], "rsi_alerts_enabled": 0}, {"code"}),
        ({"overlay_hidden_fields": ["speed", "unknown"]}, {"speed"}),
    ],
)
def test_preferences_load_existing_settings_with_optional_fields(
    tmp_path, updated_fields, expected_hidden_fields
) -> None:
    path = tmp_path / "preferences.json"
    path.write_text(json.dumps({"chart_indicator": "macd", **updated_fields}), encoding="utf-8")

    preferences = UiPreferencesStore(path).load(UiPreferences(True, "rsi"))

    assert preferences.chart_indicator == "macd"
    assert preferences.rsi_alerts_enabled is True
    assert preferences.overlay_hidden_fields == expected_hidden_fields


@pytest.mark.parametrize(
    "contents",
    [b"\xec\x80broken", b"{", b"[]", b"null", b'"settings"', b"42"],
)
def test_invalid_preferences_use_defaults_and_can_be_saved_again(
    tmp_path, caplog, contents
) -> None:
    path = tmp_path / "preferences.json"
    path.write_bytes(contents)
    store = UiPreferencesStore(path)
    defaults = UiPreferences(True, "rsi")

    assert store.load(defaults) == defaults
    assert "无法读取界面设置" in caplog.text

    repaired = UiPreferences(False, "macd", overlay_sort_mode="change_percent")
    store.save(repaired)

    assert store.load(defaults) == repaired

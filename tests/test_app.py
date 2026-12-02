import logging
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from rsi_monitor.app import (
    create_market_cache_directory,
    create_monitor_session_store,
    create_ui_preferences_store,
    ensure_config_file,
)
from rsi_monitor.monitoring.session_store import MonitorDefinition, MonitorSessionStore
from rsi_monitor.ui.preferences import UiPreferences, UiPreferencesStore


def _fail_directory_creation(
    monkeypatch, failures: dict[Path, str]
) -> None:
    original_mkdir = Path.mkdir

    def mkdir(path: Path, *args, **kwargs) -> None:
        if path in failures:
            raise OSError(failures[path])
        original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)


def test_ensure_config_file_copies_safe_template(tmp_path) -> None:
    config_directory = tmp_path / "project" / "config"
    config_directory.mkdir(parents=True)
    template = config_directory / "settings.example.ini"
    template.write_text("[notifications]\nprovider = console\n", encoding="utf-8")

    config_path = ensure_config_file(tmp_path / "project")

    assert config_path == config_directory / "settings.ini"
    assert config_path.read_text(encoding="utf-8") == template.read_text(encoding="utf-8")


def test_ensure_config_file_preserves_existing_settings(tmp_path) -> None:
    config_directory = tmp_path / "project" / "config"
    config_directory.mkdir(parents=True)
    config_path = config_directory / "settings.ini"
    config_path.write_text("custom", encoding="utf-8")
    (config_directory / "settings.example.ini").write_text("template", encoding="utf-8")

    assert ensure_config_file(tmp_path / "project") == config_path
    assert config_path.read_text(encoding="utf-8") == "custom"


def test_ensure_config_file_uses_embedded_template(tmp_path, monkeypatch) -> None:
    bundle_root = tmp_path / "bundle"
    bundled_config = bundle_root / "config"
    bundled_config.mkdir(parents=True)
    bundled_template = bundled_config / "settings.example.ini"
    bundled_template.write_text("[app]\nsymbol = 000001\n", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_root), raising=False)

    project_root = tmp_path / "project"
    config_path = ensure_config_file(project_root)

    assert config_path == project_root / "config" / "settings.ini"
    assert config_path.read_text(encoding="utf-8") == bundled_template.read_text(
        encoding="utf-8"
    )


def test_monitor_session_store_uses_windows_user_data_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    config = SimpleNamespace(monitor_state_file_path="monitor_sessions.json")

    store = create_monitor_session_store(config, tmp_path / "project")
    store.save([MonitorDefinition("159952", "1min", 30, 70)])

    expected_path = tmp_path / "local-app-data" / "RSIWatch" / "monitor_sessions.json"
    assert MonitorSessionStore(expected_path).load() == [
        MonitorDefinition("159952", "1min", 30, 70)
    ]


def test_monitor_session_store_migrates_legacy_release_data_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    project_root = tmp_path / "old-release"
    legacy_path = project_root / "config" / "monitor_sessions.json"
    MonitorSessionStore(legacy_path).save([MonitorDefinition("159325", "5min", 25, 75)])
    config = SimpleNamespace(monitor_state_file_path="config/monitor_sessions.json")

    store = create_monitor_session_store(config, project_root)

    assert store.load() == [MonitorDefinition("159325", "5min", 25, 75)]


def test_storage_falls_back_when_windows_user_directory_cannot_be_created(
    tmp_path, monkeypatch, caplog
) -> None:
    project_root = tmp_path / "project"
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    fallback_root = project_root / "RSIWatchData"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    _fail_directory_creation(monkeypatch, {preferred_root: "WinError 183"})
    config = SimpleNamespace(market_cache_directory="market_cache")

    with caplog.at_level(logging.WARNING, logger="rsi_monitor.app"):
        cache_directory = create_market_cache_directory(config, project_root)

    assert cache_directory == fallback_root / "market_cache"
    assert fallback_root.is_dir()
    assert "保存目录已回退" in caplog.text


def test_existing_fallback_directory_is_preferred_on_later_runs(
    tmp_path, monkeypatch
) -> None:
    project_root = tmp_path / "project"
    fallback_root = project_root / "RSIWatchData"
    fallback_root.mkdir(parents=True)
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    config = SimpleNamespace(market_cache_directory="market_cache")

    assert create_market_cache_directory(config, project_root) == (
        fallback_root / "market_cache"
    )
    assert not preferred_root.exists()


def test_fallback_directory_creation_error_is_not_hidden(tmp_path, monkeypatch) -> None:
    project_root = tmp_path / "project"
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    fallback_root = project_root / "RSIWatchData"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    _fail_directory_creation(
        monkeypatch,
        {
            preferred_root: "preferred unavailable",
            fallback_root: "fallback unavailable",
        },
    )
    config = SimpleNamespace(market_cache_directory="market_cache")

    with pytest.raises(OSError, match="fallback unavailable"):
        create_market_cache_directory(config, project_root)


def test_fallback_migrates_user_monitor_list_before_release_legacy(
    tmp_path, monkeypatch
) -> None:
    project_root = tmp_path / "project"
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    preferred_path = preferred_root / "monitor_sessions.json"
    legacy_path = project_root / "config" / "monitor_sessions.json"
    preferred_items = [MonitorDefinition("002249", "1min", 30, 70)]
    MonitorSessionStore(preferred_path).save(preferred_items)
    MonitorSessionStore(legacy_path).save(
        [MonitorDefinition("159952", "5min", 25, 75)]
    )
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    _fail_directory_creation(monkeypatch, {preferred_root: "WinError 183"})
    config = SimpleNamespace(monitor_state_file_path="config/monitor_sessions.json")

    store = create_monitor_session_store(config, project_root)

    assert store.load() == preferred_items
    assert (project_root / "RSIWatchData" / "monitor_sessions.json").exists()


def test_fallback_migration_does_not_overwrite_existing_monitor_or_preferences(
    tmp_path, monkeypatch
) -> None:
    project_root = tmp_path / "project"
    fallback_root = project_root / "RSIWatchData"
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    existing_items = [MonitorDefinition("600000", "1min", 30, 70)]
    MonitorSessionStore(fallback_root / "monitor_sessions.json").save(existing_items)
    MonitorSessionStore(preferred_root / "monitor_sessions.json").save(
        [MonitorDefinition("002249", "1min", 20, 80)]
    )
    existing_preferences = UiPreferences(False, "macd", False, True, "change_percent")
    UiPreferencesStore(fallback_root / "ui_preferences.json").save(existing_preferences)
    UiPreferencesStore(preferred_root / "ui_preferences.json").save(
        UiPreferences(True, "rsi")
    )
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    config = SimpleNamespace(monitor_state_file_path="monitor_sessions.json")

    monitor_store = create_monitor_session_store(config, project_root)
    preferences_store = create_ui_preferences_store(project_root)

    assert monitor_store.load() == existing_items
    assert preferences_store.load(UiPreferences(True, "rsi")) == existing_preferences


def test_fallback_migrates_preferences_and_continues_after_copy_failure(
    tmp_path, monkeypatch, caplog
) -> None:
    project_root = tmp_path / "project"
    preferred_root = tmp_path / "local-app-data" / "RSIWatch"
    preferences = UiPreferences(False, "kdj", False, True, "change_percent")
    UiPreferencesStore(preferred_root / "ui_preferences.json").save(preferences)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    _fail_directory_creation(monkeypatch, {preferred_root: "WinError 183"})

    store = create_ui_preferences_store(project_root)

    assert store.load(UiPreferences(True, "rsi")) == preferences

    (project_root / "RSIWatchData" / "ui_preferences.json").unlink()
    monkeypatch.setattr(
        "rsi_monitor.app.copy2",
        lambda source, target: (_ for _ in ()).throw(OSError("copy failed")),
    )
    with caplog.at_level(logging.WARNING, logger="rsi_monitor.app"):
        store = create_ui_preferences_store(project_root)
    store.save(preferences)

    assert "无法将旧界面设置" in caplog.text
    assert store.load(UiPreferences(True, "rsi")) == preferences


def test_absolute_storage_paths_are_preserved(tmp_path, monkeypatch) -> None:
    project_root = tmp_path / "project"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    state_path = tmp_path / "explicit" / "sessions.json"
    cache_path = tmp_path / "explicit" / "cache"
    config = SimpleNamespace(
        monitor_state_file_path=str(state_path),
        market_cache_directory=str(cache_path),
    )

    store = create_monitor_session_store(config, project_root)
    store.save([MonitorDefinition("002249", "1min", 30, 70)])

    assert MonitorSessionStore(state_path).load() == [
        MonitorDefinition("002249", "1min", 30, 70)
    ]
    assert create_market_cache_directory(config, project_root) == cache_path
    assert not (project_root / "RSIWatchData").exists()

from pathlib import Path

import pytest

from rsi_monitor.monitoring.session_store import (
    MonitorDefinition,
    MonitorSessionStore,
    MonitorSessionStoreError,
)


def _definitions() -> list[MonitorDefinition]:
    return [
        MonitorDefinition("159952", "1min", 30, 70),
        MonitorDefinition("600000", "5min", 25, 75),
    ]


def test_monitor_session_store_round_trips_monitor_list(tmp_path) -> None:
    store = MonitorSessionStore(tmp_path / "config" / "monitor_sessions.json")
    definitions = _definitions()

    store.save(definitions)

    assert store.load() == definitions
    assert store.load_error is None
    assert store.save_blocked is False


def test_missing_store_is_a_valid_empty_list_and_can_be_saved(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    store = MonitorSessionStore(path)

    assert store.load() == []
    assert store.load_error is None

    store.save(_definitions())
    assert store.load() == _definitions()


def test_valid_empty_store_can_be_saved(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    path.write_text("[]", encoding="utf-8")
    store = MonitorSessionStore(path)

    assert store.load() == []
    assert store.load_error is None

    store.save(_definitions())
    assert store.load() == _definitions()


@pytest.mark.parametrize(
    "contents",
    [b"\xff\xfeinvalid utf-8", b"{invalid json", b"", b"{}", b"null"],
)
def test_unreadable_existing_store_sets_error_and_blocks_save(
    tmp_path, contents
) -> None:
    path = tmp_path / "monitor_sessions.json"
    path.write_bytes(contents)
    store = MonitorSessionStore(path)

    assert store.load() == []
    assert store.load_error is not None
    assert store.save_blocked is True

    with pytest.raises(MonitorSessionStoreError, match="写保护"):
        store.save(_definitions())
    assert path.read_bytes() == contents


def test_save_before_load_still_refuses_to_replace_invalid_existing_file(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    original = b"\xff\xfeprotected"
    path.write_bytes(original)
    store = MonitorSessionStore(path)

    with pytest.raises(MonitorSessionStoreError, match="保存前无法完整读取"):
        store.save(_definitions())

    assert store.load_error is not None
    assert store.save_blocked is True
    assert path.read_bytes() == original


def test_invalid_saved_entry_is_visible_and_blocks_lossy_save(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    original = (
        '[{"symbol": "159952", "period": "1min", "buy_threshold": 30, '
        '"sell_threshold": 70}, {"symbol": "not-a-code", "period": "1min", '
        '"buy_threshold": 30, "sell_threshold": 70}]'
    )
    path.write_text(original, encoding="utf-8")
    store = MonitorSessionStore(path)

    assert store.load() == [MonitorDefinition("159952", "1min", 30, 70)]
    assert "第 2 项" in (store.load_error or "")
    assert store.save_blocked is True

    with pytest.raises(MonitorSessionStoreError):
        store.save([MonitorDefinition("159952", "1min", 20, 80)])
    assert path.read_text(encoding="utf-8") == original


def test_invalid_main_loads_valid_backup_read_only(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    original = b"\xff\xfeprotected"
    path.write_bytes(original)
    store = MonitorSessionStore(path)
    MonitorSessionStore(store.backup_path).save(_definitions())

    assert store.load() == _definitions()
    assert store.loaded_from_backup is True
    assert store.load_error is not None
    assert store.save_blocked is True

    with pytest.raises(MonitorSessionStoreError):
        store.save(_definitions()[:1])
    assert path.read_bytes() == original


def test_missing_main_loads_existing_backup_read_only(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    store = MonitorSessionStore(path)
    MonitorSessionStore(store.backup_path).save(_definitions())

    assert store.load() == _definitions()
    assert store.load_error is not None
    assert store.loaded_from_backup is True
    assert store.save_blocked is True


def test_save_before_load_does_not_overwrite_when_only_backup_exists(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    store = MonitorSessionStore(path)
    MonitorSessionStore(store.backup_path).save(_definitions())

    with pytest.raises(MonitorSessionStoreError, match="备份仍存在"):
        store.save([MonitorDefinition("002249", "15min", 20, 80)])

    assert not path.exists()
    assert MonitorSessionStore(store.backup_path).load() == _definitions()


def test_explicit_backup_recovery_retains_original_then_allows_saves(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    original = b"\xff\xfeprotected"
    path.write_bytes(original)
    store = MonitorSessionStore(path)
    MonitorSessionStore(store.backup_path).save(_definitions())
    assert store.load() == _definitions()

    assert store.recover_from_backup() == _definitions()

    assert store.load_error is None
    assert store.save_blocked is False
    assert store.recovery_copy_path is not None
    assert store.recovery_copy_path.read_bytes() == original
    assert MonitorSessionStore(path).load() == _definitions()

    updated = [MonitorDefinition("002249", "15min", 20, 80)]
    store.save(updated)
    assert MonitorSessionStore(path).load() == updated
    assert MonitorSessionStore(store.backup_path).load() == _definitions()


def test_normal_save_keeps_previous_valid_state_in_backup(tmp_path) -> None:
    path = tmp_path / "monitor_sessions.json"
    store = MonitorSessionStore(path)
    previous = _definitions()
    current = [MonitorDefinition("002249", "15min", 20, 80)]
    store.save(previous)

    store.save(current)

    assert MonitorSessionStore(path).load() == current
    assert MonitorSessionStore(store.backup_path).load() == previous


def test_replace_failure_leaves_primary_and_backup_valid(
    tmp_path, monkeypatch
) -> None:
    path = tmp_path / "monitor_sessions.json"
    store = MonitorSessionStore(path)
    previous = _definitions()
    store.save(previous)
    original_replace = Path.replace

    def fail_primary_replace(source: Path, target: Path) -> Path:
        if Path(target) == path:
            raise OSError("replace failed")
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_primary_replace)

    with pytest.raises(MonitorSessionStoreError, match="replace failed"):
        store.save([MonitorDefinition("002249", "15min", 20, 80)])

    assert store.save_blocked is True
    assert MonitorSessionStore(path).load() == previous
    assert MonitorSessionStore(store.backup_path).load() == previous
    assert not list(tmp_path.glob(".*.tmp"))

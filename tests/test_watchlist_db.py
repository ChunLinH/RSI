import json
import sqlite3

import pytest

from rsi_monitor.monitoring.session_store import MonitorDefinition, MonitorSessionStore
from rsi_monitor.monitoring.watchlist_db import SqliteMonitorSessionStore


def _items(count=17):
    return [MonitorDefinition(f"{index:06d}", "1min", 18, 75) for index in range(count)]


def test_round_trip_seventeen_and_preserve_valid_empty_after_restart(tmp_path):
    path = tmp_path / "data" / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    assert store.load() == []
    store.save(_items())
    assert SqliteMonitorSessionStore(path).load() == _items()
    store.save([])
    restarted = SqliteMonitorSessionStore(path)
    assert restarted.load() == []
    assert restarted.load_error is None


def test_legacy_migration_once_preserves_original_and_meaningful_empty(tmp_path):
    legacy_path = tmp_path / "legacy.json"
    legacy = MonitorSessionStore(legacy_path)
    legacy.save(_items())
    original = legacy_path.read_bytes()
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path, legacy)
    assert store.load() == _items()
    assert store.notice
    assert legacy_path.read_bytes() == original
    store.save([])
    assert SqliteMonitorSessionStore(path, legacy).load() == []


def test_invalid_legacy_blocks_empty_save_and_explicit_recovery_keeps_original(tmp_path):
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_bytes(b"\xff unreadable")
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path, MonitorSessionStore(legacy_path))
    assert store.load() == []
    assert store.load_error
    with pytest.raises(OSError):
        store.save([])
    assert not path.exists()
    store.recover(_items())
    assert SqliteMonitorSessionStore(path).load() == _items()
    assert legacy_path.read_bytes() == b"\xff unreadable"
    with pytest.raises(OSError, match="已有自选数据库"):
        store.recover([])


def test_existing_corrupt_database_never_overwritten_even_recovery(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    original = b"not a SQLite database"
    path.write_bytes(original)
    store = SqliteMonitorSessionStore(path)
    assert store.load() == []
    assert store.load_error
    with pytest.raises(OSError):
        store.save(_items())
    with pytest.raises(OSError):
        store.recover(_items())
    assert path.read_bytes() == original


def test_two_loaded_windows_cannot_overwrite_latest_watchlist(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    first = SqliteMonitorSessionStore(path)
    first.save(_items(3))
    second = SqliteMonitorSessionStore(path)
    assert second.load() == _items(3)
    first.save(_items())
    with pytest.raises(OSError, match="另一个窗口"):
        second.save(_items(1))
    assert SqliteMonitorSessionStore(path).load() == _items()


def test_failed_transaction_preserves_previous_snapshot(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    store.save(_items())
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TRIGGER fail_save BEFORE INSERT ON watchlist_snapshots "
            "BEGIN SELECT RAISE(ABORT, 'disk write failed'); END"
        )
    with pytest.raises(OSError, match="disk write failed"):
        store.save(_items(3))
    assert SqliteMonitorSessionStore(path).load() == _items()


def test_retains_thirty_complete_snapshots_with_monotonic_revision(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    for count in range(35):
        store.save(_items(count))
    with sqlite3.connect(path) as connection:
        count, first, last = connection.execute(
            "SELECT COUNT(*), MIN(revision), MAX(revision) FROM watchlist_snapshots"
        ).fetchone()
        payload = connection.execute(
            "SELECT payload FROM watchlist_snapshots WHERE revision=?", (first,)
        ).fetchone()[0]
    assert (count, first, last) == (30, 6, 35)
    assert len(json.loads(payload)) == 5
    assert SqliteMonitorSessionStore(path).load() == _items(34)


def test_uninitialized_database_does_not_supersede_legacy_and_empty_legacy_migrates(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    with sqlite3.connect(path) as connection:
        SqliteMonitorSessionStore._ensure_schema(connection)
    legacy = MonitorSessionStore(tmp_path / "legacy.json")
    legacy.save([])
    store = SqliteMonitorSessionStore(path, legacy)
    assert store.load() == []
    assert store.notice
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM watchlist_snapshots").fetchone()[0] == 1


def test_invalid_or_duplicate_definition_does_not_replace_valid_snapshot(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    store.save(_items())
    with pytest.raises(ValueError):
        store.save([MonitorDefinition("bad", "1min", 18, 75)])
    with pytest.raises(ValueError):
        store.save(_items(1) * 2)
    assert SqliteMonitorSessionStore(path).load() == _items()


def test_invalid_snapshot_payload_does_not_become_empty_or_accept_save(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    store.save(_items())
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE watchlist_snapshots SET payload='{}'")
    restarted = SqliteMonitorSessionStore(path)
    assert restarted.load() == []
    assert restarted.load_error
    with pytest.raises(OSError):
        restarted.save([])
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT payload FROM watchlist_snapshots").fetchone()[0] == "{}"


def test_save_without_load_checks_legacy_instead_of_discarding_it(tmp_path):
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_bytes(b"\xff unreadable")
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path, MonitorSessionStore(legacy_path))
    with pytest.raises(OSError):
        store.save(_items())
    assert not path.exists()


def test_deleted_database_does_not_accept_stale_save(tmp_path):
    path = tmp_path / "watchlist.sqlite3"
    store = SqliteMonitorSessionStore(path)
    store.save(_items())
    path.unlink()
    with pytest.raises(OSError, match="另一个窗口"):
        store.save([])
    assert SqliteMonitorSessionStore(path).load() == []

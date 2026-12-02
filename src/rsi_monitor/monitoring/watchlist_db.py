from contextlib import contextmanager
from dataclasses import asdict
import json
import logging
from pathlib import Path
import sqlite3

from rsi_monitor.monitoring.session_store import MonitorDefinition, MonitorSessionStore


class SqliteMonitorSessionStore:
    """通过事务保存自选清单，并保留最近 30 次完整快照。"""

    def __init__(
        self, path: Path, legacy_store: MonitorSessionStore | None = None
    ) -> None:
        self._path = path
        self._legacy_store = legacy_store
        self._loaded = False
        self._revision: int | None = None
        self.load_error: str | None = None
        self.notice: str | None = None
        self._logger = logging.getLogger(__name__)

    def load(self) -> list[MonitorDefinition]:
        self.load_error = None
        self.notice = None
        self._loaded = True
        try:
            revision, definitions = self._read_current()
            self._revision = revision
            if definitions is not None:
                return definitions

            if self._legacy_store is not None:
                definitions = self._legacy_store.load()
                legacy_error = self._legacy_store.load_error
                if legacy_error:
                    raise OSError(f"原自选清单读取失败，已禁止覆盖：{legacy_error}")
                # An initialized empty database is meaningful; an absent legacy
                # file is not. Do not manufacture an empty migration snapshot.
                if self._legacy_store.path.exists():
                    self.save(definitions)
                    self.notice = f"已将 {len(definitions)} 个自选迁移到事务存储，原文件保留。"
                    return definitions
            return []
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            self._set_error(error)
            return []

    def save(self, definitions: list[MonitorDefinition]) -> None:
        validated = self._validate_payload([asdict(item) for item in definitions])
        if not self._loaded:
            self.load()
        if self.load_error:
            raise OSError(self.load_error)

        payload = json.dumps([asdict(item) for item in validated], ensure_ascii=False)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._has_schema(connection)
                self._ensure_schema(connection)
                current_revision, _ = self._read_snapshot(connection)
                if current_revision != self._revision:
                    raise OSError("自选已被另一个窗口更新，请重启后再修改，避免覆盖最新清单。")
                cursor = connection.execute(
                    "INSERT INTO watchlist_snapshots (payload) VALUES (?)", (payload,)
                )
                new_revision = cursor.lastrowid
                connection.execute(
                    "DELETE FROM watchlist_snapshots WHERE revision NOT IN "
                    "(SELECT revision FROM watchlist_snapshots ORDER BY revision DESC LIMIT 30)"
                )
                connection.commit()

            self._revision = new_revision
            actual_revision, actual_definitions = self._read_current()
            if actual_revision != new_revision or actual_definitions != validated:
                raise OSError("自选保存后的回读校验失败，请保留数据文件并重新打开程序。")
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            self._set_error(error)
            raise OSError(self.load_error) from error

    def recover(self, definitions: list[MonitorDefinition]) -> None:
        """显式恢复仅用于尚未保存过清单的数据库，不改动原 JSON 文件。"""
        validated = self._validate_payload([asdict(item) for item in definitions])
        try:
            revision, _ = self._read_current()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            self._set_error(error)
            raise OSError(self.load_error) from error
        if revision is not None:
            raise OSError("已有自选数据库，恢复操作不能覆盖现有清单。")
        self._loaded = True
        self._revision = None
        self.load_error = None
        self.save(validated)
        self.notice = f"已恢复并保存 {len(validated)} 个自选，原清单文件保留。"

    def _read_current(self) -> tuple[int | None, list[MonitorDefinition] | None]:
        if not self._path.exists():
            return None, None
        # Read-only mode avoids creating or repairing any unreadable existing DB.
        with self._connect(read_only=True) as connection:
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise OSError("自选数据库完整性校验失败，已禁止覆盖。")
            if not self._has_schema(connection):
                return None, None
            return self._read_snapshot(connection)

    @staticmethod
    def _has_schema(connection: sqlite3.Connection) -> bool:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }
        if tables and tables != {"watchlist_snapshots"}:
            raise OSError("自选数据库格式不正确，已禁止覆盖。")
        return bool(tables)

    @staticmethod
    def _ensure_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS watchlist_snapshots ("
            "revision INTEGER PRIMARY KEY AUTOINCREMENT, "
            "saved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), "
            "payload TEXT NOT NULL)"
        )

    @classmethod
    def _read_snapshot(
        cls, connection: sqlite3.Connection
    ) -> tuple[int | None, list[MonitorDefinition] | None]:
        row = connection.execute(
            "SELECT revision, payload FROM watchlist_snapshots "
            "ORDER BY revision DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None, None
        return row[0], cls._validate_payload(json.loads(row[1]))

    @staticmethod
    def _validate_payload(payload: object) -> list[MonitorDefinition]:
        if not isinstance(payload, list):
            raise ValueError("自选清单必须是列表")
        definitions = [MonitorSessionStore._definition_from_item(item) for item in payload]
        if len({item.symbol for item in definitions}) != len(definitions):
            raise ValueError("自选清单包含重复代码")
        return definitions

    @contextmanager
    def _connect(self, read_only: bool = False):
        if read_only:
            connection = sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=ro", uri=True)
        else:
            connection = sqlite3.connect(self._path, timeout=5)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _set_error(self, error: Exception) -> None:
        self.load_error = f"无法读取或保存自选清单（{self._path}）：{error}"
        self._logger.error("%s", self.load_error)

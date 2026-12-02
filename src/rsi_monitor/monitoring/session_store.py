from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
from shutil import copy2
from tempfile import NamedTemporaryFile
from uuid import uuid4


@dataclass(frozen=True)
class MonitorDefinition:
    """可安全保存到本地的监控项设置。"""

    symbol: str
    period: str
    buy_threshold: float
    sell_threshold: float


class MonitorSessionStoreError(OSError):
    """监控清单无法安全读取、保存或恢复。"""


class MonitorSessionStore:
    """负责监控清单的本地读写，不保存任何通知凭据。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._logger = logging.getLogger(__name__)
        self._load_error: str | None = None
        self._save_blocked = False
        self._loaded_from_backup = False
        self._recovery_copy_path: Path | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def load_error(self) -> str | None:
        """返回最近一次加载错误；非空时普通保存会被阻止。"""
        return self._load_error

    @property
    def save_blocked(self) -> bool:
        return self._save_blocked

    @property
    def loaded_from_backup(self) -> bool:
        return self._loaded_from_backup

    @property
    def backup_path(self) -> Path:
        return self._path.with_name(f"{self._path.name}.bak")

    @property
    def recovery_copy_path(self) -> Path | None:
        return self._recovery_copy_path

    def load(self) -> list[MonitorDefinition]:
        self._load_error = None
        self._save_blocked = False
        self._loaded_from_backup = False
        if not self._path.exists():
            if self.backup_path.exists():
                return self._handle_load_failure(
                    f"监控清单主文件不存在：{self._path}", []
                )
            return []

        try:
            definitions, item_errors = self._read_definitions(self._path)
        except (OSError, TypeError, ValueError) as error:
            return self._handle_load_failure(
                f"无法读取监控清单 {self._path}：{error}", []
            )

        if item_errors:
            for error in item_errors:
                self._logger.warning("已忽略无效监控项：%s", error)
            return self._handle_load_failure(
                f"监控清单 {self._path} 包含无效项目：{'；'.join(item_errors)}",
                definitions,
            )
        return definitions

    def save(self, definitions: list[MonitorDefinition]) -> None:
        if self._save_blocked:
            raise MonitorSessionStoreError(
                "监控清单加载失败后已进入写保护；请先恢复备份或重新启动并成功读取原文件"
            )

        values = list(definitions)
        previous: list[MonitorDefinition] | None = None
        if self._path.exists():
            try:
                previous = self._read_complete_definitions(self._path)
            except MonitorSessionStoreError as error:
                self._block_saves(
                    f"保存前无法完整读取现有监控清单 {self._path}：{error}"
                )
                raise MonitorSessionStoreError(self._load_error) from error
        elif self.backup_path.exists():
            self._block_saves(
                f"监控清单主文件不存在但备份仍存在：{self.backup_path}"
            )
            raise MonitorSessionStoreError(self._load_error)

        try:
            if previous is not None:
                self._atomic_write_verified(self.backup_path, previous)
            self._atomic_write_verified(self._path, values)
        except (OSError, TypeError, ValueError) as error:
            self._block_saves(f"保存监控清单 {self._path} 失败：{error}")
            if isinstance(error, MonitorSessionStoreError):
                raise
            raise MonitorSessionStoreError(self._load_error) from error

        self._load_error = None
        self._save_blocked = False
        self._loaded_from_backup = False

    def recover_from_backup(self) -> list[MonitorDefinition]:
        """显式用已验证备份恢复主文件，并保留恢复前的原始字节。"""
        if not self._save_blocked:
            self.load()
        if not self._save_blocked:
            raise MonitorSessionStoreError("当前监控清单无需从备份恢复")

        try:
            recovered = self._read_complete_definitions(self.backup_path)
        except MonitorSessionStoreError as error:
            self._block_saves(f"无法读取监控清单备份 {self.backup_path}：{error}")
            raise MonitorSessionStoreError(self._load_error) from error

        recovery_copy: Path | None = None
        try:
            if self._path.exists():
                recovery_copy = self._path.with_name(
                    f"{self._path.name}.unreadable-{uuid4().hex}"
                )
                copy2(self._path, recovery_copy)
                if recovery_copy.read_bytes() != self._path.read_bytes():
                    raise MonitorSessionStoreError("恢复前原文件副本校验失败")
            self._atomic_write_verified(self._path, recovered)
        except (OSError, TypeError, ValueError) as error:
            self._block_saves(f"从备份恢复监控清单 {self._path} 失败：{error}")
            if isinstance(error, MonitorSessionStoreError):
                raise
            raise MonitorSessionStoreError(self._load_error) from error

        self._load_error = None
        self._save_blocked = False
        self._loaded_from_backup = False
        self._recovery_copy_path = recovery_copy
        return recovered

    def _handle_load_failure(
        self, message: str, partial: list[MonitorDefinition]
    ) -> list[MonitorDefinition]:
        self._block_saves(message)
        if not self.backup_path.exists():
            return partial
        try:
            recovered = self._read_complete_definitions(self.backup_path)
        except MonitorSessionStoreError as error:
            self._load_error = f"{message}；备份也无法读取：{error}"
            self._logger.warning(self._load_error)
            return partial
        self._loaded_from_backup = True
        self._load_error = f"{message}；已只读加载备份 {self.backup_path}"
        self._logger.warning(self._load_error)
        return recovered

    def _block_saves(self, message: str) -> None:
        self._load_error = message
        self._save_blocked = True
        self._logger.warning(message)

    def _atomic_write_verified(
        self, path: Path, definitions: list[MonitorDefinition]
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        serialized = self._serialize(definitions)
        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary.write(serialized)
                temporary.flush()
                os.fsync(temporary.fileno())
                temporary_path = Path(temporary.name)

            if self._read_complete_definitions(temporary_path) != definitions:
                raise MonitorSessionStoreError("临时文件回读内容不一致")
            temporary_path.replace(path)
            temporary_path = None
            if self._read_complete_definitions(path) != definitions:
                raise MonitorSessionStoreError("写入后回读内容不一致")
        finally:
            if temporary_path is not None and temporary_path.exists():
                try:
                    temporary_path.unlink()
                except OSError as error:
                    self._logger.warning(
                        "无法清理监控清单临时文件 %s：%s", temporary_path, error
                    )

    @staticmethod
    def _serialize(definitions: list[MonitorDefinition]) -> str:
        payload = [
            {
                "symbol": item.symbol,
                "period": item.period,
                "buy_threshold": item.buy_threshold,
                "sell_threshold": item.sell_threshold,
            }
            for item in definitions
        ]
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @classmethod
    def _read_complete_definitions(cls, path: Path) -> list[MonitorDefinition]:
        try:
            definitions, item_errors = cls._read_definitions(path)
        except (OSError, TypeError, ValueError) as error:
            raise MonitorSessionStoreError(str(error)) from error
        if item_errors:
            raise MonitorSessionStoreError("；".join(item_errors))
        return definitions

    @classmethod
    def _read_definitions(
        cls, path: Path
    ) -> tuple[list[MonitorDefinition], list[str]]:
        raw_items = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw_items, list):
            raise ValueError("监控清单必须是列表")

        definitions: list[MonitorDefinition] = []
        item_errors: list[str] = []
        for index, item in enumerate(raw_items):
            try:
                definitions.append(cls._definition_from_item(item))
            except (KeyError, TypeError, ValueError) as error:
                item_errors.append(f"第 {index + 1} 项：{error}")
        return definitions, item_errors

    @staticmethod
    def _definition_from_item(item: object) -> MonitorDefinition:
        if not isinstance(item, dict):
            raise ValueError("监控项不是对象")
        symbol = str(item["symbol"]).strip()
        period = str(item["period"]).strip()
        buy_threshold = float(item["buy_threshold"])
        sell_threshold = float(item["sell_threshold"])
        if not re.fullmatch(r"\d{6}", symbol):
            raise ValueError("股票/ETF 代码必须是六位数字")
        if period not in {"1min", "5min", "15min"}:
            raise ValueError("监控周期无效")
        if not 0 <= buy_threshold < sell_threshold <= 100:
            raise ValueError("RSI 阈值无效")
        return MonitorDefinition(symbol, period, buy_threshold, sell_threshold)

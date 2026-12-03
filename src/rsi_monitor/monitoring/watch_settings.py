from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from rsi_monitor.monitoring.rules import WatchRule, rule_from_dict, rule_to_dict


def valid_spt(value: str) -> bool:
    return (
        value.startswith("SPT_")
        and len(value) > 4
        and value.lower() != "spt_xxx"
        and not any(character.isspace() for character in value)
    )


@dataclass(frozen=True)
class WeChatSettings:
    enabled: bool = False
    spt: str = field(default="", repr=False)


@dataclass(frozen=True)
class WatchSettings:
    rules: tuple[WatchRule, ...] = ()
    legacy_rsi_enabled: bool = True
    wechat: WeChatSettings | None = None


class WatchSettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> WatchSettings:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return WatchSettings()
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise ValueError("盯盘设置文件格式无效")
        raw_rules = raw.get("rules")
        legacy = raw.get("legacy_rsi_enabled")
        if not isinstance(raw_rules, list) or not isinstance(legacy, bool):
            raise ValueError("盯盘规则格式无效")
        if not all(isinstance(item, dict) for item in raw_rules):
            raise ValueError("盯盘规则格式无效")
        rules = tuple(rule_from_dict(item) for item in raw_rules)
        if len({rule.id for rule in rules}) != len(rules):
            raise ValueError("盯盘规则编号重复")
        raw_wechat = raw.get("wechat")
        wechat = None
        if raw_wechat is not None:
            if not isinstance(raw_wechat, dict):
                raise ValueError("微信通知设置格式无效")
            enabled, spt = raw_wechat.get("enabled"), raw_wechat.get("spt")
            if not isinstance(enabled, bool) or not isinstance(spt, str):
                raise ValueError("微信通知设置格式无效")
            if (enabled or spt) and not valid_spt(spt):
                raise ValueError("微信通知 ID 格式无效")
            wechat = WeChatSettings(enabled, spt)
        return WatchSettings(rules, legacy, wechat)

    def save(self, settings: WatchSettings) -> None:
        self.load()
        if len({rule.id for rule in settings.rules}) != len(settings.rules):
            raise ValueError("盯盘规则编号重复")
        serialized_rules = [rule_to_dict(rule) for rule in settings.rules]
        for item in serialized_rules:
            rule_from_dict(item)
        wechat = settings.wechat
        if wechat is not None and (wechat.enabled or wechat.spt) and not valid_spt(wechat.spt):
            raise ValueError("微信通知 ID 格式无效")
        payload = {
            "version": 1,
            "rules": serialized_rules,
            "legacy_rsi_enabled": settings.legacy_rsi_enabled,
            "wechat": {"enabled": wechat.enabled, "spt": wechat.spt} if wechat is not None else None,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(
                "w", dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp",
                encoding="utf-8", delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(payload, temporary, ensure_ascii=False, indent=2)
                temporary.flush()
                os.fsync(temporary.fileno())
            temporary_path.replace(self.path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

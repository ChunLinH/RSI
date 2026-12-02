from dataclasses import dataclass
from datetime import datetime, time
import json
import math
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError


_TIMEZONE = ZoneInfo("Asia/Shanghai")
_DISPLAY_COUNT = 3
_FETCH_COUNT = 50
_URL = "https://push2.eastmoney.com/api/qt/clist/get?" + urlencode(
    {
        "pn": 1,
        # 先多取一些候选，再排除 ST/退市股，避免它们占掉前三名的位置。
        "pz": _FETCH_COUNT,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f22",
        "fs": "m:0+t:6,m:0+t:80,m:1+t:2",
        "fields": "f2,f3,f12,f13,f14,f22,f124",
    }
)


@dataclass(frozen=True)
class SpeedRankingEntry:
    symbol: str
    name: str
    price: float | None
    change_percent: float | None
    speed_percent: float
    quote_time: datetime | None


@dataclass(frozen=True)
class SpeedRankingSnapshot:
    entries: tuple[SpeedRankingEntry, ...]
    fetched_at: datetime


def fetch_speed_ranking(timeout_seconds: float = 3.0) -> SpeedRankingSnapshot:
    """获取沪深主板及创业板最近三分钟涨速前三，f22 不代表当日涨幅。"""
    request = Request(
        _URL,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://quote.eastmoney.com/",
        },
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            if not 200 <= response.status < 300:
                raise MarketDataError(f"涨速接口 HTTP 状态码：{response.status}")
            payload = json.loads(response.read().decode("utf-8"))
        return _parse_snapshot(payload, datetime.now(_TIMEZONE))
    except (
        HTTPError,
        URLError,
        OSError,
        TimeoutError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        MarketDataError,
    ) as error:
        raise MarketDataError(f"获取主板/创业板涨速失败：{error}") from error


def _parse_snapshot(payload: object, fetched_at: datetime) -> SpeedRankingSnapshot:
    try:
        if not isinstance(payload, dict) or payload.get("rc") != 0:
            raise ValueError("接口返回错误")
        items = payload["data"]["diff"]
        if not isinstance(items, list) or not items:
            raise ValueError("榜单为空")
        entries: list[SpeedRankingEntry] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("股票或涨速字段无效")
            symbol = str(item["f12"]).strip()
            name = str(item["f14"] or "").strip()
            # ST（含 *ST）和退市整理/退市股票不进入涨速榜。
            if _is_excluded_name(name):
                continue
            speed = _optional_float(item.get("f22"))
            if (
                re.fullmatch(r"\d{6}", symbol) is None
                or not symbol.startswith(("00", "30", "60"))
                or not name
                or speed is None
                or symbol in seen
            ):
                raise ValueError("股票或涨速字段无效")
            seen.add(symbol)
            price = _optional_float(item.get("f2"))
            entries.append(
                SpeedRankingEntry(
                    symbol=symbol,
                    name=name,
                    price=price if price is not None and price > 0 else None,
                    change_percent=_optional_float(item.get("f3")),
                    speed_percent=speed,
                    quote_time=_quote_time(item.get("f124")),
                )
            )
            if len(entries) == _DISPLAY_COUNT:
                break
        if not entries:
            raise ValueError("过滤后没有可展示的股票")
        entries.sort(key=lambda entry: entry.speed_percent, reverse=True)
        return SpeedRankingSnapshot(tuple(entries), fetched_at)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise MarketDataError("主板/创业板涨速格式无效") from error


def _is_excluded_name(name: str) -> bool:
    """排除 ST 和退市标记，避免高涨速的风险股票进入提示栏。"""
    normalized = name.strip().upper()
    return "ST" in normalized or "退" in name


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _quote_time(value: object) -> datetime | None:
    epoch = _optional_float(value)
    if epoch is None or epoch <= 0:
        return None
    try:
        return datetime.fromtimestamp(epoch, _TIMEZONE)
    except (ValueError, OverflowError, OSError):
        return None


def is_china_market_open(now: datetime | None = None) -> bool:
    """按北京时间工作日交易时段轮询；节假日还需结合行情时间判断延迟。"""
    if now is None:
        now = datetime.now(_TIMEZONE)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=_TIMEZONE)
    else:
        now = now.astimezone(_TIMEZONE)
    clock = now.time()
    return now.weekday() < 5 and (
        time(9, 15) <= clock <= time(11, 30)
        or time(13) <= clock <= time(15)
    )

"""Live Shanghai/Shenzhen/Beijing market counts from CLS's A-share overview."""

from dataclasses import dataclass
from datetime import datetime
import json
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError


_TIMEZONE = ZoneInfo("Asia/Shanghai")
_URL = (
    "https://x-quote.cls.cn/v2/quote/a/web/overview?"
    "app=CailianpressWeb&os=web&sv=7.7.5"
)


@dataclass(frozen=True)
class MarketLimitCounts:
    up_count: int
    down_count: int
    timestamp: datetime


@dataclass(frozen=True)
class MarketOverview:
    limits: MarketLimitCounts
    rise_count: int
    fall_count: int
    flat_count: int


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("家数字段无效")
    return value


def _parse_market_overview(payload: object, reference: datetime | None) -> MarketOverview:
    try:
        if not isinstance(payload, dict) or payload.get("code") != 200:
            raise ValueError("接口返回错误")
        data = payload["data"]
        distribution = data["up_down_dis"]
        if distribution.get("status") is not True:
            raise ValueError("源行情暂不可用")
        # Dedicated sealed-limit fields, not >10% distribution buckets: those
        # buckets would miss ST and misclassify STAR/GEM/BSE stocks and IPOs.
        up = _count(distribution["up_num"])
        down = _count(distribution["down_num"])
        rise = _count(distribution["rise_num"])
        fall = _count(distribution["fall_num"])
        flat = _count(distribution["flat_num"])
        total = rise + fall + flat
        if total <= 0 or up + down > total:
            raise ValueError("家数总量无效")
        timeline = data["index_tlines"]["sh000001"]
        day = datetime.strptime(str(timeline["date"]), "%Y%m%d").replace(tzinfo=_TIMEZONE)
        priced = [point for point in timeline["line"]
                  if isinstance(point, dict) and isinstance(point.get("last_px"), (int, float))
                  and not isinstance(point["last_px"], bool) and point["last_px"] > 0]
        minute = int(priced[-1]["minute"])
        timestamp = day.replace(hour=minute // 100, minute=minute % 100)
        if not 930 <= minute <= 1500:
            raise ValueError("源行情时间无效")
        if reference is None:
            raise ValueError("缺少当前行情交易日")
        reference = reference.replace(tzinfo=_TIMEZONE) if reference.tzinfo is None else reference.astimezone(_TIMEZONE)
        if timestamp.date() != reference.date():
            raise ValueError("源行情与当前交易日不一致")
        # CLS labels an in-progress minute by its ending time, so a source
        # snapshot can normally be just ahead of the reference quote.
        if (timestamp - reference).total_seconds() > 90:
            raise ValueError("源行情时间超前")
        # Index updates pause during lunch and after the close. Compare to the
        # effective trading time so normal closing snapshots are not marked old.
        effective = reference
        if (reference.hour, reference.minute) >= (15, 0):
            effective = reference.replace(hour=15, minute=0, second=0, microsecond=0)
        elif (11, 30) <= (reference.hour, reference.minute) < (13, 0):
            effective = reference.replace(hour=11, minute=30, second=0, microsecond=0)
        if (effective - timestamp).total_seconds() > 180:
            raise ValueError("源行情已超过3分钟未更新")
        return MarketOverview(MarketLimitCounts(up, down, timestamp), rise, fall, flat)
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, OverflowError) as error:
        raise MarketDataError(f"财联社市场行情无效：{error}") from error


def _parse_limit_counts(payload: object, reference: datetime | None) -> MarketLimitCounts:
    return _parse_market_overview(payload, reference).limits


def fetch_market_overview(timeout_seconds: float, reference: datetime | None) -> MarketOverview:
    request = Request(_URL, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://www.cls.cn/quotation",
    })
    with urlopen(request, timeout=min(timeout_seconds, 3.0)) as response:
        if not 200 <= response.status < 300:
            raise MarketDataError(f"财联社市场行情 HTTP 状态码：{response.status}")
        payload = json.loads(response.read().decode("utf-8"))
    return _parse_market_overview(payload, reference)


def fetch_limit_counts(timeout_seconds: float, reference: datetime | None) -> MarketLimitCounts:
    return fetch_market_overview(timeout_seconds, reference).limits

"""Equal-weight mean of individual Shanghai/Shenzhen/Beijing A-share returns."""

from dataclasses import dataclass
from datetime import datetime
import json
from math import fsum, isfinite
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError


_TIMEZONE = ZoneInfo("Asia/Shanghai")
# Other Eastmoney hosts can cap this query at 100 rows. Completeness is checked
# before calculating so a truncated response can never become the all-A mean.
_URL = "https://push2test.eastmoney.com/api/qt/clist/get?" + urlencode({
    "pn": 1, "pz": 10000, "po": 1, "np": 1, "fltt": 2, "invt": 2,
    "fid": "f12", "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
    "fields": "f2,f3,f12,f13,f18,f124",
})


@dataclass(frozen=True)
class MarketAverage:
    change_percent: float
    stock_count: int
    timestamp: datetime


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _parse_market_average(payload: object, reference: datetime | None) -> MarketAverage:
    try:
        if not isinstance(payload, dict) or payload.get("rc") != 0 or reference is None:
            raise ValueError("行情或参考交易日无效")
        reference = (reference.replace(tzinfo=_TIMEZONE) if reference.tzinfo is None
                     else reference.astimezone(_TIMEZONE))
        data = payload["data"]
        items, total = data["diff"], data["total"]
        if (not isinstance(items, list) or not isinstance(total, int)
                or isinstance(total, bool) or total <= 0 or len(items) != total):
            raise ValueError("全A行情不完整，拒绝以部分股票计算")
        identities = set()
        changes, timestamps = [], []
        for item in items:
            symbol, market = item["f12"], item["f13"]
            if (not isinstance(symbol, str) or re.fullmatch(r"\d{6}", symbol) is None
                    or type(market) is not int or market not in {0, 1}):
                raise ValueError("股票代码无效")
            identity = (market, symbol)
            if identity in identities:
                raise ValueError("股票行情重复")
            identities.add(identity)
            price, previous = item.get("f2"), item.get("f18")
            # Delisted/suspended records without valid quotes are not samples.
            if not _number(price) or price <= 0 or not _number(previous) or previous <= 0:
                continue
            change, epoch = item.get("f3"), item.get("f124")
            if not _number(change) or change < -100 or not _number(epoch) or epoch <= 0:
                raise ValueError("有效报价缺少涨跌幅或行情时间")
            timestamp = datetime.fromtimestamp(epoch, _TIMEZONE)
            if timestamp.date() != reference.date():
                raise ValueError("个股行情与当前交易日不一致")
            changes.append(change)
            timestamps.append(timestamp)
        if not changes:
            raise ValueError("没有有效的全A个股涨跌幅")
        timestamp = max(timestamps)
        effective = reference
        if (reference.hour, reference.minute) >= (15, 0):
            effective = reference.replace(hour=15, minute=0, second=0, microsecond=0)
        elif (11, 30) <= (reference.hour, reference.minute) < (13, 0):
            effective = reference.replace(hour=11, minute=30, second=0, microsecond=0)
        if (timestamp - reference).total_seconds() > 90:
            raise ValueError("全A行情时间超前")
        if (effective - timestamp).total_seconds() > 180:
            raise ValueError("全A行情已超过3分钟未更新")
        # f3 is already a percentage; every stock contributes exactly once.
        return MarketAverage(fsum(changes) / len(changes), len(changes), timestamp)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as error:
        raise MarketDataError(f"全A平均涨跌幅无效：{error}") from error


def fetch_market_average(timeout_seconds: float, reference: datetime | None) -> MarketAverage:
    request = Request(_URL, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/",
    })
    with urlopen(request, timeout=min(timeout_seconds, 5.0)) as response:
        if not 200 <= response.status < 300:
            raise MarketDataError(f"全A平均涨跌幅 HTTP 状态码：{response.status}")
        payload = json.loads(response.read().decode("utf-8"))
    return _parse_market_average(payload, reference)

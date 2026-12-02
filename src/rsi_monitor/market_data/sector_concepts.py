"""同花顺行业、概念题材及其分时行情。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from html import unescape
import json
from math import isfinite
import re
from threading import Lock
from time import monotonic
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError


_TZ = ZoneInfo("Asia/Shanghai")
_F10 = "https://basic.10jqka.com.cn/"
_QUOTE = "https://d.10jqka.com.cn/v6/time/"


@dataclass(frozen=True)
class SectorSeries:
    name: str
    code: str
    is_industry: bool
    points: tuple[tuple[datetime, float], ...]
    change_percent: float | None
    previous_close: float | None


@dataclass(frozen=True)
class SectorSnapshot:
    symbol: str
    industry: str
    concepts: tuple[str, ...]
    sectors: tuple[SectorSeries, ...]
    stock_points: tuple[tuple[datetime, float], ...]
    stock_previous_close: float | None
    fetched_at: datetime


def _read(url: str, timeout: float, *, referer: str, encoding: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode(encoding)


def _parse_industry(html: str) -> tuple[str, str]:
    match = re.search(r'<p[^>]*class="threecate[^"]*"[^>]*>\s*三级行业分类：\s*<span[^>]*>([^<]+)', html)
    board = re.search(r'/list/field/0?(\d{6})/', html)
    if match is None:
        return "", ""
    parts = unescape(match.group(1)).split("（", 1)[0].strip().split(" -- ")
    industry = parts[1].strip("Ⅱ ") if len(parts) > 1 else parts[0].strip()
    return industry, board.group(1) if board else ""


def _parse_concepts(html: str) -> tuple[tuple[str, str], ...]:
    matches = re.findall(r'<td\s+class="gnName"\s+clid="(\d{6})"[^>]*>(.*?)</td>', html, flags=re.S)
    return tuple(dict.fromkeys(
        (code, unescape(re.sub(r"<[^>]*>", "", name)).strip())
        for code, name in matches
        if name.strip()
    ))


def _positive_number(value: object) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if isfinite(parsed) and parsed > 0 else None


def _parse_series(payload: str, key: str, is_industry: bool) -> SectorSeries:
    wrapper = re.fullmatch(r"quotebridge_v6_time_" + re.escape(key) + r"_last\((.*)\)\s*;?\s*", payload, flags=re.S)
    if wrapper is None:
        raise ValueError("同花顺分时格式无效")
    row = json.loads(wrapper.group(1))[key]
    day = datetime.strptime(row["date"], "%Y%m%d").replace(tzinfo=_TZ)
    points = {}
    for entry in row["data"].split(";"):
        values = entry.split(",")
        if len(values) < 2 or not re.fullmatch(r"\d{4}", values[0]):
            continue
        price = _positive_number(values[1])
        if price is None:
            continue
        try:
            timestamp = day.replace(hour=int(values[0][:2]), minute=int(values[0][2:]))
        except ValueError:
            continue
        minute = timestamp.hour * 60 + timestamp.minute
        if 570 <= minute <= 690 or 780 <= minute <= 900:
            points[timestamp] = price
    if not points:
        raise ValueError("同花顺分时行情为空")
    ordered = tuple(sorted(points.items()))
    previous_close = _positive_number(row.get("pre"))
    change = (ordered[-1][1] / previous_close - 1) * 100 if previous_close else None
    return SectorSeries(str(row["name"]), key.split("_", 1)[1], is_industry, ordered, change, previous_close)


class SectorConceptProvider:
    """Fetch membership daily and reuse recent minute data across stocks."""

    def __init__(self, timeout_seconds: float = 3.0) -> None:
        self._timeout = timeout_seconds
        self._lock = Lock()
        self._membership: dict[str, tuple[float, str, str, tuple[tuple[str, str], ...]]] = {}
        self._series: dict[str, tuple[float, SectorSeries]] = {}

    def _page(self, symbol: str, name: str) -> str:
        return _read(f"{_F10}{symbol}/{name}.html", self._timeout, referer=_F10, encoding="gb18030")

    def _fetch_membership(self, symbol: str) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        now = monotonic()
        with self._lock:
            cached = self._membership.get(symbol)
        if cached and cached[0] > now:
            return cached[1:]
        industry = industry_code = ""
        concepts: tuple[tuple[str, str], ...] = ()
        failed = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            field = pool.submit(self._page, symbol, "field")
            concept = pool.submit(self._page, symbol, "concept")
            try:
                industry, industry_code = _parse_industry(field.result())
                failed |= not bool(industry)
            except (OSError, UnicodeError, ValueError):
                failed = True
            try:
                content = concept.result()
                concepts = _parse_concepts(content)
                failed |= not bool(concepts) and "gnContent" not in content
            except (OSError, UnicodeError, ValueError):
                failed = True
        if not industry and not concepts and cached:
            industry, industry_code, concepts = cached[1:]
        if not industry and not concepts:
            raise MarketDataError(f"{symbol} 的行业及概念数据不可用")
        with self._lock:
            self._membership[symbol] = (now + (30 if failed else 86400), industry, industry_code, concepts)
        return industry, industry_code, concepts

    def _fetch_series(self, key: str, is_industry: bool = False) -> SectorSeries | None:
        now = monotonic()
        with self._lock:
            cached = self._series.get(key)
        if cached and cached[0] > now:
            return cached[1]
        try:
            payload = _read(f"{_QUOTE}{key}/last.js", self._timeout, referer="https://q.10jqka.com.cn/", encoding="utf-8")
            series = _parse_series(payload, key, is_industry)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError):
            return None
        with self._lock:
            self._series[key] = (now + 15, series)
        return series

    def fetch(self, symbol: str) -> SectorSnapshot:
        now = datetime.now(_TZ)
        if not re.fullmatch(r"(?:00|30|60|68|43|83|87|88|92)\d{4}", symbol):
            return SectorSnapshot(symbol, "", (), (), (), None, now)
        market = "17" if symbol.startswith(("60", "68")) else "33" if symbol.startswith(("00", "30")) else "hs"
        with ThreadPoolExecutor(max_workers=8) as pool:
            stock_request = pool.submit(self._fetch_series, f"{market}_{symbol}")
            industry, industry_code, concepts = self._fetch_membership(symbol)
            boards = [(industry_code, True)] if industry_code else []
            boards.extend((code, False) for code, _ in concepts)
            requests = [pool.submit(self._fetch_series, f"bk_{code}", is_industry) for code, is_industry in boards]
            stock = stock_request.result()
            sectors = tuple(series for request in requests if (series := request.result()) is not None)
        if stock is None:
            return SectorSnapshot(symbol, industry, tuple(name for _, name in concepts), sectors, (), None, now)
        # Align actual trading dates before comparing intraday returns.
        sectors = tuple(series for series in sectors if series.points[-1][0].date() == stock.points[-1][0].date())
        return SectorSnapshot(symbol, industry, tuple(name for _, name in concepts), sectors,
                              stock.points, stock.previous_close, datetime.now(_TZ))

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import isfinite
from statistics import StatisticsError, correlation
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError
if TYPE_CHECKING:
    from rsi_monitor.market_data.sector_concepts import SectorSeries


_TIMEZONE = ZoneInfo("Asia/Shanghai")
_STEP = timedelta(minutes=3)
_MIN_SAMPLES = 8
_MIN_CORRELATION = 0.40
_MIN_CHANGE_PERCENT = 0.10


@dataclass(frozen=True)
class SectorLinkage:
    sector: SectorSeries
    correlation: float
    score: float
    stock_change_percent: float
    sector_change_percent: float
    samples: int


@dataclass(frozen=True)
class SectorOverview:
    symbol: str
    industry: str | None
    linkage: str | None
    change_percent: float | None
    tooltip: str


def _prices(points: Sequence[tuple[datetime, float]]) -> dict[datetime, float]:
    prices = {}
    for timestamp, price in points:
        timestamp = (
            timestamp.astimezone(_TIMEZONE) if timestamp.tzinfo else timestamp.replace(tzinfo=_TIMEZONE)
        ).replace(second=0, microsecond=0)
        if (
            isfinite(price) and price > 0
            and (time(9, 30) <= timestamp.time() <= time(11, 30) or time(13) <= timestamp.time() <= time(15))
        ):
            prices[timestamp] = price
    return prices


def _change(prices: dict[datetime, float], start: datetime, end: datetime, previous_close: float | None) -> float:
    baseline = previous_close if previous_close is not None and isfinite(previous_close) and previous_close > 0 else prices[start]
    return (prices[end] / baseline - 1) * 100


def _rank_one(
    stock: dict[datetime, float],
    latest: datetime,
    previous_close: float | None,
    sector: SectorSeries,
) -> SectorLinkage | None:
    prices = _prices(sector.points)
    common = sorted(stock.keys() & prices.keys())
    if not common or latest - common[-1] > timedelta(minutes=5):
        return None
    stock_change = _change(stock, common[0], common[-1], previous_close)
    sector_change = _change(prices, common[0], common[-1], sector.previous_close)
    if (
        stock_change * sector_change <= 0
        or min(abs(stock_change), abs(sector_change)) < _MIN_CHANGE_PERCENT
    ):
        return None

    consecutive = set(common[-121:])
    stock_returns: list[float] = []
    sector_returns: list[float] = []
    for end in sorted(consecutive):
        start = end - _STEP
        if end.minute % 3 or start not in consecutive:
            continue
        stock_returns.append(stock[end] / stock[start] - 1)
        sector_returns.append(prices[end] / prices[start] - 1)
    if len(stock_returns) < _MIN_SAMPLES:
        return None
    try:
        coefficient = correlation(stock_returns, sector_returns)
    except StatisticsError:
        return None
    if not isfinite(coefficient) or coefficient < _MIN_CORRELATION:
        return None
    agreement = sum(
        stock_return * sector_return > 0 for stock_return, sector_return in zip(stock_returns, sector_returns)
    ) / len(stock_returns)
    if agreement < 0.55:
        return None
    score = 0.8 * coefficient + 0.2 * agreement
    return SectorLinkage(sector, coefficient, score, stock_change, sector_change, len(stock_returns))


def rank_sector_linkage(
    stock_points: Sequence[tuple[datetime, float]],
    candidates: Sequence[SectorSeries],
    *,
    stock_previous_close: float | None = None,
) -> tuple[SectorLinkage, ...]:
    """Rank same-direction sectors by aligned three-minute return co-movement."""
    stock = _prices(stock_points)
    if not stock:
        return ()
    latest = max(stock)
    stock = {stamp: price for stamp, price in stock.items() if stamp.date() == latest.date()}
    results = [
        result for sector in candidates
        if (result := _rank_one(stock, latest, stock_previous_close, sector)) is not None
    ]
    return tuple(sorted(results, key=lambda item: (-item.score, -abs(item.sector_change_percent), item.sector.name)))


class SectorLinkageProvider:
    def __init__(self, timeout_seconds: float = 3.0, *, source=None) -> None:
        if source is None:
            from rsi_monitor.market_data.sector_concepts import SectorConceptProvider
            source = SectorConceptProvider(timeout_seconds)
        self._source = source

    def fetch(self, symbol: str) -> SectorOverview:
        try:
            snapshot = self._source.fetch(symbol)
        except (MarketDataError, OSError, ValueError):
            return SectorOverview(symbol, None, None, None, "行业及概念行情暂不可用")
        industry = snapshot.industry or None
        lines = [
            f"所属行业：{industry or '暂无'}",
            f"同花顺概念：{'、'.join(snapshot.concepts) or '暂无'}",
        ]
        ranked = rank_sector_linkage(
            snapshot.stock_points, snapshot.sectors, stock_previous_close=snapshot.stock_previous_close,
        )
        if ranked:
            for entry in ranked[:3]:
                lines.append(
                    f"{entry.sector.name} {entry.sector_change_percent:+.2f}% · 分时相关系数 {entry.correlation:.2f}"
                )
            lines.append("联动按近120个有效分钟内的三分钟收益率相关性与同向程度筛选")
        else:
            lines.append("暂无达到条件的同向分时联动板块")
        stock_prices = _prices(snapshot.stock_points)
        if stock_prices:
            lines.append(f"分时日期：{max(stock_prices):%Y-%m-%d %H:%M}")
        if not ranked:
            return SectorOverview(symbol, industry, None, None, "\n".join(lines))
        strongest = ranked[0]
        return SectorOverview(
            symbol, industry, strongest.sector.name, strongest.sector_change_percent, "\n".join(lines),
        )

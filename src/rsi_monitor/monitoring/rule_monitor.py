from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, time as clock_time, timedelta
import logging
from time import monotonic

from rsi_monitor.market_data.base import (
    ChartMarketDataProvider,
    ChartSeries,
    MarketBar,
    MarketDataError,
    MarketDataProvider,
    MarketQuote,
)
from rsi_monitor.market_data.live_series import apply_live_quote
from rsi_monitor.monitoring.rules import RuleMatch, RuleState, WatchRule, evaluate_rule


@dataclass
class _PeriodCache:
    source: ChartSeries | None
    live: ChartSeries | None
    next_fetch: float
    cutoff: datetime


class RuleMonitor:
    """Evaluate one symbol's configured rules on the existing quote worker."""

    def __init__(self, provider: MarketDataProvider, rules: Sequence[WatchRule]) -> None:
        self.rules = tuple(rules)
        self._provider = provider
        self._by_period: dict[str, list[WatchRule]] = {}
        for rule in self.rules:
            if not rule.enabled:
                continue
            period = rule.period
            if period == "quote" and rule.indicator == "speed_3m":
                period = "1min"
            elif period.endswith("m"):
                period += "in"
            self._by_period.setdefault(period, []).append(rule)
        self._cache: dict[str, _PeriodCache] = {}
        self._states: dict[str, RuleState] = {}
        self._confirmed: dict[str, datetime] = {}
        self._emitted: dict[str, datetime] = {}
        self._last_quote: MarketQuote | None = None
        self._logger = logging.getLogger(__name__)

    def pause(self) -> None:
        self._states.clear()
        self._confirmed.clear()
        self._last_quote = None
        for entry in self._cache.values():
            entry.live = entry.source

    def update(self, quote: MarketQuote) -> list[tuple[WatchRule, RuleMatch]]:
        timestamp = _evaluation_time(quote)
        if (
            not self._by_period
            or timestamp is None
            or (self._last_quote is not None and quote.timestamp < self._last_quote.timestamp)
        ):
            return []
        matches: list[tuple[WatchRule, RuleMatch]] = []
        for period, rules in self._by_period.items():
            if period == "quote":
                for rule in rules:
                    if quote.is_trading:
                        self._evaluate(rule, (), quote, matches)
                continue

            cutoff = _close_cutoff(period, timestamp)
            if not quote.is_trading and not any(rule.timing == "close" for rule in rules):
                continue
            entry = self._refresh(period, cutoff, quote.symbol)
            if entry.source is None:
                for rule in rules:
                    self._states.pop(rule.id, None)
                continue
            if (
                quote.is_trading
                and entry.live is not None
                and any(rule.timing == "live" for rule in rules)
            ):
                # The newly fetched chart already contains trades before this quote.
                previous = self._last_quote if entry.live is not entry.source else None
                entry.live = apply_live_quote(entry.live, quote, previous)
                if period == "day" and entry.live.bars[-1].timestamp.date() == quote.timestamp.date():
                    latest = entry.live.bars[-1]
                    latest = replace(
                        latest,
                        volume=quote.cumulative_volume if quote.cumulative_volume is not None else latest.volume,
                        amount=quote.cumulative_amount if quote.cumulative_amount is not None else latest.amount,
                    )
                    entry.live = replace(entry.live, bars=(*entry.live.bars[:-1], latest))
            completed = tuple(bar for bar in entry.source.bars if bar.timestamp <= cutoff)
            for rule in rules:
                if rule.timing == "close":
                    if completed:
                        self._evaluate(rule, completed, quote, matches, confirmed=True)
                elif quote.is_trading and entry.live is not None:
                    self._evaluate(rule, entry.live.bars, quote, matches)
        if quote.is_trading:
            self._last_quote = quote
        return matches

    def _refresh(self, period: str, cutoff: datetime, symbol: str) -> _PeriodCache:
        current = self._cache.get(period)
        now = monotonic()
        if current is not None and now < current.next_fetch and cutoff == current.cutoff:
            return current
        series = None
        if isinstance(self._provider, ChartMarketDataProvider):
            try:
                candidate = self._provider.fetch_chart_series(period, 120)
                if not candidate.is_stale and candidate.bars:
                    series = candidate
            except MarketDataError as error:
                self._logger.warning("%s %s 盯盘历史数据加载失败：%s", symbol, period, error)
        current = _PeriodCache(series, series, now + 30, cutoff)
        self._cache[period] = current
        return current

    def _evaluate(
        self,
        rule: WatchRule,
        bars: Sequence[MarketBar],
        quote: MarketQuote,
        matches: list[tuple[WatchRule, RuleMatch]],
        *,
        confirmed: bool = False,
    ) -> None:
        stamp = bars[-1].timestamp if bars and rule.period != "quote" else None
        previous_confirmed = self._confirmed.get(rule.id)
        if confirmed and stamp is not None:
            if previous_confirmed is not None and stamp <= previous_confirmed:
                return
            self._confirmed[rule.id] = stamp
        match, state = evaluate_rule(rule, bars, quote, self._states.get(rule.id))
        self._states[rule.id] = state
        if match is None or (stamp is not None and stamp == self._emitted.get(rule.id)):
            return
        if stamp is not None:
            self._emitted[rule.id] = stamp
        matches.append((rule, match))


def _evaluation_time(quote: MarketQuote) -> datetime | None:
    if quote.is_stale or quote.timestamp.time() < clock_time(9, 30):
        return None
    if quote.is_trading:
        return quote.timestamp
    now = datetime.now(quote.timestamp.tzinfo)
    if now.date() != quote.timestamp.date() or now.weekday() >= 5:
        return None
    for close in (clock_time(11, 30), clock_time(15, 0)):
        boundary = datetime.combine(now.date(), close, now.tzinfo)
        tolerance = timedelta(minutes=5)
        if boundary <= now <= boundary + tolerance and quote.timestamp >= boundary - tolerance:
            return boundary
    return None


def _close_cutoff(period: str, timestamp: datetime) -> datetime:
    midnight = timestamp.replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = midnight + timedelta(hours=15)
    if period.endswith("min"):
        minutes = int(period.removesuffix("min"))
        for start, end in ((13 * 60, 15 * 60), (9 * 60 + 30, 11 * 60 + 30)):
            elapsed = int((timestamp - midnight).total_seconds() // 60)
            completed = (min(elapsed, end) - start) // minutes
            if completed >= 1:
                return midnight + timedelta(minutes=start + completed * minutes)
        return midnight
    if period == "day":
        return end_of_day if timestamp >= end_of_day else midnight - timedelta(microseconds=1)
    if period == "week":
        if timestamp.weekday() == 4 and timestamp >= end_of_day:
            return end_of_day
        return midnight - timedelta(days=timestamp.weekday(), microseconds=1)
    last_day = monthrange(timestamp.year, timestamp.month)[1]
    last_weekday = end_of_day.replace(day=last_day)
    while last_weekday.weekday() > 4:
        last_weekday -= timedelta(days=1)
    if timestamp >= last_weekday:
        return end_of_day
    return midnight.replace(day=1) - timedelta(microseconds=1)

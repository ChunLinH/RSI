"""Reuse full-history indicator values while the chart viewport moves."""

from datetime import datetime, time as clock_time
from functools import cached_property

from rsi_monitor.indicators.nine_turn import calculate_chart_nine_turn_series
from rsi_monitor.indicators.series import (
    calculate_kdj_series,
    calculate_macd_series,
    calculate_rsi_series,
    calculate_sma_series,
)
from rsi_monitor.market_data.base import MarketBar


def intraday_time_ratio(timestamp: datetime, auction_width: float = 0.0) -> float:
    current = timestamp.time()
    seconds = timestamp.hour * 3600 + timestamp.minute * 60 + timestamp.second
    if current < clock_time(9, 30):
        auction_seconds = max(seconds - (9 * 3600 + 15 * 60), 0)
        return min(auction_seconds / 600, 1) * auction_width
    if current <= clock_time(11, 30):
        trading_seconds = seconds - (9 * 3600 + 30 * 60)
    elif current < clock_time(13):
        trading_seconds = 2 * 3600
    else:
        trading_seconds = 2 * 3600 + seconds - 13 * 3600
    normal_ratio = min(trading_seconds / (4 * 3600), 1.0)
    return auction_width + normal_ratio * (1 - auction_width)


class ChartCalculations:
    def __init__(self, bars: tuple[MarketBar, ...]) -> None:
        # MarketBar and its tuple are immutable. The panel replaces this cache
        # when the tuple changes, without hashing all of history on each frame.
        self.bars = bars
        self._nine_turn: dict[str, tuple[int | None, ...]] = {}

    @cached_property
    def closes(self) -> tuple[float, ...]:
        return tuple(bar.close for bar in self.bars)

    @cached_property
    def price_bounds(self) -> tuple[float, float]:
        return min(bar.low for bar in self.bars), max(bar.high for bar in self.bars)

    @cached_property
    def moving_averages(self) -> dict[int, tuple[float | None, ...]]:
        return {period: calculate_sma_series(self.closes, period) for period in (5, 10, 20, 60)}

    @cached_property
    def rsi(self) -> tuple[float | None, ...]:
        return calculate_rsi_series(self.closes, 6)

    @cached_property
    def macd(self) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
        return calculate_macd_series(self.closes)

    @cached_property
    def kdj(self) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
        return calculate_kdj_series(
            tuple(bar.high for bar in self.bars),
            tuple(bar.low for bar in self.bars),
            self.closes,
        )

    def nine_turn(self, period: str) -> tuple[int | None, ...]:
        if period not in self._nine_turn:
            self._nine_turn[period] = calculate_chart_nine_turn_series(self.bars, period)
        return self._nine_turn[period]

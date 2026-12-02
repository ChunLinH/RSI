from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketQuote
from rsi_monitor.market_data.watchlist_intraday import (
    merge_watchlist_intraday,
    update_watchlist_intraday,
    watchlist_minute_end,
)


_TIMEZONE = ZoneInfo("Asia/Shanghai")
_SYMBOL = "159952"


def _at(hour: int, minute: int, second: int = 0, day: int = 2) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=_TIMEZONE)


def _bar(at: datetime, price: float) -> MarketBar:
    return MarketBar(at, price, price, price, price, 0)


def _series(*bars: MarketBar) -> ChartSeries:
    return ChartSeries(_SYMBOL, _SYMBOL, "intraday", bars, previous_close=2.1)


@pytest.mark.parametrize(
    ("quote_time", "label"),
    (
        (_at(9, 30), _at(9, 31)),
        (_at(10, 36, 44), _at(10, 37)),
        (_at(11, 29, 59), _at(11, 30)),
        (_at(11, 30), _at(11, 30)),
        (_at(13, 0), _at(13, 1)),
        (_at(14, 59, 59), _at(15, 0)),
        (_at(15, 0), _at(15, 0)),
    ),
)
def test_uses_tencent_minute_end_labels(quote_time: datetime, label: datetime) -> None:
    assert watchlist_minute_end(quote_time) == label


def test_updates_same_minute_and_appends_next_minute() -> None:
    series = _series(_bar(_at(9, 31), 2.2))
    quote = MarketQuote(_SYMBOL, 2.24, _at(9, 30, 18).astimezone(timezone.utc))
    updated = update_watchlist_intraday(series, quote)
    assert len(updated.bars) == 1
    assert updated.bars[-1].timestamp == _at(9, 31)
    assert updated.bars[-1].close == 2.24

    next_quote = replace(quote, price=2.25, timestamp=_at(9, 31, 1))
    updated = update_watchlist_intraday(updated, next_quote, quote)
    assert len(updated.bars) == 2
    assert updated.bars[-1].timestamp == _at(9, 32)
    assert updated.bars[-1].close == 2.25


@pytest.mark.parametrize(
    "quote",
    (
        MarketQuote(_SYMBOL, 2.24, _at(9, 45, day=1)),
        MarketQuote(_SYMBOL, 2.24, _at(9, 45, day=3)),
        MarketQuote(_SYMBOL, 2.24, _at(9, 29)),
        MarketQuote(_SYMBOL, 2.24, _at(12, 1)),
        MarketQuote(_SYMBOL, 2.24, _at(15, 0, 1)),
        MarketQuote(_SYMBOL, 2.24, _at(10, 1), is_stale=True),
        MarketQuote(_SYMBOL, 2.24, _at(10, 1), is_trading=False),
        MarketQuote(_SYMBOL, float("nan"), _at(10, 1)),
        MarketQuote("000001", 2.24, _at(10, 1)),
    ),
)
def test_keeps_line_when_quote_cannot_be_applied(quote: MarketQuote) -> None:
    series = _series(_bar(_at(9, 30), 2.2))
    assert update_watchlist_intraday(series, quote) is series


def test_ignores_quotes_arriving_out_of_order_in_same_minute() -> None:
    series = _series(_bar(_at(10, 1), 2.2))
    previous = MarketQuote(_SYMBOL, 2.24, _at(10, 0, 34))
    updated = update_watchlist_intraday(series, previous)
    late = replace(previous, price=2.18, timestamp=_at(10, 0, 31))
    assert update_watchlist_intraday(updated, late, previous) is updated


def test_refresh_recovers_missing_minutes_and_keeps_latest_quote() -> None:
    first = _bar(_at(9, 30), 2.2)
    missing = _bar(_at(9, 31), 2.22)
    prior_tail = _bar(_at(9, 32), 2.23)
    incoming = _series(first, missing, prior_tail)

    quote = MarketQuote(_SYMBOL, 2.24, _at(9, 31, 12))
    current = update_watchlist_intraday(_series(first, prior_tail), quote)
    merged = merge_watchlist_intraday(current, incoming, latest_quote=quote)
    assert [bar.close for bar in merged.bars] == [2.2, 2.22, 2.24]

    next_quote = replace(quote, price=2.25, timestamp=_at(9, 32, 2))
    current = update_watchlist_intraday(merged, next_quote, quote)
    final = merge_watchlist_intraday(current, incoming, latest_quote=next_quote)
    assert [bar.close for bar in final.bars] == [2.2, 2.22, 2.23, 2.25]


def test_refresh_preserves_fresh_bars_during_cached_fallback() -> None:
    current = _series(_bar(_at(9, 30), 2.2), _bar(_at(9, 32), 2.24))
    incoming = replace(
        _series(_bar(_at(9, 31), 2.22), _bar(_at(9, 32), 2.23)), is_stale=True
    )
    merged = merge_watchlist_intraday(current, incoming)
    assert [bar.close for bar in merged.bars] == [2.2, 2.22, 2.24]
    assert not merged.is_stale


def test_refresh_replaces_old_trading_day_and_rejects_delayed_history() -> None:
    yesterday = _series(_bar(_at(15, 0, day=1), 2.1))
    today = _series(_bar(_at(9, 30), 2.2))
    assert merge_watchlist_intraday(yesterday, today) is today
    assert merge_watchlist_intraday(today, yesterday) is today


def test_keeps_history_when_delayed_quote_maps_to_an_older_minute() -> None:
    series = _series(_bar(_at(10, 37), 2.2))
    quote = MarketQuote(_SYMBOL, 2.18, _at(10, 35, 59))
    assert update_watchlist_intraday(series, quote) is series


def test_missing_reference_price_can_be_set_by_same_day_after_hours_quote() -> None:
    series = replace(_series(_bar(_at(15, 0), 2.2)), previous_close=None)
    quote = MarketQuote(_SYMBOL, 2.25, _at(15, 30), is_trading=False, previous_close=2.1)
    updated = update_watchlist_intraday(series, quote)
    assert updated.bars == series.bars
    assert updated.previous_close == 2.1

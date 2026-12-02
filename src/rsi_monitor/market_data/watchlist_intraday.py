from dataclasses import replace
from datetime import date, datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import ChartSeries, MarketQuote
from rsi_monitor.market_data.live_series import apply_live_quote


_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _market_time(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=_TIMEZONE)
    return timestamp.astimezone(_TIMEZONE)


def _has_previous_close(series: ChartSeries) -> bool:
    value = series.previous_close
    return value is not None and isfinite(value) and value > 0


def live_watchlist_quote_date(quote: MarketQuote) -> date | None:
    timestamp = _market_time(quote.timestamp)
    if (
        not quote.is_stale and quote.is_trading and isfinite(quote.price) and quote.price > 0
        and timestamp.weekday() < 5
        and (time(9, 30) <= timestamp.time() <= time(11, 30)
             or time(13) <= timestamp.time() <= time(15))
    ):
        return timestamp.date()
    return None


def watchlist_minute_end(timestamp: datetime) -> datetime:
    """Match a Tencent trend point's ending-minute label."""
    minute = _market_time(timestamp).replace(second=0, microsecond=0)
    if minute.time() not in {time(11, 30), time(15)}:
        minute += timedelta(minutes=1)
    if timestamp.tzinfo is None:
        return minute.replace(tzinfo=None)
    return minute.astimezone(timestamp.tzinfo)


def update_watchlist_intraday(
    series: ChartSeries,
    quote: MarketQuote,
    previous_quote: MarketQuote | None = None,
) -> ChartSeries:
    """Update a sparkline from the same day's in-session quote."""
    if series.period != "intraday" or not series.bars or series.symbol != quote.symbol:
        return series
    timestamp = _market_time(quote.timestamp)
    minute_end = watchlist_minute_end(timestamp)
    last_bar = series.bars[-1].timestamp
    latest = _market_time(last_bar)
    if timestamp.date() != latest.date():
        return series

    # A same-day quote can supply the reference line even after the session ends.
    previous_close = quote.previous_close
    if (
        not _has_previous_close(series)
        and previous_close is not None and isfinite(previous_close) and previous_close > 0
    ):
        series = replace(series, previous_close=previous_close)
    if (
        live_watchlist_quote_date(quote) is None
        or minute_end < latest
        or (previous_quote is not None and timestamp < _market_time(previous_quote.timestamp))
    ):
        return series

    # apply_live_quote groups trend points by timestamp, so use the provider label.
    aligned = minute_end.astimezone(last_bar.tzinfo) if last_bar.tzinfo else minute_end.replace(tzinfo=None)
    return apply_live_quote(series, replace(quote, timestamp=aligned), previous_quote)


def merge_watchlist_intraday(
    current: ChartSeries | None,
    incoming: ChartSeries,
    *,
    latest_quote: MarketQuote | None = None,
) -> ChartSeries:
    """Fill gaps from a refreshed history while keeping newer minute samples."""
    merged = incoming
    if (
        current is not None and current.symbol == incoming.symbol
        and current.period == incoming.period == "intraday" and current.bars
    ):
        current_date = _market_time(current.bars[-1].timestamp).date()
        if not incoming.bars:
            return current
        incoming_date = _market_time(incoming.bars[-1].timestamp).date()
        if current_date > incoming_date:
            return current
        if current_date == incoming_date:
            bars = {_market_time(bar.timestamp): bar for bar in current.bars}
            # A cached response can fill older gaps without replacing fresh bars.
            for bar in incoming.bars:
                timestamp = _market_time(bar.timestamp)
                if not incoming.is_stale or timestamp not in bars:
                    bars[timestamp] = bar
            merged = replace(
                incoming,
                bars=tuple(bars[timestamp] for timestamp in sorted(bars)),
                previous_close=(
                    incoming.previous_close if _has_previous_close(incoming) else current.previous_close
                ),
                is_stale=current.is_stale and incoming.is_stale,
            )
    if latest_quote is not None:
        merged = update_watchlist_intraday(merged, latest_quote)
    return merged

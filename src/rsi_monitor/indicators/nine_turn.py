from collections.abc import Sequence
from datetime import datetime, time, timedelta
from math import isfinite

from rsi_monitor.market_data.base import MarketBar


def calculate_nine_turn_series(
    closes: Sequence[float],
    *,
    initial_run_known: bool = False,
) -> tuple[int | None, ...]:
    """Count consecutive closes above/below the close four bars earlier.

    Positive counts mark upward setups; negative counts mark downward setups.
    A completed nine is emitted once per run. No countdown or perfection
    conditions from the full TD Sequential indicator are implied.

    The first run in a history page has no confirmed beginning, so it is
    suppressed until equality or a direction change anchors a new setup.
    A complete intraday opening may explicitly mark that first run as known.
    """
    result: list[int | None] = [None] * len(closes)
    direction = run_length = 0
    run_known = initial_run_known
    for index in range(4, len(closes)):
        close, reference = closes[index], closes[index - 4]
        if not (isfinite(close) and isfinite(reference)):
            direction = run_length = 0
            run_known = False
            continue
        if close == reference:
            direction = run_length = 0
            run_known = True
            continue
        next_direction = 1 if close > reference else -1
        if direction and next_direction != direction:
            run_known = True
        run_length = run_length + 1 if next_direction == direction else 1
        direction = next_direction
        if run_known and run_length <= 9:
            result[index] = direction * run_length
    return tuple(result)


def calculate_chart_nine_turn_series(
    bars: Sequence[MarketBar], period: str,
) -> tuple[int | None, ...]:
    """Keep trend-chart counts within each trading day and skip auctions.

    Minute candlestick charts use their own bars continuously across days.
    Intraday and five-day trend charts instead start at the day's opening
    minute, preserve the lunch break, and stop a run at missing minutes.
    """
    if period not in {"intraday", "five_day"}:
        return calculate_nine_turn_series(tuple(bar.close for bar in bars))

    result: list[int | None] = [None] * len(bars)
    segment: list[tuple[int, MarketBar]] = []

    def finish_segment() -> None:
        if not segment:
            return
        first_time = segment[0][1].timestamp.time().replace(second=0, microsecond=0)
        counts = calculate_nine_turn_series(
            tuple(bar.close for _, bar in segment),
            initial_run_known=first_time in {time(9, 30), time(9, 31)},
        )
        for (index, _), count in zip(segment, counts):
            result[index] = count

    for index, bar in enumerate(bars):
        minute = bar.timestamp.time().replace(second=0, microsecond=0)
        if not (time(9, 30) <= minute <= time(11, 30)
                or time(13) <= minute <= time(15)):
            continue
        if segment and not _consecutive_trading_minutes(segment[-1][1].timestamp, bar.timestamp):
            finish_segment()
            segment.clear()
        segment.append((index, bar))
    finish_segment()
    return tuple(result)


def _consecutive_trading_minutes(previous: datetime, current: datetime) -> bool:
    previous = previous.replace(second=0, microsecond=0)
    current = current.replace(second=0, microsecond=0)
    return previous.date() == current.date() and (
        current - previous == timedelta(minutes=1)
        or (previous.time() == time(11, 30)
            and current.time() in {time(13), time(13, 1)})
    )

import pytest
from dataclasses import replace
from datetime import datetime, timedelta

from rsi_monitor.indicators.nine_turn import (
    calculate_chart_nine_turn_series,
    calculate_nine_turn_series,
)
from rsi_monitor.market_data.base import MarketBar


@pytest.mark.parametrize("closes", ([], [1], [1, 2, 3, 4]))
def test_short_history_has_no_setup(closes) -> None:
    assert calculate_nine_turn_series(closes) == (None,) * len(closes)


@pytest.mark.parametrize("direction", (1, -1))
def test_nine_follows_a_known_start_and_does_not_repeat(direction) -> None:
    closes = [100] * 5 + [100 + direction * index for index in range(1, 26)]

    values = calculate_nine_turn_series(closes)

    assert values[:5] == (None,) * 5
    assert values[5:14] == tuple(direction * count for count in range(1, 10))
    assert values[14:] == (None,) * 16
    assert values.count(direction * 9) == 1


@pytest.mark.parametrize("direction", (1, -1))
def test_unknown_continuous_run_cannot_create_a_false_nine_when_paged(direction) -> None:
    full = [direction * index for index in range(40)]
    tail = full[20:]

    assert calculate_nine_turn_series(full) == (None,) * len(full)
    assert calculate_nine_turn_series(tail) == (None,) * len(tail)


def test_direction_change_starts_a_new_opposite_setup() -> None:
    closes = [10, 10, 10, 10, 11, 12, 13, 14, 9, 8, 7, 6, 5, 4, 3, 2, 1]

    assert calculate_nine_turn_series(closes) == (
        None, None, None, None, None, None, None, None,
        -1, -2, -3, -4, -5, -6, -7, -8, -9,
    )


def test_equal_close_anchors_a_new_setup() -> None:
    closes = [10, 10, 10, 10, 11, 12, 13, 14, 11, 15]

    assert calculate_nine_turn_series(closes)[4:] == (None, None, None, None, None, 1)
    assert calculate_nine_turn_series([10] * 20) == (None,) * 20


def test_a_completed_setup_can_restart_only_after_the_condition_breaks() -> None:
    closes = [100] * 5 + list(range(101, 114))
    closes.extend((closes[-4], 300))

    values = calculate_nine_turn_series(closes)

    assert values[13:19] == (9, None, None, None, None, None)
    assert values[-1] == 1


@pytest.mark.parametrize("invalid", (float("nan"), float("inf"), -float("inf")))
def test_invalid_comparison_leaves_the_next_run_unknown_until_anchored(invalid) -> None:
    closes = [0] * 5 + list(range(1, 16))
    closes[9] = invalid
    closes[14] = closes[10]

    values = calculate_nine_turn_series(closes)

    assert values[5:9] == (1, 2, 3, 4)
    assert values[9:15] == (None,) * 6
    assert values[15:] == (1, 2, 3, 4, 5)


def test_negative_adjusted_prices_use_the_same_comparison_rule() -> None:
    assert calculate_nine_turn_series([-20] * 5 + list(range(-19, -10)))[-1] == 9
    assert calculate_nine_turn_series([-1] * 5 + list(range(-2, -11, -1)))[-1] == -9


def test_prepend_history_preserves_counts_after_an_existing_reset() -> None:
    closes = [20] * 8 + [10] * 4 + list(range(11, 23))
    prefix = list(range(50, 70))

    original = calculate_nine_turn_series(closes)
    extended = calculate_nine_turn_series(prefix + closes)[len(prefix):]

    assert extended[4:] == original[4:]
    assert extended[12:21] == tuple(range(1, 10))


def test_live_final_close_is_recalculated_without_latching_a_nine() -> None:
    closes = [10] * 5 + list(range(11, 20))
    assert calculate_nine_turn_series(closes)[-1] == 9

    closes[-1] = closes[-5]
    assert calculate_nine_turn_series(closes)[-1] is None

    closes[-1] = 1
    assert calculate_nine_turn_series(closes)[-1] == -1


def minute_bars(closes, start=datetime(2026, 11, 9, 9, 30)):
    return tuple(
        MarketBar(start + timedelta(minutes=index), close, close, close, close, 100)
        for index, close in enumerate(closes)
    )


@pytest.mark.parametrize("direction", (1, -1))
def test_known_opening_run_can_complete_nine_without_a_prior_reversal(direction):
    closes = [100 + direction * index for index in range(14)]

    assert calculate_nine_turn_series(closes, initial_run_known=True) == (
        *(None,) * 4, *(direction * count for count in range(1, 10)), None,
    )
    assert calculate_nine_turn_series(closes) == (None,) * len(closes)


@pytest.mark.parametrize("period", ("intraday", "five_day"))
def test_intraday_counts_restart_each_day_and_never_compare_yesterdays_minutes(period):
    first = minute_bars(range(100, 113))
    second = minute_bars(range(50, 37, -1), datetime(2026, 11, 10, 9, 30))

    counts = calculate_chart_nine_turn_series(first + second, period)

    assert counts[12] == 9
    assert counts[13:17] == (None,) * 4
    assert counts[17:] == tuple(range(-1, -10, -1))


def test_opening_auction_snapshots_keep_empty_counts_and_do_not_shift_regular_counts():
    regular = minute_bars(range(100, 113))
    auction = minute_bars(range(200, 211), datetime(2026, 11, 9, 9, 15))

    counts = calculate_chart_nine_turn_series(auction + regular, "intraday")

    assert counts[:len(auction)] == (None,) * len(auction)
    assert counts[len(auction):] == calculate_chart_nine_turn_series(regular, "intraday")
    assert counts[-1] == 9


@pytest.mark.parametrize("opening_minute", (30, 31))
def test_both_opening_minute_timestamp_conventions_have_a_known_start(opening_minute):
    bars = minute_bars(range(100, 113), datetime(2026, 11, 9, 9, opening_minute))
    assert calculate_chart_nine_turn_series(bars, "intraday")[-1] == 9


@pytest.mark.parametrize("afternoon_minute", (0, 1))
def test_lunch_break_preserves_an_anchored_run(afternoon_minute):
    morning = minute_bars([100] * 5 + list(range(101, 109)),
                          datetime(2026, 11, 9, 11, 18))
    afternoon = minute_bars([109], datetime(2026, 11, 9, 13, afternoon_minute))

    counts = calculate_chart_nine_turn_series(morning + afternoon, "intraday")

    assert counts[-2:] == (8, 9)


def test_partial_intraday_history_does_not_fabricate_a_nine_at_its_left_edge():
    bars = minute_bars(range(100, 120), datetime(2026, 11, 9, 10))
    assert calculate_chart_nine_turn_series(bars, "intraday") == (None,) * len(bars)


def test_missing_minute_breaks_the_run_and_restarts_with_an_unknown_left_edge():
    full = minute_bars(range(100, 130))
    bars = full[:8] + full[9:]

    counts = calculate_chart_nine_turn_series(bars, "intraday")

    assert counts[4:8] == (1, 2, 3, 4)
    assert counts[8:] == (None,) * (len(bars) - 8)


@pytest.mark.parametrize("period", ("1min", "5min", "15min", "day", "week", "month"))
def test_candlestick_periods_keep_their_own_continuous_bar_counts(period):
    first = minute_bars([100] * 5 + list(range(101, 106)))
    second = minute_bars(range(106, 111), datetime(2026, 11, 10, 9, 30))
    bars = first + second

    counts = calculate_chart_nine_turn_series(bars, period)

    assert counts == calculate_nine_turn_series(tuple(bar.close for bar in bars))
    assert counts[13] == 9


def test_intraday_live_final_close_can_retract_a_forming_nine():
    bars = minute_bars(range(100, 113))
    assert calculate_chart_nine_turn_series(bars, "intraday")[-1] == 9

    revised = bars[:-1] + (replace(bars[-1], close=bars[-5].close),)
    assert calculate_chart_nine_turn_series(revised, "intraday")[-1] is None

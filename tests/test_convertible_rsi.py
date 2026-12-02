from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import MarketQuote
from rsi_monitor.market_data import convertible_rsi as scanner_module
from rsi_monitor.market_data.convertible_rsi import T0RsiScanner


_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _fund_row(now, price=104, symbol="sh518880", market_cap=3e9, amplitude=6.25):
    return {"symbol": symbol, "name": "场内基金", "trade": price, "amount": 1_000,
            "quotedate": now.date().isoformat(), "ticktime": now.time().isoformat(),
            "market_cap": market_cap, "amplitude": amplitude}


def test_scan_selects_lowest_strict_rsi_and_updates_the_active_minute():
    now = datetime(2026, 12, 1, 10, 20, 4, tzinfo=_TIMEZONE)
    symbol = "518880"
    other = "159941"
    close_time = now.replace(second=0)

    def history(code):
        prices = [100, 99, 98, 97, 96, 95] if code == symbol else [100, 101, 102, 103, 104, 105]
        completed = [
            MarketQuote(code, price, close_time - timedelta(minutes=5 - i))
            for i, price in enumerate(prices)
        ]
        return completed + [MarketQuote(code, 500, close_time + timedelta(minutes=1))]

    membership_calls = []
    prices = [93, 104]

    def membership(_):
        membership_calls.append(now.date())
        return frozenset({"sh518880", "sz159941", "sh513100"})

    def fund_rows(universe, _):
        assert universe == {"sh518880", "sz159941", "sh513100"}
        return [
            _fund_row(now, prices[0]), _fund_row(now, prices[1], "sz159941"),
            _fund_row(now - timedelta(minutes=1), 1, "sh513100"),
            _fund_row(now, 1, "sh510300"), _fund_row(now, 1, "sh111012"),
        ]

    scanner = T0RsiScanner(fetch_history=history, clock=lambda: now,
                           fetch_fund_symbols=membership, fetch_funds=fund_rows)
    try:
        loading = scanner.fetch()
        assert (loading.status, loading.scanned_count, loading.total_count) == ("loading", 0, 2)
        for future in scanner._pending.values():
            future.result(timeout=3)
        matched = scanner.fetch()
        assert (matched.status, matched.scanned_count, matched.total_count) == ("ready", 2, 2)
        assert matched.entry.symbol == symbol
        assert matched.entry.rsi == 0.0
        assert matched.entry.market_cap == 3e9
        assert matched.entry.amplitude == 6.25
        assert matched.entry.timestamp == now
        assert list(scanner._series[symbol].completed) == [100, 99, 98, 97, 96, 95]

        now += timedelta(seconds=3)
        prices[0] = 96
        recovered = scanner.fetch()
        assert recovered.status == "ready"
        assert recovered.entry is None
        assert list(scanner._series[symbol].completed) == [100, 99, 98, 97, 96, 95]
        assert len(scanner._series[other].completed) == 6

        prices[1] = 1
        etf_match = scanner.fetch()
        assert etf_match.entry.symbol == other and etf_match.entry.rsi < 10
        assert membership_calls == [now.date()]

        now += timedelta(minutes=1)
        prices[0] = 92
        scanner.fetch()
        assert list(scanner._series[symbol].completed) == [100, 99, 98, 97, 96, 95, 96]
    finally:
        scanner.close()


def test_insufficient_history_does_not_block_ready_snapshot():
    now = datetime(2026, 12, 1, 10, 20, 4, tzinfo=_TIMEZONE)
    scanner = T0RsiScanner(fetch_history=lambda _: (), clock=lambda: now,
                           fetch_fund_symbols=lambda _: frozenset({"sh518880"}),
                           fetch_funds=lambda *_: [_fund_row(now)])
    try:
        assert scanner.fetch().status == "loading"
        for future in scanner._pending.values():
            future.result(timeout=3)
        result = scanner.fetch()
        assert (result.status, result.entry, result.scanned_count, result.total_count) == ("ready", None, 0, 1)
    finally:
        scanner.close()


def test_stale_and_closed_are_distinct_from_a_valid_empty_result():
    now = datetime(2026, 12, 1, 10, 20, tzinfo=_TIMEZONE)

    def offline(_symbols, _timeout):
        raise TimeoutError("offline")

    scanner = T0RsiScanner(fetch_fund_symbols=lambda _: frozenset({"sh518880"}),
                           fetch_funds=offline, clock=lambda: now)
    try:
        assert scanner.fetch().status == "stale"
        now = now.replace(hour=12)
        assert scanner.fetch().status == "closed"
    finally:
        scanner.close()


def test_previous_day_fund_quote_does_not_qualify_today():
    now = datetime(2026, 12, 1, 10, 20, tzinfo=_TIMEZONE)
    stale = _fund_row(now - timedelta(days=1))
    assert scanner_module._fresh_quotes([stale], now, frozenset({"sh518880"})) == []


@pytest.mark.parametrize(("market_cap", "amplitude"), [
    (2e9, 6.25), (None, 6.25), (3e9, 4.99), (3e9, 5.0), (3e9, None), (3e9, float("inf")),
])
def test_market_cap_and_amplitude_filters_are_strict(market_cap, amplitude):
    now = datetime(2026, 12, 1, 10, 20, 4, tzinfo=_TIMEZONE)
    fund = _fund_row(now, price=93, market_cap=market_cap, amplitude=amplitude)
    bond = _fund_row(now, price=91, symbol="sh111012")
    bond_fund = _fund_row(now, price=90, symbol="sh551800")
    close_time = now.replace(second=0)

    def history(symbol):
        return [MarketQuote(symbol, 100 - i, close_time - timedelta(minutes=5 - i)) for i in range(6)]

    scanner = T0RsiScanner(fetch_history=history, clock=lambda: now,
                           fetch_fund_symbols=lambda _: frozenset({"sh518880"}),
                           fetch_funds=lambda *_: [fund, bond, bond_fund])
    try:
        initial = scanner.fetch()
        assert (initial.status, initial.entry, initial.total_count) == ("ready", None, 0)
        assert not scanner._pending
        fund.update(market_cap=2e9 + 1, amplitude=5.01)
        assert scanner.fetch().status == "loading"
        assert list(scanner._pending) == ["518880"]
        for future in scanner._pending.values():
            future.result(timeout=3)
        result = scanner.fetch()
        assert result.entry.symbol == "518880"
        assert result.entry.market_cap == 2e9 + 1
        assert result.entry.amplitude == 5.01
        fund["amplitude"] = 5.0
        result = scanner.fetch()
        assert (result.status, result.entry, result.total_count) == ("ready", None, 0)
    finally:
        scanner.close()

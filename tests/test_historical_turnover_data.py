from dataclasses import replace
from datetime import datetime
import json
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.market_data.cache import MarketDataCache
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider


STAMP = datetime(2026, 10, 27, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.mark.parametrize("period", ("day", "week", "month"))
@pytest.mark.parametrize("adjustment", ("qfq", "hfq"))
def test_long_period_turnover_uses_source_percentage_in_either_price_basis(
    monkeypatch, period, adjustment
):
    provider = TencentChinaMarketDataProvider("159558", 3, 1, 0)
    row = ["2026-10-27", "2.442", "2.253", "2.448", "2.250", "14787557.00",
           {}, "7.81", "115807.84", ""]
    payload = {"code": 0, "data": {"sz159558": {
        f"{adjustment}{period}": [row],
    }}}
    monkeypatch.setattr(provider, "_request_json", lambda url: payload)

    latest = provider.fetch_chart_series(period, 240, adjustment)
    historical = provider.fetch_chart_series_before(period, STAMP, 240, adjustment)

    assert latest.bars[0].turnover_rate == 7.81
    assert historical.bars[0].turnover_rate == 7.81
    assert latest.bars[0].amount == pytest.approx(1_158_078_400)
    assert latest.bars[0].close == 2.253


@pytest.mark.parametrize("value, expected", (
    ("7.81", 7.81), ("0", 0), ("122.98", 122.98),
    (None, None), ("", None), ("--", None), ("nan", None),
    ("inf", None), ("-1", None),
))
def test_long_period_optional_turnover_rejects_invalid_source_values(value, expected):
    provider = TencentChinaMarketDataProvider("159558", 3, 1, 0)
    row = ["2026-10-27", "2.442", "2.253", "2.448", "2.250", "14787557.00",
           {}, value, "115807.84", ""]

    assert provider._parse_long_kline_entry(row).turnover_rate == expected


def test_legacy_short_long_period_row_keeps_turnover_unknown():
    provider = TencentChinaMarketDataProvider("159558", 3, 1, 0)
    row = ["2026-10-27", "2.442", "2.253", "2.448", "2.250", "14787557.00"]

    assert provider._parse_long_kline_entry(row).turnover_rate is None


@pytest.mark.parametrize("adjustment", ("qfq", "hfq"))
def test_historical_turnover_round_trips_cache_and_legacy_cache_is_compatible(
    tmp_path, adjustment
):
    cache = MarketDataCache(tmp_path)
    bar = MarketBar(STAMP, 2.442, 2.448, 2.250, 2.253, 14_787_557,
                    1_158_078_400, turnover_rate=7.81)
    series = ChartSeries("159558", "半导体设备ETF易方达", "day", (bar,),
                         adjustment=adjustment, auction_bars=(bar,))
    cache.save_series(series)

    loaded = cache.load_series("159558", "day", adjustment)
    assert loaded.bars == (bar,)
    assert loaded.auction_bars == (bar,)

    suffix = "_hfq" if adjustment == "hfq" else ""
    path = tmp_path / f"159558_day{suffix}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    for item in (*payload["bars"], *payload["auction_bars"]):
        del item["turnover_rate"]
    path.write_text(json.dumps(payload), encoding="utf-8")

    legacy = cache.load_series("159558", "day", adjustment)
    assert legacy.bars == (replace(bar, turnover_rate=None),)
    assert legacy.auction_bars == legacy.bars


@pytest.mark.parametrize("value", (None, "--", -1, float("nan"), float("inf")))
def test_invalid_optional_cached_turnover_does_not_discard_candles(tmp_path, value):
    cache = MarketDataCache(tmp_path)
    bar = MarketBar(STAMP, 2.442, 2.448, 2.250, 2.253, 14_787_557,
                    turnover_rate=7.81)
    cache.save_series(ChartSeries("159558", "ETF", "day", (bar,)))
    path = tmp_path / "159558_day.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["bars"][0]["turnover_rate"] = value
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = cache.load_series("159558", "day")
    assert loaded.bars == (replace(bar, turnover_rate=None),)


@pytest.mark.parametrize("rates, expected", (
    ((7.81, 0, 2.19), 10), ((7.81, None, 2.19), None), ((None, None, None), None),
))
def test_merged_turnover_requires_all_source_periods(rates, expected):
    bars = [MarketBar(STAMP.replace(month=index + 1), 2, 3, 1, 2, 100,
                      turnover_rate=rate) for index, rate in enumerate(rates)]

    merged = TencentChinaMarketDataProvider._aggregate_years(tuple(bars))

    assert len(merged) == 1
    assert merged[0].turnover_rate == expected

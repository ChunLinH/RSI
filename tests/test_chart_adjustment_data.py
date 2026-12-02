from dataclasses import replace
from datetime import datetime
import json
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.indicators.rsi import RsiCalculator
from rsi_monitor.market_data.base import (
    ChartMarketDataProvider, ChartSeries, MarketBar, MarketDataError, MarketQuote,
)
from rsi_monitor.market_data.cache import MarketDataCache
from rsi_monitor.market_data.live_series import apply_live_quote
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider
from rsi_monitor.monitoring.engine import MonitorEngine
from rsi_monitor.notifications.console import ConsoleNotificationService
from rsi_monitor.signals.evaluator import SignalDetector


TZ = ZoneInfo("Asia/Shanghai")
STAMP = datetime(2026, 11, 3, 9, 42, 12, tzinfo=TZ)


def response(period, adjustment="hfq"):
    fields = [""] * 31
    fields[1] = "宁德时代"
    fields[3] = "244.00"
    fields[30] = STAMP.strftime("%Y%m%d%H%M%S")
    return {"code": 0, "data": {"sz300750": {
        "qt": {"sz300750": fields}, "prec": "25.14",
        f"{adjustment}{period}": [
            ["2018-06-29", "30.17", "71.96", "75.55", "30.17", "4077652.48"],
            ["2026-11-03", "462.93", "479.13", "480.66", "460.03", "583676"],
        ],
    }}}


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_hfq_latest_request_keeps_authentic_prices_and_latest_snapshot(monkeypatch, period):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    urls = []

    def fetch(url):
        urls.append(url)
        return response(period)

    monkeypatch.setattr(provider, "_request_json", fetch)
    series = provider.fetch_chart_series(period, 240, adjustment="hfq")

    assert parse_qs(urlparse(urls[0]).query)["param"] == [
        f"sz300750,{period},,,240,hfq"
    ]
    assert series.adjustment == "hfq"
    assert series.bars[0].low == 30.17
    assert series.bars[-1].close == 479.13
    assert series.adjusted_latest_price == 479.13
    assert series.adjusted_latest_timestamp == STAMP
    assert series.previous_close is None


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_hfq_pagination_preserves_basis_without_claiming_old_close_is_latest(monkeypatch, period):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    urls = []

    def fetch(url):
        urls.append(url)
        return response(period)

    monkeypatch.setattr(provider, "_request_json", fetch)
    series = provider.fetch_chart_series_before(
        period, datetime(2020, 1, 1), 240, adjustment="hfq"
    )

    assert parse_qs(urlparse(urls[0]).query)["param"] == [
        f"sz300750,{period},,2019-12-31,240,hfq"
    ]
    assert series.adjustment == "hfq"
    assert series.adjusted_latest_price is None
    assert series.adjusted_latest_timestamp is None
    assert series.previous_close is None


def test_hfq_year_aggregation_keeps_latest_snapshot(monkeypatch):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    monkeypatch.setattr(provider, "_request_json", lambda url: response("month"))
    series = provider.fetch_chart_series("year", 20, adjustment="hfq")
    assert series.period == "year"
    assert series.adjustment == "hfq"
    assert series.adjusted_latest_price == 479.13
    assert series.adjusted_latest_timestamp == STAMP


def test_hfq_response_does_not_accept_a_qfq_field(monkeypatch):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    payload = response("day", "qfq")
    node = payload["data"]["sz300750"]
    node["day"] = node["qfqday"]
    monkeypatch.setattr(provider, "_request_json", lambda url: payload)
    with pytest.raises(MarketDataError, match="未返回 day K 线"):
        provider.fetch_chart_series("day", 240, adjustment="hfq")


def test_hfq_accepts_plain_period_for_securities_without_adjustment_events(monkeypatch):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    payload = response("day")
    node = payload["data"]["sz300750"]
    node["day"] = node.pop("hfqday")
    monkeypatch.setattr(provider, "_request_json", lambda url: payload)
    series = provider.fetch_chart_series("day", 240, adjustment="hfq")
    assert series.adjustment == "hfq"
    assert series.adjusted_latest_price == 479.13


def test_minute_request_ignores_long_period_adjustment_without_changing_cache_key(monkeypatch):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    raw = ChartSeries("300750", "宁德时代", "5min", ())
    monkeypatch.setattr(provider, "_fetch_minute_kline_series", lambda period, limit: raw)
    assert provider.fetch_chart_series("5min", 240, adjustment="hfq") is raw


def test_hfq_cache_and_qfq_cache_are_isolated_and_round_trip_snapshot(tmp_path):
    cache = MarketDataCache(tmp_path)
    qfq = ChartSeries("300750", "宁德时代", "month", (
        MarketBar(STAMP, -5.42, 19.79, -5.42, 17.79, 100),
    ))
    hfq = replace(qfq, bars=(MarketBar(STAMP, 30.17, 75.55, 30.17, 71.96, 100),),
                  adjustment="hfq", adjusted_latest_price=479.13,
                  adjusted_latest_timestamp=STAMP)
    cache.save_series(qfq)
    qfq_bytes = (tmp_path / "300750_month.json").read_bytes()
    cache.save_series(hfq)

    assert (tmp_path / "300750_month.json").read_bytes() == qfq_bytes
    assert (tmp_path / "300750_month_hfq.json").exists()
    cached_qfq = cache.load_series("300750", "month")
    cached_hfq = cache.load_series("300750", "month", "hfq")
    assert cached_qfq.bars == qfq.bars
    assert cached_qfq.adjustment == "qfq"
    assert cached_hfq.bars == hfq.bars
    assert cached_hfq.adjustment == "hfq"
    assert cached_hfq.adjusted_latest_price == 479.13
    assert cached_hfq.adjusted_latest_timestamp == STAMP
    assert cached_hfq.is_stale


def test_legacy_qfq_cache_still_loads_and_cannot_be_relabelled_hfq(tmp_path):
    cache = MarketDataCache(tmp_path)
    payload = {"symbol": "300750", "period": "month", "bars": []}
    (tmp_path / "300750_month.json").write_text(json.dumps(payload), encoding="utf-8")
    (tmp_path / "300750_month_hfq.json").write_text(json.dumps(payload), encoding="utf-8")
    assert cache.load_series("300750", "month").adjustment == "qfq"
    assert cache.load_series("300750", "month", "hfq") is None


def test_offline_hfq_request_never_falls_back_to_qfq_cache(monkeypatch, tmp_path):
    cache = MarketDataCache(tmp_path)
    qfq = ChartSeries("300750", "宁德时代", "month", ())
    cache.save_series(qfq)
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0, cache_directory=tmp_path)

    def offline(url):
        raise MarketDataError("offline")

    monkeypatch.setattr(provider, "_request_json", offline)
    with pytest.raises(MarketDataError, match="offline"):
        provider.fetch_chart_series("month", 240, adjustment="hfq")
    hfq = replace(qfq, adjustment="hfq", adjusted_latest_price=479.13)
    cache.save_series(hfq)
    cached = provider.fetch_chart_series("month", 240, adjustment="hfq")
    assert cached.adjustment == "hfq"
    assert cached.adjusted_latest_price == 479.13
    assert cached.is_stale


@pytest.mark.parametrize("new_day", (False, True))
def test_hfq_never_mixes_unadjusted_live_quote_into_affine_adjusted_bars(new_day):
    # 后复权还包含分红的平移项，不能用 latest_hfq / latest_raw 猜比例。
    series = ChartSeries("300750", "宁德时代", "day", (
        MarketBar(STAMP, 471.45, 480.66, 470.10, 479.13, 100),
    ), adjustment="hfq", adjusted_latest_price=479.13)
    stamp = STAMP.replace(day=4) if new_day else STAMP
    raw_quote = MarketQuote("300750", 245, stamp, open_price=240.95,
                            high_price=246, low_price=240.2)
    assert apply_live_quote(series, raw_quote) is series


def engine(provider):
    return MonitorEngine(provider, RsiCalculator(6), SignalDetector(25, 75),
                         ConsoleNotificationService(), 20)


class LegacyProvider(ChartMarketDataProvider):
    def fetch_latest_quote(self):
        return MarketQuote("300750", 244, STAMP)

    def fetch_recent_quotes(self, limit):
        return []

    def fetch_chart_series(self, period, limit):
        return ChartSeries("300750", "宁德时代", period, ())


def test_engine_preserves_legacy_provider_default_signature_and_rejects_hfq():
    monitor = engine(LegacyProvider())
    assert monitor.fetch_chart_series("day", 240).adjustment == "qfq"
    assert monitor.fetch_chart_series_before("day", STAMP, 240) is None
    with pytest.raises(MarketDataError, match="不支持所选复权方式"):
        monitor.fetch_chart_series("day", 240, "hfq")
    with pytest.raises(MarketDataError, match="不支持所选复权方式"):
        monitor.fetch_chart_series_before("day", STAMP, 240, "hfq")


def test_engine_passes_hfq_to_supported_provider(monkeypatch):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    monkeypatch.setattr(provider, "_request_json", lambda url: response("day"))
    monitor = engine(provider)
    assert monitor.fetch_chart_series("day", 240, "hfq").adjustment == "hfq"
    assert monitor.fetch_chart_series_before("day", STAMP, 240, "hfq").adjustment == "hfq"


@pytest.mark.parametrize("period", ("day", "week", "month"))
@pytest.mark.parametrize("adjustment", ("qfq", "hfq"))
def test_long_kline_actual_amount_is_independent_of_adjusted_prices(
    monkeypatch, period, adjustment
):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    payload = response(period, adjustment)
    entries = payload["data"]["sz300750"][f"{adjustment}{period}"]
    entries[0].extend([{}, "1.23", "1254116.84", ""])
    entries[1].extend([{}, "0.34", "353375", ""])
    monkeypatch.setattr(provider, "_request_json", lambda url: payload)

    series = provider.fetch_chart_series(period, 240, adjustment=adjustment)

    assert [bar.amount for bar in series.bars] == pytest.approx([
        12_541_168_400, 3_533_750_000,
    ])
    assert series.bars[-1].amount != series.bars[-1].close * series.bars[-1].volume * 100


@pytest.mark.parametrize("value,expected", (
    ("0", 0), ("12.34", 123400), (None, None), ("--", None),
    ("nan", None), ("inf", None), ("-1", None),
))
def test_optional_long_kline_amount_rejects_unusable_source_values(value, expected):
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    row = ["2026-11-03", "240.95", "248.58", "249.87", "240.20", "143897",
           {}, "0.34", value, ""]
    assert provider._parse_long_kline_entry(row).amount == expected


def test_long_kline_without_optional_amount_does_not_invent_one():
    provider = TencentChinaMarketDataProvider("300750", 3, 1, 0)
    row = ["2026-11-03", "240.95", "248.58", "249.87", "240.20", "143897"]
    assert provider._parse_long_kline_entry(row).amount is None

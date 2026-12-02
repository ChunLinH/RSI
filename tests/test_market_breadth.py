from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from threading import Event
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.breadth import EastmoneyMarketBreadthProvider, MarketBreadth
from rsi_monitor.market_data.limit_counts import MarketLimitCounts, MarketOverview
from rsi_monitor.market_data.market_average import MarketAverage


@pytest.fixture(autouse=True)
def unavailable_limit_counts(monkeypatch):
    def unavailable(*_args):
        raise MarketDataError("limit source unavailable")
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_limit_counts", unavailable)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_market_average", unavailable)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_market_overview", unavailable)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_exchange_turnover", unavailable)
    monkeypatch.setattr(EastmoneyMarketBreadthProvider, "_now", lambda self:
                        datetime.fromisoformat("2026-08-19T10:15:30+08:00"))


def test_live_quote_keeps_refreshing_while_indicators_wait(monkeypatch):
    timestamp = datetime.fromisoformat("2026-11-10T10:16:00+08:00")
    later = timestamp + timedelta(minutes=1)
    next_session = timestamp + timedelta(days=1)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    started = Event()
    release = Event()
    snapshots = iter((
        MarketBreadth("沪深京全A", 101, 201, 301, 1, timestamp, 1_000),
        MarketBreadth("沪深京全A", 102, 202, 302, 2, later, 1_100,
                      limit_up_count=43, limit_down_count=7, limit_timestamp=later),
        MarketBreadth("沪深京全A", 103, 203, 303, 3, later, 1_200),
        MarketBreadth("沪深京全A", 104, 204, 304, 4, next_session, 1_300),
    ))

    def delayed_average(*_args):
        started.set()
        assert release.wait(timeout=5)
        return MarketAverage(2.54, 5580, timestamp)

    monkeypatch.setattr(provider, "_fetch_all_a_once", snapshots.__next__)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_market_average", delayed_average)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_limit_counts",
                        lambda *_: MarketLimitCounts(41, 5, timestamp))

    with ThreadPoolExecutor(max_workers=1) as quote_worker:
        try:
            first = quote_worker.submit(provider.fetch_live).result(timeout=2)
            assert first.up_count == 101
            assert started.wait(timeout=2)
            second = quote_worker.submit(provider.fetch_live).result(timeout=2)
            assert (second.up_count, second.turnover_amount, second.limit_up_count) == (102, 1_100, 43)
            assert second.average_change_percent is None

            release.set()
            provider._indicator_future.result(timeout=2)
            third = quote_worker.submit(provider.fetch_live).result(timeout=2)
            assert (third.up_count, third.turnover_amount, third.limit_up_count) == (103, 1_200, 43)
            assert third.average_change_percent == 2.54

            new_day = quote_worker.submit(provider.fetch_live).result(timeout=2)
            assert new_day.up_count == 104
            assert new_day.limit_up_count is None
            assert new_day.average_change_percent is None
        finally:
            release.set()
            provider.close()


class FakeResponse:
    status = 200

    def __init__(self, payload: str) -> None:
        self._payload = payload.encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        return None


def test_fetches_all_a_breadth(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured.setdefault("urls", []).append(request.full_url)
        captured["timeout"] = timeout
        return FakeResponse(
            '{"rc":0,"data":{"diff":[{"f3":-2.20,"f6":500000000000,'
            '"f12":"800000",'
            '"f14":"东方财富全A","f104":500,"f105":4650,'
            '"f106":60,"f124":1787105703},{"f3":-2.23,'
            '"f6":510000000000,"f12":"800004",'
            '"f14":"东方财富全A(沪深京)","f104":534,"f105":4953,'
            '"f106":60,"f124":1787105703}]}}'
        )

    def fake_chart_series(provider, period, limit):
        assert period == "five_day"
        assert limit == 2_000
        prior_session = _session_bars(datetime(2026, 8, 18), 0)
        prior_session[0].amount = 50_000_000_000
        prior_session[45].amount = 100_000_000_000
        prior_session[46].amount = 900_000_000_000
        current_bar = SimpleNamespace(timestamp=datetime(2026, 8, 19, 9, 30), amount=0)
        return SimpleNamespace(bars=(*prior_session, current_bar))

    monkeypatch.setattr("rsi_monitor.market_data.breadth.urlopen", fake_urlopen)
    monkeypatch.setattr(
        "rsi_monitor.market_data.breadth.TencentChinaMarketDataProvider.fetch_chart_series",
        fake_chart_series,
    )
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)

    breadth = provider.fetch_all_a()

    assert "secids=47.800000" in captured["urls"][0]
    assert "47.800004" in captured["urls"][0]
    assert captured["timeout"] == 3
    assert breadth.name == "沪深京全A"
    assert breadth.up_count == 534
    assert breadth.down_count == 4953
    assert breadth.flat_count == 60
    assert breadth.change_percent == -2.23
    assert breadth.timestamp is not None
    assert breadth.turnover_timestamp == breadth.timestamp
    assert breadth.turnover_amount == 500_000_000_000
    assert breadth.previous_same_time_amount == 300_000_000_000


def test_rejects_invalid_all_a_breadth_payload(monkeypatch) -> None:
    monkeypatch.setattr(
        "rsi_monitor.market_data.breadth.urlopen",
        lambda request, timeout: FakeResponse('{"rc":0,"data":{"diff":[]}}'),
    )
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)

    with pytest.raises(MarketDataError, match="格式无效"):
        provider.fetch_all_a()


def test_keeps_current_amount_when_previous_comparison_is_unavailable(
    monkeypatch,
) -> None:
    def fake_urlopen(request, timeout):
        return FakeResponse(
            '{"rc":0,"data":{"diff":[{"f3":1.25,"f6":500000000000,'
            '"f12":"800000","f14":"东方财富全A","f104":3500,'
            '"f105":1500,"f106":100,"f124":1787105703},{"f3":1.20,'
            '"f6":510000000000,"f12":"800004",'
            '"f14":"东方财富全A(沪深京)","f104":3530,'
            '"f105":1800,"f106":100,"f124":1787105703}]}}'
        )

    def unavailable_chart_series(provider, period, limit):
        raise MarketDataError("history unavailable")

    monkeypatch.setattr("rsi_monitor.market_data.breadth.urlopen", fake_urlopen)
    monkeypatch.setattr(
        "rsi_monitor.market_data.breadth.TencentChinaMarketDataProvider.fetch_chart_series",
        unavailable_chart_series,
    )
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)

    breadth = provider.fetch_all_a()

    assert breadth.turnover_amount == 500_000_000_000
    assert breadth.previous_same_time_amount is None


def test_uses_fallback_endpoint_when_primary_is_unavailable(monkeypatch) -> None:
    requested_urls: list[str] = []

    def fake_urlopen(request, timeout):
        requested_urls.append(request.full_url)
        if "push2.eastmoney.com" in request.full_url:
            raise URLError("primary unavailable")
        return FakeResponse(
            '{"rc":0,"data":{"diff":[{"f3":-0.5,"f6":400000000000,'
            '"f12":"800000","f14":"东方财富全A","f104":2000,'
            '"f105":3000,"f106":100,"f124":1787105703},{"f3":-0.6,'
            '"f6":410000000000,"f12":"800004",'
            '"f14":"东方财富全A(沪深京)","f104":2030,'
            '"f105":3300,"f106":100,"f124":1787105703}]}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.breadth.urlopen", fake_urlopen)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)

    breadth = provider.fetch_all_a()

    assert "push2.eastmoney.com" in requested_urls[0]
    assert "push2delay.eastmoney.com" in requested_urls[1]
    assert breadth.down_count == 3300
    assert breadth.turnover_amount == 400_000_000_000


def test_uses_matching_mirror_when_primary_and_delay_are_unavailable(monkeypatch) -> None:
    requested_urls: list[str] = []

    def fake_urlopen(request, timeout):
        requested_urls.append(request.full_url)
        if "82.push2.eastmoney.com" not in request.full_url:
            raise URLError("endpoint unavailable")
        return FakeResponse(
            '{"rc":0,"data":{"diff":[{"f3":0.1,"f6":500000000000,'
            '"f12":"800000","f104":2400,"f105":2600,"f106":100,'
            '"f124":1787105703},{"f3":0.2,"f6":510000000000,'
            '"f12":"800004","f104":2500,"f105":2700,"f106":120,'
            '"f124":1787105703}]}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.breadth.urlopen", fake_urlopen)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)

    breadth = provider.fetch_all_a()

    assert "push2.eastmoney.com" in requested_urls[0]
    assert "push2delay.eastmoney.com" in requested_urls[1]
    assert "82.push2.eastmoney.com" in requested_urls[2]
    assert breadth.up_count == 2500
    assert breadth.down_count == 2700


def test_stale_eastmoney_quotes_use_fresh_cls_counts_and_tencent_turnover(monkeypatch):
    market_time = datetime.fromisoformat("2026-08-19T10:15:27+08:00")
    cls_time = market_time.replace(minute=16, second=0)
    stale_epoch = int((market_time - timedelta(minutes=3)).timestamp())
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    monkeypatch.setattr(provider, "_request_json", lambda *_: {"rc": 0, "data": {"diff": [
        {"f12": "800000", "f6": 123, "f124": stale_epoch},
        {"f12": "800004", "f104": 1, "f105": 2, "f106": 3, "f124": stale_epoch},
    ]}})
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_exchange_turnover",
                        lambda _: (600_000_000_000, market_time))
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_market_overview",
                        lambda *_: MarketOverview(MarketLimitCounts(41, 5, cls_time), 3100, 2300, 150))
    comparison_times = []

    def previous_amount(as_of):
        comparison_times.append(as_of)
        return 580_000_000_000

    monkeypatch.setattr(provider, "_fetch_previous_same_time_amount", previous_amount)
    breadth = provider.fetch_all_a()

    assert (breadth.up_count, breadth.down_count, breadth.flat_count) == (3100, 2300, 150)
    assert (breadth.limit_up_count, breadth.limit_down_count) == (41, 5)
    assert breadth.timestamp == cls_time
    assert breadth.turnover_timestamp == market_time
    assert breadth.turnover_amount == 600_000_000_000
    assert breadth.previous_same_time_amount == 580_000_000_000
    assert comparison_times == [market_time]
    assert breadth.quote_error is None


def test_reuses_last_successful_breadth_when_all_endpoints_fail(monkeypatch, tmp_path) -> None:
    responses = iter(
        [
            FakeResponse(
                '{"rc":0,"data":{"diff":[{"f3":1.0,"f6":500,'
                '"f12":"800000","f104":10,"f105":20,"f106":30,'
                '"f124":1787105703},{"f3":1.0,"f6":600,'
                '"f12":"800004","f104":11,"f105":21,"f106":31,'
                '"f124":1787105703}]}}'
            )
        ]
    )

    def fake_urlopen(request, timeout):
        try:
            return next(responses)
        except StopIteration as error:
            raise URLError("all endpoints unavailable") from error

    monkeypatch.setattr("rsi_monitor.market_data.breadth.urlopen", fake_urlopen)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)

    first = provider.fetch_all_a()
    second = provider.fetch_all_a()

    assert second.up_count == first.up_count
    assert second.timestamp == first.timestamp
    assert second.limit_up_count is None
    assert "更新失败" in second.limit_error
    assert "更新失败" in second.quote_error
    assert (tmp_path / "market_breadth.json").exists()


def test_limit_counts_failure_keeps_breadth_and_last_valid_count(monkeypatch, tmp_path):
    from dataclasses import replace
    from rsi_monitor.market_data.breadth import MarketBreadth

    timestamp = datetime.fromisoformat("2026-11-10T10:16:00+08:00")
    provider = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)
    ordinary = MarketBreadth("沪深京全A", 4000, 1300, 280, 1.2, timestamp, 500_000_000_000)
    monkeypatch.setattr(provider, "_fetch_all_a_once", lambda: ordinary)
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_limit_counts",
                        lambda *_: MarketLimitCounts(41, 0, timestamp))
    first = provider.fetch_all_a()
    assert first.limit_up_count == 41
    assert first.limit_down_count == 0
    assert first.limit_error is None

    loaded = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)._last_breadth
    assert loaded.limit_up_count == 41
    assert loaded.limit_down_count == 0
    assert loaded.limit_timestamp == timestamp
    assert "缓存" in loaded.limit_error

    def fail(*_):
        raise MarketDataError("timed out")
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_limit_counts", fail)
    ordinary = replace(ordinary, up_count=4005)
    second = provider.fetch_all_a()
    assert second.up_count == 4005
    assert second.turnover_amount == first.turnover_amount
    assert second.limit_up_count == first.limit_up_count
    assert second.limit_down_count == first.limit_down_count
    assert second.limit_timestamp == timestamp
    assert "timed out" in second.limit_error


def test_first_limit_failure_is_unknown_instead_of_zero(monkeypatch):
    from rsi_monitor.market_data.breadth import MarketBreadth

    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    monkeypatch.setattr(provider, "_fetch_all_a_once", lambda: MarketBreadth("沪深京全A", 1, 2, 3, 0))
    result = provider.fetch_all_a()
    assert (result.up_count, result.down_count) == (1, 2)
    assert result.limit_up_count is None
    assert result.limit_down_count is None
    assert result.limit_timestamp is None
    assert "更新失败" in result.limit_error
    assert result.average_change_percent is None


def test_legacy_cache_never_treats_index_change_as_average(tmp_path):
    (tmp_path / "market_breadth.json").write_text(json.dumps({
        "name": "沪深京全A", "up_count": 4000, "down_count": 1300,
        "flat_count": 280, "change_percent": 1.31,
        "timestamp": "2026-11-10T10:16:00+08:00",
        "limit_timestamp": "2026-11-10T10:16:00+08:00",
    }), encoding="utf-8")

    provider = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)

    assert provider._last_breadth.change_percent == 1.31
    assert provider._last_breadth.average_change_percent is None


def test_average_success_and_cache_are_independent_from_index_and_limit_failure(monkeypatch, tmp_path):
    from rsi_monitor.market_data.breadth import MarketBreadth

    timestamp = datetime.fromisoformat("2026-11-10T10:16:00+08:00")
    provider = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)
    monkeypatch.setattr(provider, "_fetch_all_a_once", lambda: MarketBreadth(
        "沪深京全A", 4001, 1299, 280, -1.32, timestamp,
    ))
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_market_average",
                        lambda *_: MarketAverage(2.54, 5580, timestamp))

    result = provider.fetch_all_a()

    assert result.average_change_percent == 2.54
    assert result.average_stock_count == 5580
    assert result.average_timestamp == timestamp
    assert result.average_error is None
    assert result.change_percent == -1.32
    assert result.limit_error
    loaded = EastmoneyMarketBreadthProvider(3, 1, 0, cache_directory=tmp_path)._last_breadth
    assert loaded.average_change_percent == 2.54
    assert loaded.average_stock_count == 5580
    assert loaded.average_timestamp == timestamp
    assert loaded.average_error


def test_average_failure_keeps_only_same_trading_day_values(monkeypatch):
    from rsi_monitor.market_data.breadth import MarketBreadth

    timestamp = datetime.fromisoformat("2026-11-10T10:16:00+08:00")
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    provider._last_breadth = MarketBreadth(
        "沪深京全A", 4000, 1300, 280, -1.31, timestamp,
        average_change_percent=2.54, average_stock_count=5580, average_timestamp=timestamp,
    )
    ordinary = MarketBreadth("沪深京全A", 4001, 1299, 280, -1.32, timestamp)
    monkeypatch.setattr(provider, "_fetch_all_a_once", lambda: ordinary)

    same_day = provider.fetch_all_a()

    assert same_day.average_change_percent == 2.54
    assert same_day.average_stock_count == 5580
    assert same_day.average_timestamp == timestamp
    assert same_day.average_error

    ordinary = MarketBreadth("沪深京全A", 4100, 1200, 280, 1.2, timestamp + timedelta(days=1))
    next_day = provider.fetch_all_a()

    assert next_day.average_change_percent is None
    assert next_day.average_stock_count is None
    assert next_day.average_timestamp is None
    assert next_day.average_error


def test_average_first_failure_does_not_replace_it_with_index(monkeypatch):
    from rsi_monitor.market_data.breadth import MarketBreadth

    timestamp = datetime.fromisoformat("2026-11-10T10:16:00+08:00")
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    monkeypatch.setattr(provider, "_fetch_all_a_once", lambda: MarketBreadth(
        "沪深京全A", 4001, 1299, 280, 1.31, timestamp,
    ))
    monkeypatch.setattr("rsi_monitor.market_data.breadth.fetch_limit_counts",
                        lambda *_: MarketLimitCounts(42, 0, timestamp))

    result = provider.fetch_all_a()

    assert result.average_change_percent is None
    assert result.average_stock_count is None
    assert result.average_timestamp is None
    assert result.average_error
    assert result.limit_up_count == 42
    assert result.limit_error is None


def _session_bars(day, amount):
    return [
        SimpleNamespace(timestamp=start + timedelta(minutes=offset), amount=amount)
        for start in (day.replace(hour=9, minute=30), day.replace(hour=13))
        for offset in range(121)
    ]


def test_previous_turnover_reuses_one_complete_session_across_minutes(monkeypatch):
    previous_day = datetime(2026, 11, 27)
    current_day = datetime(2026, 11, 30)
    next_day = current_day + timedelta(days=1)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    requests = []

    def fetch(index_provider, period, limit):
        requests.append(index_provider._symbol)
        amount = {"000001": 10, "399001": 20}[index_provider._symbol]
        return SimpleNamespace(bars=(
            *_session_bars(previous_day, amount),
            *_session_bars(current_day, 2 * amount),
            SimpleNamespace(timestamp=next_day.replace(hour=9, minute=30), amount=0),
        ))

    monkeypatch.setattr(
        "rsi_monitor.market_data.breadth.TencentChinaMarketDataProvider.fetch_chart_series",
        fetch,
    )

    same_time_amount = provider._fetch_previous_same_time_amount
    assert same_time_amount(current_day.replace(hour=9, minute=29)) is None
    assert requests == []
    assert same_time_amount(current_day.replace(hour=9, minute=30)) == 30
    assert same_time_amount(current_day.replace(hour=9, minute=32, second=30)) == 90
    assert same_time_amount(current_day.replace(hour=12)) == 121 * 30
    assert same_time_amount(current_day.replace(hour=13)) == 122 * 30
    assert same_time_amount(current_day.replace(hour=15)) == 242 * 30
    assert requests == ["000001", "399001"]
    assert same_time_amount(next_day.replace(hour=9, minute=30)) == 60
    assert requests == ["000001", "399001", "000001", "399001"]


@pytest.mark.parametrize("invalid_reason", ("missing minute", "missing amount", "date mismatch", "stale dates"))
def test_previous_turnover_rejects_and_retries_invalid_history(monkeypatch, invalid_reason):
    previous_day = datetime(2026, 11, 27)
    current_day = datetime(2026, 11, 30)
    current_bar = SimpleNamespace(timestamp=current_day.replace(hour=9, minute=30), amount=0)
    ordinary_bars = (*_session_bars(previous_day, 2), current_bar)
    provider = EastmoneyMarketBreadthProvider(3, 1, 0)
    damaged = True

    def fetch(index_provider, period, limit):
        if not damaged or index_provider._symbol == "000001":
            return SimpleNamespace(bars=ordinary_bars)
        bars = _session_bars(previous_day, 2)
        if invalid_reason == "missing minute":
            del bars[50]
        elif invalid_reason == "missing amount":
            bars[50].amount = None
        elif invalid_reason == "date mismatch":
            bars = _session_bars(previous_day - timedelta(days=1), 2)
        if invalid_reason != "stale dates":
            bars.append(current_bar)
        return SimpleNamespace(bars=bars)

    monkeypatch.setattr(
        "rsi_monitor.market_data.breadth.TencentChinaMarketDataProvider.fetch_chart_series",
        fetch,
    )

    timestamp = current_day.replace(hour=9, minute=30)
    assert provider._fetch_previous_same_time_amount(timestamp) is None
    damaged = False
    assert provider._fetch_previous_same_time_amount(timestamp) == 4

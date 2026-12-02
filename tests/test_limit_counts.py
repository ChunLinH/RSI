from datetime import datetime
import json

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.limit_counts import (
    MarketLimitCounts,
    MarketOverview,
    _parse_limit_counts,
    fetch_limit_counts,
    fetch_market_overview,
)


def snapshot():
    return {"code": 200, "data": {
        "up_down_dis": {"status": True, "up_num": 41, "down_num": 0,
                        "rise_num": 3900, "fall_num": 1300, "flat_num": 373,
                        "up_10": 77, "down_10": 5},
        "index_tlines": {"sh000001": {"date": 20261110,
            "line": [{"minute": 1015, "last_px": 3667.8},
                     {"minute": 1016, "last_px": 3668.1},
                     {"minute": 1500, "last_px": None}]}}
    }}


def reference(time="10:16:40"):
    return datetime.fromisoformat("2026-11-10T" + time + "+08:00")


def test_reads_sealed_counts_not_ten_percent_buckets_and_skips_future_placeholder():
    result = _parse_limit_counts(snapshot(), reference())
    assert (result.up_count, result.down_count) == (41, 0)
    assert result.timestamp == reference("10:16:00")


@pytest.mark.parametrize("clock", ["10:15:25", "10:14:30"])
def test_allows_ending_minute_up_to_ninety_seconds_ahead(clock):
    result = _parse_limit_counts(snapshot(), reference(clock))
    assert result.timestamp == reference("10:16:00")


@pytest.mark.parametrize("clock", ["10:14:29", "09:40:00"])
def test_rejects_source_more_than_ninety_seconds_ahead(clock):
    with pytest.raises(MarketDataError, match="时间超前"):
        _parse_limit_counts(snapshot(), reference(clock))


@pytest.mark.parametrize("value", [-1, None, True, "41", 4.5])
def test_missing_or_invalid_count_is_not_a_valid_zero(value):
    payload = snapshot()
    payload["data"]["up_down_dis"]["up_num"] = value
    with pytest.raises(MarketDataError):
        _parse_limit_counts(payload, reference())


@pytest.mark.parametrize("mutation", ["error", "missing", "no-prices", "old-day", "old-time", "bad-total"])
def test_rejects_incomplete_or_stale_snapshot(mutation):
    payload = snapshot()
    if mutation == "error":
        payload["code"] = 500
    elif mutation == "missing":
        payload["data"]["up_down_dis"].pop("down_num")
    elif mutation == "no-prices":
        payload["data"]["index_tlines"]["sh000001"]["line"] = []
    elif mutation == "old-day":
        payload["data"]["index_tlines"]["sh000001"]["date"] = 20261109
    elif mutation == "old-time":
        payload["data"]["index_tlines"]["sh000001"]["line"] = [{"minute": 1000, "last_px": 3668}]
    else:
        payload["data"]["up_down_dis"]["up_num"] = 10000
    with pytest.raises(MarketDataError):
        _parse_limit_counts(payload, reference())


@pytest.mark.parametrize("clock,minute", [("12:30:00", 1130), ("16:30:00", 1500)])
def test_lunch_and_closing_snapshot_keep_the_source_time(clock, minute):
    payload = snapshot()
    payload["data"]["index_tlines"]["sh000001"]["line"] = [{"minute": minute, "last_px": 3668}]
    result = _parse_limit_counts(payload, reference(clock))
    assert result.timestamp.hour * 100 + result.timestamp.minute == minute


@pytest.mark.parametrize("fetch,expected", [
    (fetch_limit_counts, MarketLimitCounts(41, 0, reference("10:16:00"))),
    (fetch_market_overview, MarketOverview(
        MarketLimitCounts(41, 0, reference("10:16:00")), 3900, 1300, 373,
    )),
])
def test_live_request_uses_v2_market_overview_with_bounded_timeout(monkeypatch, fetch, expected):
    captured = {}

    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def read(self):
            return json.dumps(snapshot()).encode()

    def open_url(request, timeout):
        captured.update(url=request.full_url, timeout=timeout)
        return Response()

    monkeypatch.setattr("rsi_monitor.market_data.limit_counts.urlopen", open_url)
    assert fetch(20, reference()) == expected
    assert "/v2/quote/a/web/overview" in captured["url"]
    assert captured["timeout"] == 3



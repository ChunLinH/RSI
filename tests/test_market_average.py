from copy import deepcopy
from datetime import datetime
import json
from urllib.parse import parse_qs, urlparse

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data import market_average
from rsi_monitor.market_data.market_average import _parse_market_average, fetch_market_average


def reference(clock="10:16:40"):
    return datetime.fromisoformat("2026-11-24T" + clock + "+08:00")


def snapshot():
    timestamp = int(reference("10:16:00").timestamp())
    return {"rc": 0, "data": {"total": 3, "diff": [
        {"f12": "600000", "f13": 1, "f2": 11, "f18": 10, "f3": 10, "f124": timestamp},
        {"f12": "000001", "f13": 0, "f2": 950, "f18": 1000, "f3": -5, "f124": timestamp},
        {"f12": "920001", "f13": 0, "f2": 2, "f18": 2, "f3": 0, "f124": timestamp},
    ]}}


def test_average_is_equal_weight_mean_of_percentage_points_including_flat_stocks():
    result = _parse_market_average(snapshot(), reference())

    assert result.change_percent == pytest.approx((10 - 5 + 0) / 3)
    assert result.stock_count == 3
    assert result.timestamp == reference("10:16:00")


def test_no_quote_stock_is_excluded_from_both_sum_and_denominator():
    payload = snapshot()
    payload["data"]["total"] += 1
    payload["data"]["diff"].append({
        "f12": "600001", "f13": 1, "f2": "-", "f18": "-", "f3": "-", "f124": 0,
    })

    result = _parse_market_average(payload, reference())

    assert result.change_percent == pytest.approx(5 / 3)
    assert result.stock_count == 3


@pytest.mark.parametrize("mutation", ["truncated", "extra", "duplicate", "no-data", "error"])
def test_incomplete_or_duplicate_universe_never_becomes_a_full_market_mean(mutation):
    payload = snapshot()
    if mutation == "truncated":
        payload["data"]["total"] += 1
    elif mutation == "extra":
        payload["data"]["total"] -= 1
    elif mutation == "duplicate":
        payload["data"]["diff"][-1] = deepcopy(payload["data"]["diff"][0])
    elif mutation == "no-data":
        payload["data"] = None
    else:
        payload["rc"] = 1

    with pytest.raises(MarketDataError):
        _parse_market_average(payload, reference())


@pytest.mark.parametrize("value", [None, "-", True, "10.0", float("nan"), float("inf")])
def test_missing_or_invalid_percent_for_a_priced_stock_rejects_partial_mean(value):
    payload = snapshot()
    payload["data"]["diff"][0]["f3"] = value

    with pytest.raises(MarketDataError):
        _parse_market_average(payload, reference())


def test_missing_percent_key_for_a_priced_stock_rejects_partial_mean():
    payload = snapshot()
    payload["data"]["diff"][0].pop("f3")

    with pytest.raises(MarketDataError):
        _parse_market_average(payload, reference())


def test_old_trading_day_in_any_priced_stock_rejects_cross_day_mixing():
    payload = snapshot()
    payload["data"]["diff"][0]["f124"] -= 86400

    with pytest.raises(MarketDataError):
        _parse_market_average(payload, reference())


@pytest.mark.parametrize("clock", ["10:19:01", "10:14:29"])
def test_stale_or_more_than_ninety_seconds_ahead_universe_is_rejected(clock):
    with pytest.raises(MarketDataError):
        _parse_market_average(snapshot(), reference(clock))


@pytest.mark.parametrize("clock", ["10:19:00", "10:14:30"])
def test_boundary_snapshot_times_remain_usable(clock):
    assert _parse_market_average(snapshot(), reference(clock)).stock_count == 3


@pytest.mark.parametrize("clock,priced_clock", [("12:30:00", "11:30:00"), ("16:00:00", "15:00:00")])
def test_midday_and_after_close_use_the_effective_trading_time(clock, priced_clock):
    payload = snapshot()
    for item in payload["data"]["diff"]:
        item["f124"] = int(reference(priced_clock).timestamp())

    result = _parse_market_average(payload, reference(clock))

    assert result.timestamp == reference(priced_clock)


def test_requests_the_full_universe_in_one_request(monkeypatch):
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return json.dumps(snapshot()).encode("utf-8")

    def open_url(request, timeout):
        calls.append((request.full_url, timeout))
        return Response()

    monkeypatch.setattr(market_average, "urlopen", open_url)

    result = fetch_market_average(3, reference())

    assert len(calls) == 1
    params = parse_qs(urlparse(calls[0][0]).query)
    assert "/clist/" in calls[0][0]
    assert int(params["pz"][0]) >= 10000
    assert params["fs"]
    assert result.change_percent == pytest.approx(5 / 3)
    assert result.stock_count == 3

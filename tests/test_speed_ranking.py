from datetime import datetime, timezone
import json
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.speed_ranking import (
    fetch_speed_ranking,
    is_china_market_open,
)


class FakeResponse:
    status = 200

    def __init__(self, payload: object) -> None:
        self.payload = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def stock(symbol="002889", **overrides):
    return {
        "f12": symbol,
        "f14": "东方嘉盛",
        "f2": 13.41,
        "f3": 6.77,
        "f22": 4.60,
        "f124": 1793671344,
        **overrides,
    }


def mock_payload(monkeypatch, items):
    monkeypatch.setattr(
        "rsi_monitor.market_data.speed_ranking.urlopen",
        lambda request, timeout: FakeResponse({"rc": 0, "data": {"diff": items}}),
    )


def test_fetches_three_minute_speed_without_confusing_daily_change(monkeypatch):
    captured = {}

    def urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return FakeResponse(
            {
                "rc": 0,
                "data": {
                    "diff": [
                        stock(),
                        stock("601566", f14="九牧王", f22=4.27),
                        stock("300516", f14="创业板股票", f22=4.05),
                    ]
                },
            }
        )

    monkeypatch.setattr("rsi_monitor.market_data.speed_ranking.urlopen", urlopen)
    result = fetch_speed_ranking(timeout_seconds=2)

    query = parse_qs(urlsplit(captured["url"]).query)
    assert query["fid"] == ["f22"]
    assert query["pz"] == ["50"]
    assert query["fs"] == ["m:0+t:6,m:0+t:80,m:1+t:2"]
    assert captured["timeout"] == 2
    assert len(result.entries) == 3
    assert result.entries[0].symbol == "002889"
    assert result.entries[0].speed_percent == 4.60
    assert result.entries[0].change_percent == 6.77
    assert result.entries[0].price == 13.41
    assert [entry.symbol for entry in result.entries] == ["002889", "601566", "300516"]
    assert result.entries[0].quote_time.isoformat() == "2026-11-03T10:02:24+08:00"
    assert result.fetched_at.utcoffset().total_seconds() == 8 * 3600


def test_excludes_st_and_delisting_names_while_filling_three_slots(monkeypatch):
    captured = {}

    def urlopen(request, timeout):
        captured["url"] = request.full_url
        return FakeResponse(
            {
                "rc": 0,
                "data": {
                    "diff": [
                        stock("000001", f14="*ST示例", f22=20),
                        stock("300516", f14="示例退", f22=19),
                        stock("002889", f14="正常股份", f22=10),
                        stock("601566", f14="另一只正常股", f22=9),
                        stock("300001", f14="创业板正常股", f22=8),
                    ]
                },
            }
        )

    monkeypatch.setattr("rsi_monitor.market_data.speed_ranking.urlopen", urlopen)
    result = fetch_speed_ranking()

    query = parse_qs(urlsplit(captured["url"]).query)
    assert query["pz"] == ["50"]
    assert [entry.symbol for entry in result.entries] == [
        "002889",
        "601566",
        "300001",
    ]
    assert all("ST" not in entry.name.upper() and "退" not in entry.name for entry in result.entries)


@pytest.mark.parametrize("value", [None, "-", 0, -1, "nan", 10**100])
def test_invalid_source_time_is_not_replaced_with_request_time(monkeypatch, value):
    mock_payload(monkeypatch, [stock(f124=value)])
    result = fetch_speed_ranking()
    assert result.entries[0].quote_time is None


def test_optional_quote_fields_stay_missing_and_speed_ranks_descending(monkeypatch):
    mock_payload(
        monkeypatch,
        [stock(f2="-", f3="-", f22=-1), stock("601566", f22=2)],
    )
    result = fetch_speed_ranking()
    assert [entry.symbol for entry in result.entries] == ["601566", "002889"]
    assert result.entries[1].price is None
    assert result.entries[1].change_percent is None


@pytest.mark.parametrize(
    "items",
    [
        [],
        None,
        [stock(f22="-")],
        [stock(f22="nan")],
        [stock(f12="bad")],
        [stock(f14="")],
        [stock(), stock()],
    ],
)
def test_malformed_ranking_raises_instead_of_becoming_empty_success(monkeypatch, items):
    mock_payload(monkeypatch, items)
    with pytest.raises(MarketDataError, match="格式无效"):
        fetch_speed_ranking()


def test_request_failure_is_reported_to_caller(monkeypatch):
    def unavailable(request, timeout):
        raise URLError("offline")

    monkeypatch.setattr("rsi_monitor.market_data.speed_ranking.urlopen", unavailable)
    with pytest.raises(MarketDataError, match="offline"):
        fetch_speed_ranking()


@pytest.mark.parametrize("symbol", ["688001", "689009", "920001", "832278", "430047", "200001", "900901", "159952"])
def test_unavailable_boards_b_shares_and_funds_cannot_enter_ranking(monkeypatch, symbol):
    mock_payload(monkeypatch, [stock(symbol, f22=20)])
    with pytest.raises(MarketDataError, match="主板/创业板涨速格式无效"):
        fetch_speed_ranking()


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 11, 3, 9, 14), False),
        (datetime(2026, 11, 3, 9, 15), True),
        (datetime(2026, 11, 3, 11, 30), True),
        (datetime(2026, 11, 3, 12), False),
        (datetime(2026, 11, 3, 13), True),
        (datetime(2026, 11, 3, 15, 1), False),
        (datetime(2026, 11, 7, 10), False),
        (datetime(2026, 11, 3, 2, tzinfo=timezone.utc), True),
    ],
)
def test_polling_uses_beijing_sessions_instead_of_local_clock(now, expected):
    assert is_china_market_open(now) is expected

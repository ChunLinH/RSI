from datetime import datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.bond_market_caps import fetch_bond_outstanding_units


class QuoteResponse(BytesIO):
    status = 200


def quote_line(symbol, *, volume="50000", turnover="2.5", days_ago=0):
    fields = [""] * 39
    fields[2] = symbol[2:]
    fields[30] = (datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(days=days_ago)).strftime("%Y%m%d%H%M%S")
    fields[36] = volume
    fields[38] = turnover
    return f'v_{symbol}="{ "~".join(fields)}";'


def test_bond_outstanding_units_account_for_lot_and_turnover_rounding(monkeypatch):
    payload = "\n".join((
        quote_line("sh110086", volume="40886", turnover="2.04"),
        quote_line("sz127089", volume="93939", turnover="1.05"),
    ))
    monkeypatch.setattr(
        "rsi_monitor.market_data.bond_market_caps.urlopen",
        lambda *args, **kwargs: QuoteResponse(payload.encode("gbk")),
    )
    units = fetch_bond_outstanding_units(["sh110086", "sz127089"], 3)
    assert units == pytest.approx({
        "sh110086": (40886 - 1) * 1000 / 2.05,
        "sz127089": (93939 - 1) * 1000 / 1.06,
    })


@pytest.mark.parametrize(("volume", "turnover", "days_ago"), [
    ("0", "2.5", 0), ("-1", "2.5", 0), ("nan", "2.5", 0),
    ("100", "", 0), ("100", "0", 0), ("100", "-1", 0), ("100", "inf", 0),
    ("100", "2.5", 1),
])
def test_omits_unavailable_or_older_bond_metadata(monkeypatch, volume, turnover, days_ago):
    payload = quote_line("sh110086", volume=volume, turnover=turnover, days_ago=days_ago)
    monkeypatch.setattr(
        "rsi_monitor.market_data.bond_market_caps.urlopen",
        lambda *args, **kwargs: QuoteResponse(payload.encode("gbk")),
    )
    assert fetch_bond_outstanding_units(["sh110086", "sz127089"], 3) == {}


def test_large_bond_metadata_requests_are_bounded_batches(monkeypatch):
    requested = []

    def get(request, timeout):
        symbols = request.full_url.split("=", 1)[1].split(",")
        requested.append(symbols)
        return QuoteResponse("\n".join(map(quote_line, symbols)).encode("gbk"))

    monkeypatch.setattr("rsi_monitor.market_data.bond_market_caps.urlopen", get)
    symbols = [f"sh{113000 + i}" for i in range(162)]
    units = fetch_bond_outstanding_units(symbols, 3)

    assert sorted(map(len, requested)) == [2, 80, 80]
    assert set(units) == set(symbols)

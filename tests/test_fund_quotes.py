from io import BytesIO

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.fund_quotes import fetch_fund_rows


class QuoteResponse(BytesIO):
    status = 200


def quote_line(symbol, *, timestamp="20261201135903", price="3.141", amount="12345678", market_cap="83.17", amplitude="5.01"):
    fields = [""] * (38 if market_cap is None else 46)
    fields[1:4] = ["测试ETF", symbol[2:], price]
    fields[30] = timestamp
    fields[35] = f"{price}/39303/{amount}"
    fields[37] = "1235"
    if market_cap is not None:
        fields[45] = market_cap
        fields[43] = amplitude
    return f'v_{symbol}="{"~".join(fields)}";'


def test_batch_returns_source_date_price_and_exact_yuan_amount(monkeypatch):
    symbols = ["sh513100", "sz159941"]
    payload = "\n".join((
        quote_line("sz159941", timestamp="20261130150000", price="0", amount="0"),
        quote_line("sh513100"),
    ))

    def get(request, timeout):
        assert request.full_url == "https://qt.gtimg.cn/q=sh513100,sz159941"
        assert timeout == 3
        return QuoteResponse(payload.encode("gbk"))

    monkeypatch.setattr("rsi_monitor.market_data.fund_quotes.urlopen", get)
    rows = fetch_fund_rows(symbols, 3)

    assert rows[0] == {
        "symbol": "sh513100", "name": "测试ETF", "trade": 3.141, "amount": 12345678.0,
        "market_cap": 8_317_000_000.0, "amplitude": 5.01,
        "quotedate": "2026-12-01", "ticktime": "13:59:03",
    }
    assert rows[1]["quotedate"] == "2026-11-30"
    assert rows[1]["amount"] == 0


@pytest.mark.parametrize(("amplitude", "expected"), [
    ("5.00", 5.0), ("5.01", 5.01), ("", None), ("--", None), ("nan", None),
])
def test_amplitude_uses_source_percentage_points(monkeypatch, amplitude, expected):
    payload = quote_line("sh513100", amplitude=amplitude).encode("gbk")
    monkeypatch.setattr("rsi_monitor.market_data.fund_quotes.urlopen", lambda *args, **kwargs: QuoteResponse(payload))
    assert fetch_fund_rows(["sh513100"], 3)[0]["amplitude"] == expected


@pytest.mark.parametrize(("market_cap", "expected"), [
    ("20", 2_000_000_000.0), ("20.01", 2_001_000_000.0),
    (None, None), ("", None), ("--", None), ("0", None), ("-1", None),
    ("nan", None), ("inf", None), ("1e308", None),
])
def test_market_cap_is_positive_and_in_yuan(monkeypatch, market_cap, expected):
    payload = quote_line("sh513100", market_cap=market_cap).encode("gbk")
    monkeypatch.setattr("rsi_monitor.market_data.fund_quotes.urlopen", lambda *args, **kwargs: QuoteResponse(payload))
    actual = fetch_fund_rows(["sh513100"], 3)[0]["market_cap"]
    assert actual is None if expected is None else actual == pytest.approx(expected)


@pytest.mark.parametrize("payload", [
    quote_line("sh513100"),
    "\n".join((quote_line("sh513100"), quote_line("sh513100"))),
    "\n".join((quote_line("sh513100"), quote_line("sz159980"))),
    "\n".join((quote_line("sh513100", timestamp=""), quote_line("sz159941"))),
])
def test_rejects_invalid_or_incomplete_batch(monkeypatch, payload):
    monkeypatch.setattr(
        "rsi_monitor.market_data.fund_quotes.urlopen", lambda *args, **kwargs: QuoteResponse(payload.encode("gbk")),
    )
    with pytest.raises(MarketDataError):
        fetch_fund_rows(["sh513100", "sz159941"], 3)


def test_fetches_each_requested_symbol_once_in_bounded_batches(monkeypatch):
    requested = []

    def get(request, timeout):
        symbols = request.full_url.split("=", 1)[1].split(",")
        requested.append(symbols)
        return QuoteResponse("\n".join(map(quote_line, symbols)).encode("gbk"))

    monkeypatch.setattr("rsi_monitor.market_data.fund_quotes.urlopen", get)
    symbols = [f"sh{513000 + i}" for i in range(162)]
    rows = fetch_fund_rows([*symbols, symbols[-1]], 3)

    assert sorted(map(len, requested)) == [2, 80, 80]
    assert [row["symbol"] for row in rows] == symbols

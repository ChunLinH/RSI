from datetime import datetime, timedelta
import json
from urllib.parse import parse_qs, urlparse
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import MarketDataError, MarketQuote
from rsi_monitor.market_data.cache import MarketDataCache
from rsi_monitor.market_data.tencent_china import (
    TencentChinaMarketDataProvider,
    fetch_exchange_turnover,
)


class FakeResponse:
    status = 200

    def __init__(self, payload: str, encoding: str = "utf-8") -> None:
        self._payload = payload.encode(encoding)

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        return None


def _long_kline_response(period: str = "day") -> FakeResponse:
    return FakeResponse(
        json.dumps(
            {
                "code": 0,
                "msg": "",
                "data": {
                    "sz002249": {
                        "qt": {"sz002249": ["51", "大洋电机"]},
                        f"qfq{period}": [
                            ["2026-10-26", "9.10", "9.11", "9.12", "9.09", "100"],
                            ["2026-10-27", "9.11", "9.12", "9.13", "9.10", "200"],
                        ],
                    }
                },
            }
        )
    )


def test_loads_chinese_etf_quote(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return FakeResponse(
            'v_sz159952="51~创业板ETF~159952~2.166~2.158~0~0~20260811161442~";',
            "gbk",
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0)

    quote = provider.fetch_latest_quote()

    assert captured["url"] == "https://qt.gtimg.cn/q=sz159952"
    assert captured["timeout"] == 3
    assert quote.name == "创业板ETF"
    assert quote.price == 2.166
    assert quote.change_percent == pytest.approx(0.3707136)
    assert quote.timestamp.strftime("%Y-%m-%d %H:%M:%S") == "2026-08-11 16:14:42"


def test_quote_payload_exposes_auction_volume_and_amount(monkeypatch) -> None:
    fields = [""] * 52
    fields[0] = "51"
    fields[1] = "创业板ETF"
    fields[2] = "159952"
    fields[3] = "2.166"
    fields[4] = "2.158"
    fields[6] = "123"
    fields[7] = "70"
    fields[8] = "53"
    for index, value in enumerate(
        ("2.165", "11", "2.164", "22", "2.163", "33", "2.162", "44", "2.161", "55"),
        9,
    ):
        fields[index] = value
    for index, value in enumerate(
        ("2.167", "12", "2.168", "23", "2.169", "34", "2.170", "45", "2.171", "56"),
        19,
    ):
        fields[index] = value
    fields[30] = "20260813091501"
    fields[31] = "0.008"
    fields[33] = "2.170"
    fields[34] = "2.150"
    fields[35] = "2.166/123/26641.8"
    fields[38] = "1.25"
    fields[39] = "12.30"
    fields[43] = "0.93"
    fields[44] = "100.50"
    fields[45] = "120.75"
    fields[46] = "1.40"
    fields[47] = "2.374"
    fields[48] = "1.942"
    fields[49] = "1.18"
    fields[51] = "2.160"

    monkeypatch.setattr(
        "rsi_monitor.market_data.tencent_china.urlopen",
        lambda request, timeout: FakeResponse(
            f'v_sz159952="{"~".join(fields)}";', "gbk"
        ),
    )
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0)

    quote = provider.fetch_latest_quote()

    assert quote.cumulative_volume == 123
    assert quote.cumulative_amount == pytest.approx(26_641.8)
    assert quote.previous_close == 2.158
    assert quote.open_price is None
    assert quote.high_price == 2.170
    assert quote.low_price == 2.150
    assert quote.price_change == 0.008
    assert quote.turnover_rate == 1.25
    assert quote.amplitude == 0.93
    assert quote.total_market_cap == 120.75
    assert quote.pe_ratio == 12.30
    assert quote.average_price == 2.160
    assert quote.bid_levels[0] == (2.165, 11)
    assert quote.ask_levels[-1] == (2.171, 56)
    assert provider.get_opening_auction_bars(quote.timestamp.date())[0].close == 2.166


@pytest.mark.parametrize(
    ("book_fields", "expected"),
    (
        (("0", "0") * 5, ()),
        (("2.165", "11") + ("0", "0") * 4, ((2.165, 11),)),
        (
            ("2.165", "11", "0", "0", "2.163", "33") + ("0", "0") * 2,
            ((2.165, 11), (0, 0), (2.163, 33)),
        ),
        (
            ("", "", "2.164", "22") + ("0", "0") * 3,
            ((0, 0), (2.164, 22)),
        ),
        (
            ("2.165", "", "2.164", "22") + ("0", "0") * 3,
            ((0, 0), (2.164, 22)),
        ),
    ),
)
def test_quote_preserves_missing_order_book_level_positions(
    monkeypatch, book_fields, expected
) -> None:
    fields = [""] * 52
    fields[:5] = ["51", "创业板ETF", "159952", "2.166", "2.158"]
    fields[9:19] = book_fields
    fields[19:29] = book_fields
    fields[30] = "20261030150700"
    monkeypatch.setattr(
        "rsi_monitor.market_data.tencent_china.urlopen",
        lambda request, timeout: FakeResponse(
            f'v_sz159952="{"~".join(fields)}";', "gbk"
        ),
    )

    quote = TencentChinaMarketDataProvider("159952", 3, 1, 0).fetch_latest_quote()

    assert quote.bid_levels == expected
    assert quote.ask_levels == expected
    assert quote.is_trading is False
    assert quote.is_stale is False


def test_collects_and_persists_opening_auction_snapshots(tmp_path) -> None:
    timezone = ZoneInfo("Asia/Shanghai")
    provider = TencentChinaMarketDataProvider(
        "159952", 3, 1, 0, cache_directory=tmp_path
    )
    provider._record_auction_quote(
        MarketQuote(
            "159952",
            2.10,
            datetime(2026, 8, 13, 9, 15, 1, tzinfo=timezone),
            name="创业板ETF",
            is_trading=False,
            cumulative_volume=100,
            cumulative_amount=21_000,
        )
    )
    provider._record_auction_quote(
        MarketQuote(
            "159952",
            2.11,
            datetime(2026, 8, 13, 9, 15, 2, tzinfo=timezone),
            name="创业板ETF",
            is_trading=False,
            cumulative_volume=130,
            cumulative_amount=27_330,
        )
    )

    restored_provider = TencentChinaMarketDataProvider(
        "159952", 3, 1, 0, cache_directory=tmp_path
    )
    bars = restored_provider.get_opening_auction_bars(datetime(2026, 8, 13).date())

    assert [bar.close for bar in bars] == [2.10, 2.11]
    assert [bar.volume for bar in bars] == [100, 30]
    assert [bar.amount for bar in bars] == [21_000, 6_330]


def test_quote_outside_opening_auction_is_not_collected(tmp_path) -> None:
    provider = TencentChinaMarketDataProvider(
        "159952", 3, 1, 0, cache_directory=tmp_path
    )
    timestamp = datetime(2026, 8, 13, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))

    provider._record_auction_quote(
        MarketQuote("159952", 2.10, timestamp, cumulative_volume=100)
    )

    assert provider.get_opening_auction_bars(timestamp.date()) == ()


def test_uses_shanghai_prefix_for_six_digit_stock(monkeypatch) -> None:
    def fake_urlopen(request, timeout):
        assert request.full_url == "https://qt.gtimg.cn/q=sh600000"
        return FakeResponse(
            'v_sh600000="51~浦发银行~600000~10.50~10.40~0~0~20260811150000~";',
            "gbk",
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)

    quote = TencentChinaMarketDataProvider("600000", 3, 1, 0).fetch_latest_quote()

    assert quote.name == "浦发银行"


def test_uses_shanghai_prefix_for_shanghai_composite_index(monkeypatch) -> None:
    def fake_urlopen(request, timeout):
        assert request.full_url == "https://qt.gtimg.cn/q=sh000001"
        return FakeResponse(
            'v_sh000001="51~上证指数~000001~3785.60~3760.20~0~0~20260811150000~";',
            "gbk",
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)

    quote = TencentChinaMarketDataProvider("000001", 3, 1, 0).fetch_latest_quote()

    assert quote.name == "上证指数"


@pytest.mark.parametrize(("symbol", "market"), [
    ("110090", "sh"), ("111012", "sh"), ("113050", "sh"), ("118001", "sh"),
    ("123179", "sz"), ("127045", "sz"), ("128100", "sz"),
])
def test_convertible_bond_quote_uses_listed_exchange(monkeypatch, symbol, market) -> None:
    def fake_urlopen(request, timeout):
        market_symbol = f"{market}{symbol}"
        assert request.full_url == f"https://qt.gtimg.cn/q={market_symbol}"
        return FakeResponse(
            f'v_{market_symbol}="51~测试转债~{symbol}~120.50~120.40~0~0~20261201110300~";',
            "gbk",
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    quote = TencentChinaMarketDataProvider(symbol, 3, 1, 0).fetch_latest_quote()

    assert quote.name == "测试转债"
    assert quote.price == 120.50


def test_loads_recent_minute_closes_for_immediate_rsi(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            '"qt":{"sz159952":["51","Test ETF"]},"prec":"2.10","m5":['
            '["202608120930","2.10","2.11","2.12","2.09","1"],'
            '["202608120935","2.11","2.12","2.13","2.10","2"],'
            '["202608120940","2.12","2.13","2.14","2.11","3"]'
            ']}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0, interval="5min")

    quotes = provider.fetch_recent_quotes(2)

    parameters = parse_qs(urlparse(captured["url"]).query)
    assert parameters["param"] == ["sz159952,m5,,2"]
    assert [quote.price for quote in quotes] == [2.12, 2.13]
    assert quotes[-1].timestamp.strftime("%Y-%m-%d %H:%M") == "2026-08-12 09:40"


def test_falls_back_to_cached_quote_without_marking_it_live(monkeypatch, tmp_path) -> None:
    responses = iter(
        [
            FakeResponse(
                'v_sz159952="51~创业板ETF~159952~2.166~2.158~0~0~20260811150000~";',
                "gbk",
            ),
            URLError("offline"),
        ]
    )

    def fake_urlopen(request, timeout):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider(
        "159952", 3, 1, 0, cache_directory=tmp_path
    )

    first = provider.fetch_latest_quote()
    cached = provider.fetch_latest_quote()

    assert first.is_stale is False
    assert cached.price == 2.166
    assert cached.is_stale is True
    assert cached.is_trading is False


def test_parses_intraday_volume_and_filters_after_market_entries(monkeypatch) -> None:
    def fake_urlopen(request, timeout):
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            '"qt":{"sz159952":["51","创业板ETF"]},"prec":"2.10",'
            '"data":{"date":"20260812","data":['
            '"0930 2.100 100 21000.00",'
            '"0931 2.110 130 27330.00",'
            '"1501 2.120 140 29450.00"'
            ']}}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0)

    series = provider.fetch_chart_series("intraday", 240)

    assert series.name == "创业板ETF"
    assert [bar.close for bar in series.bars] == [2.1, 2.11]
    assert [bar.volume for bar in series.bars] == [100, 30]
    assert [bar.amount for bar in series.bars] == [21000, 6330]


def _stock_intraday_response(data: object = None) -> FakeResponse:
    if data is None:
        start = datetime(2026, 10, 28, 9, 30)
        data = {
            "date": "20261028",
            "data": [
                f"{start + timedelta(minutes=index):%H%M} {16 + index / 100:.2f} "
                f"{(index + 1) * 100} {(index + 1) * 160000}"
                for index in range(61)
            ],
        }
    return FakeResponse(json.dumps({
        "code": 0,
        "msg": "",
        "data": {"sz301216": {"qt": {"sz301216": ["51", "万凯新材", "301216", "17.90", "16.20"]}, "data": data}},
    }))


def test_intraday_proxy_loads_complete_minutes_with_volume_and_amount(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        assert timeout == 3
        return _stock_intraday_response()

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    series = TencentChinaMarketDataProvider("301216", 3, 1, 0).fetch_chart_series("intraday", 240)

    assert calls == ["https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query?code=sz301216"]
    assert series.is_stale is False
    assert len(series.bars) == 61
    assert series.bars[0].timestamp.strftime("%Y%m%d %H%M") == "20261028 0930"
    assert series.bars[-1].timestamp.strftime("%Y%m%d %H%M") == "20261028 1030"
    assert all(right.timestamp - left.timestamp == timedelta(minutes=1) for left, right in zip(series.bars, series.bars[1:]))
    assert [bar.close for bar in series.bars] == pytest.approx([16 + index / 100 for index in range(61)])
    assert [bar.volume for bar in series.bars] == [100] * 61
    assert [bar.amount for bar in series.bars] == [160000] * 61


@pytest.mark.parametrize("primary_failure", [
    pytest.param(HTTPError("https://proxy.finance.qq.com/", 501, "Not Implemented", None, None), id="http-501"),
    pytest.param({"date": "20261028", "data": []}, id="empty-series"),
    pytest.param({"date": "20261028", "data": ["0930 bad 100 160000"]}, id="invalid-price"),
    pytest.param({"date": "20261028", "data": "invalid"}, id="invalid-structure"),
])
def test_intraday_failed_proxy_uses_web_backup(monkeypatch, primary_failure) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            if isinstance(primary_failure, Exception):
                raise primary_failure
            return _stock_intraday_response(primary_failure)
        return _stock_intraday_response()

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    series = TencentChinaMarketDataProvider("301216", 3, 1, 0).fetch_chart_series("intraday", 240)

    assert calls == [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query?code=sz301216",
        "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=sz301216",
    ]
    assert len(series.bars) == 61
    assert series.is_stale is False


@pytest.mark.parametrize("day_previous_close", ["15.90", None])
def test_intraday_uses_only_latest_day_when_both_minute_endpoints_fail(
    monkeypatch, day_previous_close
) -> None:
    calls = []
    latest = {"date": "20261028", "data": ["0930 16.29 100 162900", "0931 16.20 150 243900"]}
    if day_previous_close is not None:
        latest["prec"] = day_previous_close

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if "/minute/query" in request.full_url:
            raise HTTPError(request.full_url, 501, "Not Implemented", None, None)
        return _stock_intraday_response([
            {"date": "20261026", "prec": "14.00", "data": ["0930 14.89 900 1340100"]},
            latest,
            {"date": "20261027", "prec": "14.90", "data": ["0930 16.00 800 1280000"]},
        ])

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    series = TencentChinaMarketDataProvider("301216", 3, 1, 0).fetch_chart_series("intraday", 240)

    assert len(calls) == 3
    assert calls[-1] == "https://web.ifzq.gtimg.cn/appstock/app/day/query?code=sz301216"
    assert series.period == "intraday"
    assert series.is_stale is False
    assert [bar.timestamp.strftime("%Y%m%d %H%M") for bar in series.bars] == ["20261028 0930", "20261028 0931"]
    assert [bar.close for bar in series.bars] == [16.29, 16.20]
    assert [bar.volume for bar in series.bars] == [100, 50]
    assert [bar.amount for bar in series.bars] == [162900, 81000]
    assert series.previous_close == (15.90 if day_previous_close is not None else 16.20)


def test_intraday_uses_unchanged_stale_cache_after_all_sources_fail(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "rsi_monitor.market_data.tencent_china.urlopen",
        lambda request, timeout: _stock_intraday_response(),
    )
    provider = TencentChinaMarketDataProvider("301216", 3, 1, 0, cache_directory=tmp_path)
    original = provider.fetch_chart_series("intraday", 240)
    cache_path = tmp_path / "301216_intraday.json"
    original_bytes = cache_path.read_bytes()
    calls = []

    def offline_urlopen(request, timeout):
        calls.append(request.full_url)
        raise URLError("offline")

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", offline_urlopen)
    cached = provider.fetch_chart_series("intraday", 240)

    assert len(calls) == 3
    assert cached.is_stale is True
    assert cached.bars == original.bars
    assert cache_path.read_bytes() == original_bytes


def test_intraday_without_cache_reports_error_after_all_sources_fail(monkeypatch) -> None:
    calls = []

    def offline_urlopen(request, timeout):
        calls.append(request.full_url)
        raise URLError("all sources offline")

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", offline_urlopen)

    with pytest.raises(MarketDataError, match="301216.*intraday.*all sources offline"):
        TencentChinaMarketDataProvider("301216", 3, 1, 0).fetch_chart_series("intraday", 240)
    assert len(calls) == 3


def test_five_day_series_uses_close_before_earliest_day(monkeypatch) -> None:
    def fake_urlopen(request, timeout):
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            '"qt":{"sz159952":["51","创业板ETF"]},"data":['
            '{"date":"20260825","prec":"2.20","data":['
            '"0930 2.210 100 22100.00"]},'
            '{"date":"20260821","prec":"2.00","data":['
            '"0930 2.100 80 16800.00"]}'
            ']}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0)

    series = provider.fetch_chart_series("five_day", 2_000)

    assert series.previous_close == 2.00
    assert [bar.timestamp.strftime("%Y-%m-%d") for bar in series.bars] == [
        "2026-08-21",
        "2026-08-25",
    ]


def test_new_stock_loads_daily_kline_from_new_endpoint_without_cache(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        assert timeout == 3
        return _long_kline_response()

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("002249", 3, 1, 0)

    series = provider.fetch_chart_series("day", 240)

    assert len(calls) == 1
    url = urlparse(calls[0])
    assert (url.scheme, url.netloc, url.path) == (
        "https", "web.ifzq.gtimg.cn", "/appstock/app/newfqkline/get"
    )
    assert parse_qs(url.query)["param"] == ["sz002249,day,,,240,qfq"]
    assert series.symbol == "002249"
    assert series.name == "大洋电机"
    assert series.is_stale is False
    assert [bar.close for bar in series.bars] == [9.11, 9.12]


@pytest.mark.parametrize(
    "primary_error",
    (
        pytest.param(
            HTTPError("https://web.ifzq.gtimg.cn/", 501, "Not Implemented", None, None),
            id="http-501",
        ),
        pytest.param(URLError("offline"), id="url-error"),
        pytest.param(OSError("connection lost"), id="os-error"),
        pytest.param(TimeoutError("timed out"), id="timeout"),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte"),
            id="invalid-encoding",
        ),
        pytest.param(json.JSONDecodeError("invalid JSON", "", 0), id="invalid-json"),
        pytest.param(MarketDataError("K 线接口返回错误"), id="market-data-error"),
    ),
)
def test_long_kline_request_error_uses_backup_and_saves_cache(
    monkeypatch, tmp_path, primary_error
) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise primary_error
        return _long_kline_response()

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("002249", 3, 1, 0, cache_directory=tmp_path)

    series = provider.fetch_chart_series("day", 240)

    urls = [urlparse(url) for url in calls]
    assert [(url.netloc, url.path) for url in urls] == [
        ("web.ifzq.gtimg.cn", "/appstock/app/newfqkline/get"),
        ("proxy.finance.qq.com", "/ifzqgtimg/appstock/app/newfqkline/get"),
    ]
    assert urls[0].query == urls[1].query
    assert parse_qs(urls[1].query)["param"] == ["sz002249,day,,,240,qfq"]
    assert series.is_stale is False
    assert [bar.close for bar in series.bars] == [9.11, 9.12]
    cached = MarketDataCache(tmp_path).load_series("002249", "day")
    assert cached is not None
    assert cached.bars == series.bars


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_long_kline_history_backup_preserves_end_date(monkeypatch, period) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 501, "Not Implemented", None, None)
        return _long_kline_response(period)

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("002249", 3, 1, 0)

    series = provider.fetch_chart_series_before(period, datetime(2026, 10, 28), 240)

    urls = [urlparse(url) for url in calls]
    assert [(url.netloc, url.path) for url in urls] == [
        ("web.ifzq.gtimg.cn", "/appstock/app/newfqkline/get"),
        ("proxy.finance.qq.com", "/ifzqgtimg/appstock/app/newfqkline/get"),
    ]
    assert urls[0].query == urls[1].query
    assert parse_qs(urls[1].query)["param"] == [
        f"sz002249,{period},,2026-10-27,240,qfq"
    ]
    assert series is not None
    assert series.period == period
    assert [bar.timestamp.strftime("%Y-%m-%d") for bar in series.bars] == [
        "2026-10-26", "2026-10-27"
    ]


def test_long_kline_uses_cached_series_when_both_endpoints_fail(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "rsi_monitor.market_data.tencent_china.urlopen",
        lambda request, timeout: _long_kline_response(),
    )
    provider = TencentChinaMarketDataProvider("002249", 3, 2, 0, cache_directory=tmp_path)
    first = provider.fetch_chart_series("day", 240)
    calls = []

    def offline_urlopen(request, timeout):
        calls.append(request.full_url)
        raise URLError("offline")

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", offline_urlopen)

    cached = provider.fetch_chart_series("day", 240)

    assert [urlparse(url).netloc for url in calls] == [
        "web.ifzq.gtimg.cn", "proxy.finance.qq.com",
        "web.ifzq.gtimg.cn", "proxy.finance.qq.com",
    ]
    assert cached.is_stale is True
    assert cached.bars == first.bars


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_fetches_long_kline_history_before_timestamp(monkeypatch, period) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        key = f"qfq{period}"
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            f'"qt":{{"sz159952":["51","创业板ETF"]}},"{key}":['
            '["2024-12-30","2.10","2.11","2.12","2.09","1"],'
            '["2024-12-31","2.11","2.12","2.13","2.10","2"]'
            ']}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 1, 0)

    series = provider.fetch_chart_series_before(
        period, datetime(2025, 1, 2), 240
    )

    parameters = parse_qs(urlparse(captured["url"]).query)
    assert parameters["param"] == [f"sz159952,{period},,2025-01-01,240,qfq"]
    assert series is not None
    assert [bar.timestamp.strftime("%Y-%m-%d") for bar in series.bars] == [
        "2024-12-30",
        "2024-12-31",
    ]


def test_empty_long_kline_history_is_reported_without_retry(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            '"qfqday":[]}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 3, 0)

    assert provider.fetch_chart_series_before("day", datetime(2025, 1, 2), 240) is None
    assert len(calls) == 1


def test_missing_long_kline_field_is_retried_as_an_error(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return FakeResponse(
            '{"code":0,"msg":"","data":{"sz159952":{'
            '"qt":{"sz159952":["51","创业板ETF"]}}}}'
        )

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)
    provider = TencentChinaMarketDataProvider("159952", 3, 2, 0)

    with pytest.raises(MarketDataError):
        provider.fetch_chart_series_before("day", datetime(2025, 1, 2), 240)
    assert len(calls) == 2


def _exchange_quote_line(symbol, timestamp, amount):
    fields = [""] * 36
    fields[1] = "股指"
    fields[2] = symbol[2:]
    fields[30] = timestamp
    fields[35] = f"3000/80000/{amount}"
    return f'v_{symbol}="{"~".join(fields)}";'


def test_fetch_exchange_turnover_reads_both_market_quotes_in_one_request(monkeypatch):
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request.full_url, timeout))
        return FakeResponse("\n".join((
            _exchange_quote_line("sz399001", "20261201100145", 389_749_823_782),
            _exchange_quote_line("sh000001", "20261201100142", 325_370_305_606),
        )), "gbk")

    monkeypatch.setattr("rsi_monitor.market_data.tencent_china.urlopen", fake_urlopen)

    amount, timestamp = fetch_exchange_turnover(3.0)

    assert requests == [("https://qt.gtimg.cn/q=sh000001,sz399001", 3.0)]
    assert amount == 715_120_129_388
    assert timestamp == datetime(2026, 12, 1, 10, 1, 42, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.mark.parametrize(("second_symbol", "second_timestamp", "second_amount"), (
    ("sz002249", "20261201100142", "100"),
    ("sh000001", "20261201100142", "100"),
    ("sz399001", "", "100"),
    ("sz399001", "20261301100142", "100"),
    ("sz399001", "20261130100142", "100"),
    ("sz399001", "20261201100059", "100"),
    ("sz399001", "20261201100142", "nan"),
    ("sz399001", "20261201100142", "0"),
))
def test_fetch_exchange_turnover_requires_complete_coherent_quotes(
    monkeypatch, second_symbol, second_timestamp, second_amount
):
    payload = "\n".join((
        _exchange_quote_line("sh000001", "20261201100145", 100),
        _exchange_quote_line(second_symbol, second_timestamp, second_amount),
    ))
    monkeypatch.setattr(
        "rsi_monitor.market_data.tencent_china.urlopen",
        lambda request, timeout: FakeResponse(payload, "gbk"),
    )

    with pytest.raises(MarketDataError, match="腾讯沪深成交额"):
        fetch_exchange_turnover(3.0)

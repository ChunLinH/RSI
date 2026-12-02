from datetime import datetime

import pytest

from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketQuote
from rsi_monitor.market_data.cache import MarketDataCache


def test_market_cache_round_trips_quote_and_chart_series(tmp_path) -> None:
    cache = MarketDataCache(tmp_path)
    timestamp = datetime.now().astimezone()
    quote = MarketQuote(
        "159952",
        2.199,
        timestamp,
        "创业板ETF",
        1.52,
        cumulative_volume=1_000,
        cumulative_amount=219_900,
        previous_close=2.166,
        total_market_cap=120.75,
        pe_ratio=12.30,
        bid_levels=((2.198, 100),),
        ask_levels=((2.200, 200),),
    )
    auction_bar = MarketBar(timestamp, 2.18, 2.18, 2.18, 2.18, 100, 21_800)
    series = ChartSeries(
        "159952",
        "创业板ETF",
        "1min",
        (MarketBar(timestamp, 2.19, 2.21, 2.18, 2.199, 1000, 219900),),
        2.166,
        auction_bars=(auction_bar,),
    )

    cache.save_quote(quote)
    cache.save_series(series)

    cached_quote = cache.load_quote("159952")
    cached_series = cache.load_series("159952", "1min")
    assert cached_quote is not None
    assert cached_quote.price == 2.199
    assert cached_quote.is_stale is True
    assert cached_quote.is_trading is False
    assert cached_quote.cumulative_volume == 1_000
    assert cached_quote.cumulative_amount == 219_900
    assert cached_quote.previous_close == 2.166
    assert cached_quote.total_market_cap == 120.75
    assert cached_quote.pe_ratio == 12.30
    assert cached_quote.bid_levels == ((2.198, 100),)
    assert cached_quote.ask_levels == ((2.200, 200),)
    assert cached_series is not None
    assert cached_series.bars == series.bars
    assert cached_series.auction_bars == (auction_bar,)
    assert cached_series.is_stale is True


@pytest.mark.parametrize(
    ("levels", "expected"),
    (
        ((), ()),
        (((2.198, 100),), ((2.198, 100),)),
        (
            ((2.198, 100), (0, 0), (2.196, 300)),
            ((2.198, 100), (0, 0), (2.196, 300)),
        ),
        (((0, 0), (2.197, 200)), ((0, 0), (2.197, 200))),
        ((None, (2.197, 200)), ((0, 0), (2.197, 200))),
        (((2.198,), (2.197, 200)), ((0, 0), (2.197, 200))),
        (((0, 0),) * 5, ()),
        (((2.198, 100),) * 6, ((2.198, 100),) * 5),
    ),
)
def test_cached_order_book_preserves_level_positions(tmp_path, levels, expected) -> None:
    cache = MarketDataCache(tmp_path)
    timestamp = datetime.now().astimezone()
    cache.save_quote(
        MarketQuote(
            "159952", 2.199, timestamp, bid_levels=levels, ask_levels=levels
        )
    )

    quote = cache.load_quote("159952")

    assert quote is not None
    assert quote.bid_levels == expected
    assert quote.ask_levels == expected
    assert quote.timestamp == timestamp
    assert quote.is_stale is True
    assert quote.is_trading is False


@pytest.mark.parametrize("cache_kind", ("quote", "day"))
@pytest.mark.parametrize("corrupt_data", (b"\xff\xfeinvalid utf-8", b"{invalid json"))
def test_market_cache_ignores_corrupt_files(
    tmp_path, caplog, cache_kind, corrupt_data
) -> None:
    cache = MarketDataCache(tmp_path)
    path = tmp_path / f"002249_{cache_kind}.json"
    path.write_bytes(corrupt_data)

    cached = (
        cache.load_quote("002249")
        if cache_kind == "quote"
        else cache.load_series("002249", "day")
    )

    assert cached is None
    assert "无法读取行情缓存" in caplog.text
    assert path.read_bytes() == corrupt_data


@pytest.mark.parametrize("cache_kind", ("quote", "day"))
def test_market_cache_replaces_non_utf8_file_with_valid_data(tmp_path, cache_kind) -> None:
    cache = MarketDataCache(tmp_path)
    path = tmp_path / f"002249_{cache_kind}.json"
    path.write_bytes(b"\xff\xfeinvalid utf-8")
    timestamp = datetime.now().astimezone()

    if cache_kind == "quote":
        cache.save_quote(MarketQuote("002249", 9.12, timestamp, name="大洋电机"))
        cached = cache.load_quote("002249")
        assert cached is not None
        assert cached.price == 9.12
    else:
        series = ChartSeries(
            "002249",
            "大洋电机",
            "day",
            (MarketBar(timestamp, 9.10, 9.13, 9.09, 9.12, 200),),
        )
        cache.save_series(series)
        cached = cache.load_series("002249", "day")
        assert cached is not None
        assert cached.bars == series.bars

    assert cached.name == "大洋电机"
    assert cached.is_stale is True
    assert "大洋电机" in path.read_text(encoding="utf-8")

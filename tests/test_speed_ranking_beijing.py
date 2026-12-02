import pytest

from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider


@pytest.mark.parametrize(
    ("symbol", "market_symbol"),
    [
        ("920059", "bj920059"),
        ("430047", "bj430047"),
        ("832278", "bj832278"),
        ("600000", "sh600000"),
        ("688345", "sh688345"),
        ("510300", "sh510300"),
        ("900901", "sh900901"),
        ("000001", "sh000001"),
        ("002112", "sz002112"),
        ("300516", "sz300516"),
        ("159952", "sz159952"),
    ],
)
def test_speed_ranking_stocks_use_their_exchange_for_quotes_and_charts(
    symbol, market_symbol
):
    provider = TencentChinaMarketDataProvider(symbol, 3, 1, 0)
    assert provider._market_symbol == market_symbol


def test_beijing_three_column_intraday_preserves_prices_and_missing_amounts():
    provider = TencentChinaMarketDataProvider("920059", 3, 1, 0)
    bars = provider._parse_trend_entries(
        "20261103", ["0930 10.74 17", "0931 10.67 172", "0932 10.67 217"]
    )
    assert [bar.close for bar in bars] == [10.74, 10.67, 10.67]
    assert [bar.volume for bar in bars] == [17, 155, 45]
    assert all(bar.amount is None for bar in bars)
    assert bars[-1].timestamp.isoformat() == "2026-11-03T09:32:00+08:00"


def test_four_column_intraday_keeps_actual_amount_differences():
    provider = TencentChinaMarketDataProvider("600000", 3, 1, 0)
    bars = provider._parse_trend_entries(
        "20261103", ["0930 10.74 17 18258", "0931 10.67 172 183643"]
    )
    assert [bar.volume for bar in bars] == [17, 155]
    assert [bar.amount for bar in bars] == [18258, 165385]


def test_missing_amount_does_not_turn_next_cumulative_total_into_one_minute_amount():
    provider = TencentChinaMarketDataProvider("920059", 3, 1, 0)
    bars = provider._parse_trend_entries(
        "20261103",
        ["0930 10.74 17", "0931 10.67 172 183643", "0932 10.67 217 231658"],
    )
    assert [bar.amount for bar in bars] == [None, None, 48015]

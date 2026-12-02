from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import batched
from math import isfinite
import re
from urllib.request import Request, urlopen

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider


_BATCH_SIZE = 80
_FUND_SYMBOL = re.compile(r"(?:sh|sz)[0-9]{6}")
_QUOTE_LINE = re.compile(r'v_((?:sh|sz)[0-9]{6})="([^"]*)";')


def _fetch_batch(symbols: tuple[str, ...], timeout_seconds: float) -> list[dict]:
    request = Request(
        f"https://qt.gtimg.cn/q={','.join(symbols)}",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
    )
    with urlopen(request, timeout=timeout_seconds) as response:
        if not 200 <= response.status < 300:
            raise MarketDataError(f"腾讯场内基金行情 HTTP 状态码：{response.status}")
        lines = response.read().decode("gbk").splitlines()

    rows = {}
    for line in lines:
        match = _QUOTE_LINE.fullmatch(line.strip())
        if match is None:
            continue
        symbol, raw = match.groups()
        fields = raw.split("~")
        if len(fields) <= 35 or fields[2] != symbol[2:] or symbol in rows:
            raise MarketDataError(f"{symbol} 的场内基金行情字段无效")
        try:
            if not re.fullmatch(r"[0-9]{14}", fields[30]):
                raise ValueError
            timestamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
        except ValueError as error:
            raise MarketDataError(f"{symbol} 的场内基金行情时间无效") from error
        market_cap = (TencentChinaMarketDataProvider._field_float(fields, 45) or 0.0) * 100_000_000
        rows[symbol] = {
            "symbol": symbol,
            "name": fields[1].strip(),
            "trade": TencentChinaMarketDataProvider._field_float(fields, 3),
            "amount": TencentChinaMarketDataProvider._quote_amount(fields),
            "amplitude": TencentChinaMarketDataProvider._field_float(fields, 43),
            "market_cap": market_cap if isfinite(market_cap) and market_cap > 0 else None,
            "quotedate": timestamp.date().isoformat(),
            "ticktime": timestamp.time().isoformat(),
        }
    if rows.keys() != set(symbols):
        raise MarketDataError("腾讯场内基金行情批次不完整")
    return [rows[symbol] for symbol in symbols]


def fetch_fund_rows(symbols: Collection[str], timeout_seconds: float) -> list[dict]:
    """Return full quotes for an exchange-qualified set of Shanghai/Shenzhen funds."""
    if any(_FUND_SYMBOL.fullmatch(symbol) is None for symbol in symbols):
        raise ValueError("场内基金代码需要沪深市场前缀和六位数字")
    groups = list(batched(sorted(set(symbols)), _BATCH_SIZE))
    if not groups:
        return []
    if len(groups) == 1:
        return _fetch_batch(groups[0], timeout_seconds)
    with ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
        batches = pool.map(lambda group: _fetch_batch(group, timeout_seconds), groups)
        return [row for batch in batches for row in batch]

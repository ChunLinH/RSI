from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import batched
from math import isfinite
import re
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider


_BOND_SYMBOL = re.compile(r"(?:sh(?:110|111|113|118)|sz(?:123|127|128))\d{3}")
_QUOTE_LINE = re.compile(r'v_((?:sh|sz)[0-9]{6})="([^"]*)";')
_BATCH_SIZE = 80


def _fetch_batch(symbols: tuple[str, ...], timeout_seconds: float) -> dict[str, float]:
    request = Request(
        f"https://qt.gtimg.cn/q={','.join(symbols)}",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
    )
    with urlopen(request, timeout=timeout_seconds) as response:
        if not 200 <= response.status < 300:
            raise MarketDataError(f"腾讯转债行情 HTTP 状态码：{response.status}")
        lines = response.read().decode("gbk").splitlines()

    units: dict[str, float] = {}
    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    for line in lines:
        match = _QUOTE_LINE.fullmatch(line.strip())
        if match is None:
            continue
        symbol, raw = match.groups()
        fields = raw.split("~")
        if symbol not in symbols or len(fields) <= 38 or fields[2] != symbol[2:]:
            continue
        if not re.fullmatch(r"[0-9]{14}", fields[30]) or not fields[30].startswith(today):
            continue
        volume = TencentChinaMarketDataProvider._field_float(fields, 36)
        turnover = TencentChinaMarketDataProvider._field_float(fields, 38)
        if volume is None or turnover is None or volume <= 0 or turnover <= 0:
            continue
        # Tencent reports volume in lots of ten bonds and turnover in percent.
        # Shenzhen volumes may include partial lots; account for source rounding
        # in both fields so the estimate errs on the low side.
        outstanding = (volume - 1) * 10 * 100 / (turnover + 0.01)
        if isfinite(outstanding) and outstanding > 0:
            units[symbol] = outstanding
    return units


def fetch_bond_outstanding_units(symbols: Collection[str], timeout_seconds: float) -> dict[str, float]:
    """Estimate a conservative bound on outstanding units using turnover and volume."""
    if any(_BOND_SYMBOL.fullmatch(symbol) is None for symbol in symbols):
        raise ValueError("转债代码需要沪深市场前缀和六位数字")
    groups = list(batched(sorted(set(symbols)), _BATCH_SIZE))
    if not groups:
        return {}
    if len(groups) == 1:
        return _fetch_batch(groups[0], timeout_seconds)
    with ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
        batches = pool.map(lambda group: _fetch_batch(group, timeout_seconds), groups)
        return {symbol: units for batch in batches for symbol, units in batch.items()}

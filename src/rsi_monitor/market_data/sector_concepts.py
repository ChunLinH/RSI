"""同花顺 F10 行业与概念表成员，保留公开页面的原始顺序。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from html import unescape
import re
from threading import Lock
from time import monotonic
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError


_TZ = ZoneInfo("Asia/Shanghai")
_F10 = "https://basic.10jqka.com.cn/"


@dataclass(frozen=True)
class SectorSnapshot:
    symbol: str
    industry: str
    concepts: tuple[str, ...]
    fetched_at: datetime


def _read(url: str, timeout: float, *, referer: str, encoding: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode(encoding)


def _parse_industry(html: str) -> str:
    match = re.search(r'<p[^>]*class="threecate[^"]*"[^>]*>\s*三级行业分类：\s*<span[^>]*>([^<]+)', html)
    if match is None:
        return ""
    parts = unescape(match.group(1)).split("（", 1)[0].strip().split(" -- ")
    return parts[1].strip("Ⅱ ") if len(parts) > 1 else parts[0].strip()


def _parse_concepts(html: str) -> tuple[tuple[str, str], ...]:
    matches = re.findall(r'<td\s+class="gnName"\s+clid="(\d{6})"[^>]*>(.*?)</td>', html, flags=re.S)
    memberships = (
        (code, unescape(re.sub(r"<[^>]*>", "", name)).strip())
        for code, name in matches
    )
    return tuple(dict.fromkeys((code, name) for code, name in memberships if name))


class SectorConceptProvider:
    """缓存 F10 行业和概念归属；失败后短期重试，不获取分时行情。"""

    def __init__(self, timeout_seconds: float = 3.0) -> None:
        self._timeout = timeout_seconds
        self._lock = Lock()
        self._membership: dict[str, tuple[float, str, tuple[tuple[str, str], ...]]] = {}

    def _page(self, symbol: str, name: str) -> str:
        return _read(f"{_F10}{symbol}/{name}.html", self._timeout, referer=_F10, encoding="gb18030")

    def _fetch_membership(self, symbol: str) -> tuple[str, tuple[tuple[str, str], ...]]:
        now = monotonic()
        with self._lock:
            cached = self._membership.get(symbol)
        if cached and cached[0] > now:
            return cached[1:]
        industry = ""
        memberships: tuple[tuple[str, str], ...] = ()
        failed = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            field = pool.submit(self._page, symbol, "field")
            concept = pool.submit(self._page, symbol, "concept")
            try:
                industry = _parse_industry(field.result())
                failed |= not bool(industry)
            except (OSError, UnicodeError, ValueError):
                failed = True
            try:
                content = concept.result()
                memberships = _parse_concepts(content)
                failed |= not bool(memberships) and "gnContent" not in content
            except (OSError, UnicodeError, ValueError):
                failed = True
        if not industry and not memberships and cached:
            industry, memberships = cached[1:]
        if not industry and not memberships:
            raise MarketDataError(f"{symbol} 的行业及概念数据不可用")
        with self._lock:
            self._membership[symbol] = (now + (30 if failed else 86400), industry, memberships)
        return industry, memberships

    def fetch(self, symbol: str) -> SectorSnapshot:
        now = datetime.now(_TZ)
        if not re.fullmatch(r"(?:00|30|60|68|43|83|87|88|92)\d{4}", symbol):
            return SectorSnapshot(symbol, "", (), now)
        industry, memberships = self._fetch_membership(symbol)
        names = tuple(dict.fromkeys(name for _, name in memberships if name))[:5]
        return SectorSnapshot(symbol, industry, names, datetime.now(_TZ))

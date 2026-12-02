"""Exchange-published lists of Shanghai and Shenzhen same-day trading non-bond funds."""

from concurrent.futures import ThreadPoolExecutor
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from rsi_monitor.market_data.base import MarketDataError


_SSE_URL = "https://query.sse.com.cn/commonSoaQuery.do"
_SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
_SSE_LIST = "https://www.sse.com.cn/assortment/fund/list/"
_SZSE_LIST = "https://fund.szse.cn/marketdata/fundslist/index.html"
_SSE_NON_BOND_SUBCLASSES = {"05", "06", "11", "33"}  # Money, gold, LOF, cross-border.
_SZSE_NON_BOND_TYPES = {"股票基金", "混合基金", "货币市场基金", "其它基金"}
_BOND_FUND_NAME = re.compile(r"债|短融")


def _request(url: str, params: dict, referer: str, timeout: float):
    request = Request(f"{url}?{urlencode(params)}", headers={
        "User-Agent": "Mozilla/5.0", "Referer": referer, "Accept": "application/json",
    })
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def _symbols(codes: list[str], count: int, market: str) -> frozenset[str]:
    result = frozenset(market + code for code in codes if re.fullmatch(r"[0-9]{6}", code))
    if count <= 0 or len(codes) != count or len(result) != count:
        raise ValueError("当日回转基金名单不完整或代码重复")
    return result


def _shanghai(timeout: float) -> frozenset[str]:
    # The SSE fund directory uses swingTrade=是 for its 当日回转交易基金 tab.
    codes = []
    excluded = set()
    page = 1
    while True:
        payload = _request(_SSE_URL, {
            "sqlId": "FUND_LIST", "swingTrade": "是", "isPagination": "true",
            "pageHelp.pageSize": 2000, "pageHelp.pageNo": page, "pageHelp.beginPage": page,
            "pageHelp.endPage": page, "pageHelp.cacheSize": 1,
        }, _SSE_LIST, timeout)
        meta = payload["pageHelp"]
        if payload.get("sqlId") != "FUND_LIST" or int(meta["pageNo"]) != page:
            raise ValueError("上交所基金名单分页无效")
        for row in payload["result"]:
            code = row["fundCode"]
            codes.append(code)
            # Overseas bond LOFs share a subclass with equity and commodity LOFs.
            descriptions = (row.get("secNameFull"), row.get("fundAbbr"), row.get("INDEX_NAME"))
            if row.get("subClass") not in _SSE_NON_BOND_SUBCLASSES or any(
                _BOND_FUND_NAME.search(value or "") for value in descriptions
            ):
                excluded.add("sh" + code)
        if page >= int(meta["pageCount"]):
            return _symbols(codes, int(meta["total"]), "sh") - excluded
        page += 1


def _shenzhen_page(page: int, timeout: float) -> tuple[dict, list[tuple[str, bool]]]:
    report = _request(_SZSE_URL, {
        "SHOWTYPE": "JSON", "CATALOGID": "1000_lf", "TABKEY": "tab3", "tab3PAGENO": page,
    }, _SZSE_LIST, timeout)
    for tab in report:
        meta = tab["metadata"]
        if meta.get("tabkey") == "tab3" and meta.get("name") == "日内回转交易基金列表":
            if int(meta["pageno"]) != page:
                raise ValueError("深交所基金名单页号错误")
            # The fund-code column is an HTML link; only use its visible value.
            rows = [
                (
                    re.sub(r"<[^>]+>", "", row["sys_key"]).strip(),
                    row.get("tzlb") in _SZSE_NON_BOND_TYPES
                    and not _BOND_FUND_NAME.search(re.sub(r"<[^>]+>", "", row.get("jjjcurl") or "")),
                )
                for row in tab["data"]
            ]
            return meta, rows
    raise ValueError("未找到深交所日内回转交易基金列表")


def _shenzhen(timeout: float) -> frozenset[str]:
    first, rows = _shenzhen_page(1, timeout)
    pages, count = int(first["pagecount"]), int(first["recordcount"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for meta, items in pool.map(lambda n: _shenzhen_page(n, timeout), range(2, pages + 1)):
            if (int(meta["pagecount"]) != pages or int(meta["recordcount"]) != count
                    or meta["subname"] != first["subname"]):
                raise ValueError("深交所回转基金名单在分页期间发生变化")
            rows.extend(items)
    all_symbols = _symbols([code for code, _ in rows], count, "sz")
    return all_symbols - {"sz" + code for code, eligible in rows if not eligible}


def fetch_t0_fund_symbols(timeout_seconds: float) -> frozenset[str]:
    """Return eligible non-bond ETFs and LOFs from both official lists."""
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            shanghai = pool.submit(_shanghai, timeout_seconds)
            shenzhen = pool.submit(_shenzhen, timeout_seconds)
            return shanghai.result() | shenzhen.result()
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise MarketDataError(f"获取沪深当日回转基金名单失败：{error}") from error

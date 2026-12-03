from threading import Barrier

import pytest

from rsi_monitor.market_data import sector_concepts as concepts
from rsi_monitor.market_data.base import MarketDataError


_FIELD = """
<p class="threecate fl">三级行业分类：<span class="tip f14">电力设备 -- 风电设备 -- 风电整机 （共<strong>6</strong>家）</span></p>
<a href="http://index.10jqka.com.cn/list/field/0881280/" class="fr more" target="_blank">更多</a>
"""
_CONCEPT = """
<table class="gnContent">
<td class="gnName"  clid="886078"> 商业航天 </td>
<td class="gnName"  clid="885641"> 风电 </td>
<td class="gnName"  clid="886078"> 商业航天 </td>
</table>
"""


def test_parses_industry_and_real_concept_memberships_in_table_order():
    assert concepts._parse_industry(_FIELD) == "风电设备"
    assert concepts._parse_concepts(_CONCEPT) == (("886078", "商业航天"), ("885641", "风电"))


def test_concept_parser_removes_markup_and_blank_names_without_sorting():
    html = """<table class="gnContent">
      <td class="gnName" clid="886999"><b>  </b></td>
      <td class="gnName" clid="886998"> &nbsp; </td>
      <td class="gnName" clid="886500"><a>储能</a></td>
      <td class="gnName" clid="885001">风电&amp;设备</td>
      <td class="gnName" clid="886500">储能</td>
    </table>"""
    assert concepts._parse_concepts(html) == (("886500", "储能"), ("885001", "风电&设备"))


def test_provider_only_fetches_f10_pages_and_caches_membership(monkeypatch):
    urls = []
    current = [100.0]

    def read(url, timeout, *, referer, encoding):
        urls.append(url)
        assert timeout == 2.5
        assert referer == "https://basic.10jqka.com.cn/"
        assert encoding == "gb18030"
        if url.endswith("/002202/field.html"):
            return _FIELD
        if url.endswith("/002202/concept.html"):
            return _CONCEPT
        pytest.fail(f"不应获取F10以外的分时行情：{url}")

    monkeypatch.setattr(concepts, "_read", read)
    monkeypatch.setattr(concepts, "monotonic", lambda: current[0])
    provider = concepts.SectorConceptProvider(2.5)
    first = provider.fetch("002202")
    assert first.symbol == "002202"
    assert first.industry == "风电设备"
    assert first.concepts == ("商业航天", "风电")
    assert first.fetched_at.utcoffset().total_seconds() == 8 * 3600
    assert len(urls) == 2
    assert not hasattr(first, "stock_points")
    assert not hasattr(first, "sectors")
    current[0] += 86399
    assert provider.fetch("002202").concepts == first.concepts
    assert len(urls) == 2
    current[0] += 2
    provider.fetch("002202")
    assert len(urls) == 4


def test_provider_reads_industry_and_concept_pages_concurrently(monkeypatch):
    barrier = Barrier(2)

    def page(symbol, name):
        barrier.wait(timeout=2)
        return _FIELD if name == "field" else _CONCEPT

    provider = concepts.SectorConceptProvider()
    monkeypatch.setattr(provider, "_page", page)
    assert provider.fetch("002202").industry == "风电设备"


def test_provider_limits_to_five_unique_names_in_source_order(monkeypatch):
    html = '<table class="gnContent">' + "".join(
        f'<td class="gnName" clid="{code}">{name}</td>'
        for code, name in (
            (886090, "商业航天"), (886020, "风电"), (885001, "商业航天"),
            (886100, "储能"), (885000, "机器人概念"), (885500, "融资融券"),
            (885300, "深股通"),
        )
    ) + "</table>"
    provider = concepts.SectorConceptProvider()
    monkeypatch.setattr(provider, "_page", lambda symbol, name: _FIELD if name == "field" else html)
    assert provider.fetch("002202").concepts == ("商业航天", "风电", "储能", "机器人概念", "融资融券")


@pytest.mark.parametrize("failed_page", ("field", "concept"))
def test_partial_page_failure_preserves_available_data_and_retries_after_30_seconds(monkeypatch, failed_page):
    provider = concepts.SectorConceptProvider()
    current = [100.0]
    calls = []
    fail = [True]

    def page(symbol, name):
        calls.append(name)
        if fail[0] and name == failed_page:
            raise TimeoutError("offline")
        return _FIELD if name == "field" else _CONCEPT

    monkeypatch.setattr(concepts, "monotonic", lambda: current[0])
    monkeypatch.setattr(provider, "_page", page)
    first = provider.fetch("002202")
    assert first.industry == ("" if failed_page == "field" else "风电设备")
    assert first.concepts == (() if failed_page == "concept" else ("商业航天", "风电"))
    current[0] += 29
    provider.fetch("002202")
    assert len(calls) == 2
    fail[0] = False
    current[0] += 2
    recovered = provider.fetch("002202")
    assert len(calls) == 4
    assert recovered.industry == "风电设备"
    assert recovered.concepts == ("商业航天", "风电")


def test_complete_failure_reuses_previous_membership_without_overwriting_it(monkeypatch):
    provider = concepts.SectorConceptProvider()
    current = [100.0]
    calls = []
    fail = [False]

    def page(symbol, name):
        calls.append(name)
        if fail[0]:
            raise TimeoutError("offline")
        return _FIELD if name == "field" else _CONCEPT

    monkeypatch.setattr(concepts, "monotonic", lambda: current[0])
    monkeypatch.setattr(provider, "_page", page)
    first = provider.fetch("002202")
    fail[0] = True
    current[0] += 86401
    fallback = provider.fetch("002202")
    assert fallback.industry == first.industry
    assert fallback.concepts == first.concepts
    current[0] += 29
    provider.fetch("002202")
    assert len(calls) == 4
    current[0] += 2
    provider.fetch("002202")
    assert len(calls) == 6


def test_complete_failure_without_cache_raises(monkeypatch):
    provider = concepts.SectorConceptProvider()
    monkeypatch.setattr(provider, "_page", lambda *args: "upstream error page")
    with pytest.raises(MarketDataError, match="行业及概念数据不可用"):
        provider.fetch("002202")


def test_valid_empty_concept_table_has_no_fabricated_membership_and_uses_daily_cache(monkeypatch):
    provider = concepts.SectorConceptProvider()
    current = [100.0]
    calls = []

    def page(symbol, name):
        calls.append(name)
        return _FIELD if name == "field" else '<table class="gnContent"></table>'

    monkeypatch.setattr(concepts, "monotonic", lambda: current[0])
    monkeypatch.setattr(provider, "_page", page)
    snapshot = provider.fetch("002202")
    assert snapshot.industry == "风电设备"
    assert snapshot.concepts == ()
    current[0] += 31
    provider.fetch("002202")
    assert len(calls) == 2


@pytest.mark.parametrize("symbol", ("159952", "510300", "123456", "not-a-stock"))
def test_unsupported_symbol_avoids_network_requests(monkeypatch, symbol):
    provider = concepts.SectorConceptProvider()
    monkeypatch.setattr(provider, "_page", lambda *args: pytest.fail("unsupported symbol network request"))
    snapshot = provider.fetch(symbol)
    assert snapshot.symbol == symbol
    assert snapshot.industry == ""
    assert snapshot.concepts == ()

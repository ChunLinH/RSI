from datetime import datetime
import json
from zoneinfo import ZoneInfo

from rsi_monitor.market_data import sector_concepts as concepts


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
_TIMEZONE = ZoneInfo("Asia/Shanghai")


def _series(key, name, date="20261201"):
    payload = {key: {"name": name, "pre": "100", "date": date,
                     "data": "0930,98;0931,99;0932,101;0933,102;1200,50;0934,0;0935,nan"}}
    return f"quotebridge_v6_time_{key}_last({json.dumps(payload)})"


def test_parses_industry_and_real_concept_memberships():
    assert concepts._parse_industry(_FIELD) == ("风电设备", "881280")
    assert concepts._parse_concepts(_CONCEPT) == (("886078", "商业航天"), ("885641", "风电"))


def test_parses_board_intraday_series_and_previous_close():
    series = concepts._parse_series(_series("bk_886078", "商业航天"), "bk_886078", False)
    assert series.name == "商业航天"
    assert series.previous_close == 100
    assert series.code == "886078"
    assert series.points[0] == (datetime(2026, 12, 1, 9, 30, tzinfo=_TIMEZONE), 98)
    assert series.points[-1] == (datetime(2026, 12, 1, 9, 33, tzinfo=_TIMEZONE), 102)
    assert round(series.change_percent, 4) == 2
    assert len(series.points) == 4


def test_provider_caches_membership_and_series_and_ignores_prior_date(monkeypatch):
    urls = []

    def read(url, timeout, *, referer, encoding):
        urls.append(url)
        if url.endswith("field.html"):
            return _FIELD
        if url.endswith("concept.html"):
            return _CONCEPT
        key = url.split("/")[-2]
        names = {"bk_881280": "风电设备", "bk_886078": "商业航天", "bk_885641": "风电", "33_002202": "金风科技"}
        return _series(key, names[key], "20261130" if key == "bk_885641" else "20261201")

    monkeypatch.setattr(concepts, "_read", read)
    provider = concepts.SectorConceptProvider()
    first = provider.fetch("002202")
    assert first.industry == "风电设备"
    assert first.concepts == ("商业航天", "风电")
    assert [sector.name for sector in first.sectors] == ["风电设备", "商业航天"]
    assert first.sectors[0].is_industry
    assert first.stock_previous_close == 100
    assert len(urls) == 6
    second = provider.fetch("002202")
    assert second.stock_points == first.stock_points
    assert len(urls) == 6


def test_provider_returns_membership_when_series_requests_fail(monkeypatch):
    def read(url, timeout, *, referer, encoding):
        if url.endswith("field.html"):
            return _FIELD
        if url.endswith("concept.html"):
            return _CONCEPT
        raise TimeoutError

    monkeypatch.setattr(concepts, "_read", read)
    snapshot = concepts.SectorConceptProvider().fetch("002202")
    assert snapshot.industry == "风电设备"
    assert "商业航天" in snapshot.concepts
    assert not snapshot.stock_points
    assert not snapshot.sectors

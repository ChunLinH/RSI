from types import SimpleNamespace

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.sector_linkage import SectorLinkageProvider, SectorOverview


def provider(industry="风电设备", concepts=("商业航天", "风电", "储能")):
    class Source:
        def fetch(self, symbol):
            return SimpleNamespace(industry=industry, concepts=concepts)
    return SectorLinkageProvider(source=Source())


def test_overview_contract_contains_industry_and_concepts_instead_of_linkage_scores():
    result = provider().fetch("002202")
    assert result == SectorOverview("002202", "风电设备", ("商业航天", "风电", "储能"), result.tooltip)
    assert not hasattr(result, "linkage")
    assert not hasattr(result, "change_percent")
    assert result.tooltip.splitlines() == [
        "来源：同花顺 F10（概念表原顺序，最多 5 个）",
        "所属行业：风电设备",
        "同花顺概念：商业航天、风电、储能",
    ]


def test_overview_limits_to_first_five_unique_nonblank_source_names():
    names = (" 商业航天 ", "", "  ", "风电", "商业航天", " 储能", "机器人概念", "融资融券", "深股通")
    result = provider(" 风电设备 ", names).fetch("002202")
    assert result.industry == "风电设备"
    assert result.concepts == ("商业航天", "风电", "储能", "机器人概念", "融资融券")
    assert "商业航天、风电、储能、机器人概念、融资融券" in result.tooltip
    assert "深股通" not in result.tooltip


@pytest.mark.parametrize("names", (("储能", "风电", "商业航天"), ("风电", "商业航天", "储能")))
def test_source_reordering_is_used_directly_without_local_ranking(names):
    result = provider(concepts=names).fetch("002202")
    assert result.concepts == names
    assert "、".join(names) in result.tooltip
    assert "相关系数" not in result.tooltip
    assert "联动" not in result.tooltip


@pytest.mark.parametrize("industry,names", (("风电设备", ()), ("", ("商业航天",)), ("", ())))
def test_partial_or_empty_memberships_remain_explicit(industry, names):
    result = provider(industry, names).fetch("002202")
    assert result.industry == (industry or None)
    assert result.concepts == names
    assert f"所属行业：{industry or '暂无'}" in result.tooltip
    assert f"同花顺概念：{'、'.join(names) or '暂无'}" in result.tooltip
    assert "排名" not in result.tooltip


@pytest.mark.parametrize("error", (MarketDataError("offline"), TimeoutError("offline"), ValueError("bad page")))
def test_provider_failure_is_same_source_unavailable_with_no_invented_fields(error):
    class Source:
        def fetch(self, symbol):
            raise error
    result = SectorLinkageProvider(source=Source()).fetch("002202")
    assert result.symbol == "002202"
    assert result.industry is None
    assert result.concepts == ()
    assert "同花顺 F10" in result.tooltip
    assert "行业及概念暂不可用" in result.tooltip

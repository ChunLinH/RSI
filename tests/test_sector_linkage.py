from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.sector_concepts import SectorSeries
from rsi_monitor.market_data.sector_linkage import SectorLinkageProvider, rank_sector_linkage


_START = datetime(2026, 12, 1, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
_RETURNS = (0.006, -0.003, 0.008, -0.002, 0.007, -0.001, 0.005, -0.004, 0.009, 0.002)


def _points(returns=_RETURNS, *, start=_START):
    points = [(start, 100.0)]
    for index, change in enumerate(returns, start=1):
        points.append((start + timedelta(minutes=index * 3), points[-1][1] * (1 + change)))
    return tuple(points)


def _sector(name, points, *, industry=False):
    return SectorSeries(
        name=name, code="886078", is_industry=industry, points=points,
        change_percent=None, previous_close=100,
    )


def test_concept_outranks_industry_with_inverse_intraday_co_movement():
    industry = _sector("风电设备", _points(tuple(0.006 - value / 2 for value in _RETURNS)), industry=True)
    commercial_space = _sector("商业航天", _points(tuple(value / 2 for value in _RETURNS)))
    ranked = rank_sector_linkage(_points(), (industry, commercial_space), stock_previous_close=100)
    assert [result.sector.name for result in ranked] == ["商业航天"]
    assert ranked[0].correlation == pytest.approx(1)
    assert ranked[0].samples == 10
    assert ranked[0].stock_change_percent > 0
    assert ranked[0].sector_change_percent > 0


def test_same_direction_falling_stock_can_have_valid_linkage():
    changes = tuple(-change for change in _RETURNS)
    ranked = rank_sector_linkage(
        _points(changes), (_sector("商业航天", _points(tuple(change / 2 for change in changes))),),
        stock_previous_close=100,
    )
    assert len(ranked) == 1
    assert ranked[0].stock_change_percent < 0
    assert ranked[0].sector_change_percent < 0


@pytest.mark.parametrize("points", [
    _points((0.0,) * 10),
    _points(tuple(-change for change in _RETURNS)),
    _points(_RETURNS[:6]),
    _points(start=_START - timedelta(days=1)),
    _points(start=_START - timedelta(minutes=6), returns=_RETURNS[:-2]),
])
def test_flat_opposite_short_old_or_delayed_series_are_excluded(points):
    assert rank_sector_linkage(_points(), (_sector("商业航天", points),)) == ()


def test_latest_day_is_used_and_duplicate_points_are_merged():
    prior = _points(start=_START - timedelta(days=1))
    current = _points()
    sector = _sector("商业航天", (*prior, *current, current[-1]))
    result = rank_sector_linkage((*prior, *current, current[-1]), (sector,))
    assert result[0].samples == len(_RETURNS)


def test_provider_keeps_membership_when_linkage_is_unavailable():
    class Source:
        def fetch(self, symbol):
            return SimpleNamespace(
                industry="风电设备", concepts=("商业航天", "储能"), stock_points=(),
                sectors=(), stock_previous_close=None,
            )

    result = SectorLinkageProvider(source=Source()).fetch("002202")
    assert result.industry == "风电设备"
    assert result.linkage is None
    assert result.change_percent is None
    assert "商业航天、储能" in result.tooltip
    assert "暂无达到条件" in result.tooltip


def test_provider_reports_linkage_name_change_and_trade_date():
    class Source:
        def fetch(self, symbol):
            return SimpleNamespace(
                industry="风电设备", concepts=("商业航天", "储能"),
                stock_points=_points(), stock_previous_close=100,
                sectors=(_sector("商业航天", _points()),),
            )

    result = SectorLinkageProvider(source=Source()).fetch("002202")
    assert result.industry == "风电设备"
    assert result.linkage == "商业航天"
    assert result.change_percent > 0
    assert "分时相关系数 1.00" in result.tooltip
    assert "2026-12-01 10:00" in result.tooltip


def test_provider_network_failure_does_not_raise():
    class Source:
        def fetch(self, symbol):
            raise MarketDataError("offline")

    result = SectorLinkageProvider(source=Source()).fetch("002202")
    assert result.industry is None
    assert result.linkage is None
    assert "暂不可用" in result.tooltip

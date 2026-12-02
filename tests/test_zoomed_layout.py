from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QRectF

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def chart_data(period: str = "day") -> MarketChartData:
    bars = tuple(
        MarketBar(
            datetime(2025, 1, 1) + timedelta(days=index),
            100 + index * 0.1,
            101 + index * 0.1,
            99 + index * 0.1,
            100.5 + index * 0.1,
            1_000 + index,
        )
        for index in range(240)
    )
    series = ChartSeries("TEST", "测试", period, bars)
    return MarketChartData(
        "TEST", "测试", bars[-1].close, 50, 0, bars[-1].timestamp,
        period, series=series,
    )


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_deep_zoom_gives_price_panel_more_vertical_room(qtbot, period) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    panel.set_data(chart_data(period))

    normal = panel._chart_rectangles()
    panel._zoom_ranges[period] = (0, 20, 240)
    zoomed = panel._chart_rectangles()

    assert zoomed[0].height() > normal[0].height() * 1.1
    assert zoomed[1].height() >= normal[1].height() * 0.8
    assert zoomed[2].height() >= normal[2].height() * 0.65
    assert zoomed[0].bottom() < zoomed[1].top()
    assert zoomed[1].bottom() < zoomed[2].top()
    assert zoomed[2].bottom() <= panel.height() - 34


def test_deep_zoom_keeps_candle_body_compact() -> None:
    panel = IntradayChartPanel()
    chart = QRectF(48, 0, 656, 300)
    positions = panel._bar_x_positions(
        chart,
        tuple(
            MarketBar(datetime(2026, 1, 1) + timedelta(days=index), 1, 1, 1, 1, 1)
            for index in range(20)
        ),
        "day",
    )

    assert panel._bar_body_width(chart, positions, 20) <= 10


def test_zoomed_layout_returns_to_normal_after_zoom_out(qtbot) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    panel.set_data(chart_data())

    normal = panel._chart_rectangles()
    panel._zoom_ranges["day"] = (0, 20, 240)
    assert panel._chart_rectangles()[0].height() > normal[0].height()
    panel._zoom_ranges["day"] = (60, 240, 240)
    restored = panel._chart_rectangles()

    assert restored[0].height() == pytest.approx(normal[0].height())
    assert restored[1].height() == pytest.approx(normal[1].height())
    assert restored[2].height() == pytest.approx(normal[2].height())

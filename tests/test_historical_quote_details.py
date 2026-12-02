from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage

from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketQuote
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def history_data(period: str = "day") -> MarketChartData:
    bars = tuple(
        MarketBar(
            datetime(2026, 10, 20) + timedelta(days=index),
            10 + index,
            12 + index,
            9 + index,
            11 + index,
            1000 + index,
            200_000 + index,
        )
        for index in range(5)
    )
    quote = MarketQuote(
        "301124", 99, datetime(2026, 10, 30), previous_close=98,
        open_price=97, high_price=101, low_price=96,
        total_market_cap=1500, pe_ratio=29, turnover_rate=2,
    )
    return MarketChartData(
        "301124", "汇川技术", 99, 50, 1, quote.timestamp, period,
        series=ChartSeries("301124", "汇川技术", period, bars, 98),
        quote=quote,
    )


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_historical_selection_uses_close_before_visible_range(qtbot, period) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = history_data(period)
    panel.set_data(data)
    panel._zoom_ranges[period] = (2, 5, 5)
    main, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(main, data.series.bars[2:], period)
    panel._mouse_position = QPointF(positions[0], main.center().y())

    bar, previous_close = panel._overview_bar_selection(data, main)
    rows = panel._historical_overview_rows(period, bar, previous_close)

    assert bar.timestamp == datetime(2026, 10, 22)
    assert previous_close == 12
    assert rows[0] == ("开盘", "12.000", "收盘", "13.000")
    assert rows[2][-1] == "+8.33%"
    assert rows[3] == ("成交量", "1002", "成交额", "20.00万")
    assert rows[4] == ("换手率", "--", "振幅", "+25.00%")
    assert rows[5] == ("市值", "--", "PE", "--")


def test_first_historical_bar_does_not_use_todays_previous_close(qtbot) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = history_data()
    panel.set_data(data)
    main, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(main, data.series.bars, "day")
    panel._mouse_position = QPointF(positions[0], main.center().y())

    bar, previous_close = panel._overview_bar_selection(data, main)
    rows = panel._historical_overview_rows("day", bar, previous_close)

    assert previous_close is None
    assert rows[2] == ("昨收", "--", "涨跌", "--")
    assert rows[4][-1] == "--"


@pytest.mark.parametrize("period", ("day", "week", "month"))
@pytest.mark.parametrize("adjustment", ("qfq", "hfq"))
def test_historical_turnover_uses_selected_bar_not_live_quote(qtbot, period, adjustment) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = history_data(period)
    bars = tuple(replace(bar, turnover_rate=7.81 + index) for index, bar in enumerate(data.series.bars))
    data = replace(data, series=replace(data.series, bars=bars, adjustment=adjustment))
    panel.set_data(data)
    main, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(main, bars, period)
    captured = []
    panel._draw_overview_row = lambda _p, _r, _y, *values: captured.append(values)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)

    for index in (1, 3):
        captured.clear()
        panel._mouse_position = QPointF(positions[index], main.center().y())
        panel.render(image)
        assert captured[4][0:2] == ("换手率", f"{7.81 + index:.2f}%")


def test_zero_historical_turnover_is_shown_as_zero() -> None:
    bar = replace(history_data().series.bars[0], turnover_rate=0)
    assert IntradayChartPanel._historical_overview_rows("day", bar, None)[4][1] == "0.00%"


def test_quote_panel_restores_live_values_when_pointer_leaves_kline(qtbot) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = history_data()
    panel.set_data(data)
    main, _, _ = panel._chart_rectangles()
    panel._mouse_position = main.center()
    captured = []
    panel._draw_overview_row = lambda _p, _r, _y, *values: captured.append(values)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)

    panel.render(image)
    assert captured[-1] == ("市值", "--", "PE", "--")
    assert captured[0][0] == "开盘"

    captured.clear()
    panel._mouse_position = QPointF(10, 10)
    panel.render(image)
    assert captured[-1] == ("市值", "1500.00亿", "PE", "29.00")
    assert captured[0] == ("今开", "97.000", "昨收", "98.000")


def test_historical_details_render_without_live_quote(qtbot) -> None:
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = replace(history_data(), quote=None)
    panel.set_data(data)
    main, _, _ = panel._chart_rectangles()
    panel._mouse_position = main.center()
    captured = []
    panel._draw_overview_row = lambda _p, _r, _y, *values: captured.append(values)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)

    panel.render(image)

    assert len(captured) == 6
    assert captured[0] == ("开盘", "12.000", "收盘", "13.000")

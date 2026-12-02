from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def chart_data(period="day", adjustment="qfq", latest=240, adjusted_latest=480):
    bars = tuple(
        MarketBar(datetime(2026, 10, 1) + timedelta(days=index),
                  90 + index, 110 + index, 80 + index, 100 + index, 1000)
        for index in range(30)
    )
    return MarketChartData(
        "300750", "宁德时代", latest, 50, 1, datetime(2026, 11, 3), period,
        ChartSeries("300750", "宁德时代", period, bars,
                    adjustment=adjustment, adjusted_latest_price=adjusted_latest),
    )


@pytest.fixture
def panel(qtbot):
    widget = IntradayChartPanel()
    widget.set_auto_hide_on_focus_loss(False)
    qtbot.addWidget(widget)
    widget.set_data(chart_data())
    widget.show()
    return widget


def test_adjustment_selector_has_two_modes_and_programmatic_sync_is_silent(panel):
    changed = []
    panel.adjustment_selected.connect(changed.append)

    assert panel.adjustment == "qfq"
    assert [panel._adjustment_selector.itemText(i) for i in range(2)] == ["前复权", "后复权"]
    panel.set_adjustment("hfq")

    assert panel.adjustment == "hfq"
    assert panel._adjustment_selector.currentText() == "后复权"
    assert changed == []
    with pytest.raises(ValueError):
        panel.set_adjustment("raw")


def test_user_switch_requests_the_selected_mode_and_resets_historical_interaction(panel):
    changed = []
    panel.adjustment_selected.connect(changed.append)
    panel._zoom_ranges["day"] = (0, 20, 100)
    panel._zoom_ranges["5min"] = (0, 10, 50)
    panel._history_request_period = "day"
    panel._history_exhausted_periods.add("month")
    panel._mouse_position = QPointF(200, 150)
    panel._pan_start_position = QPointF(190, 150)
    panel._pan_start_range = (0, 20, 100)
    panel._is_panning = True

    panel._adjustment_selector.setCurrentIndex(1)

    assert changed == ["hfq"]
    assert panel.adjustment == "hfq"
    assert "day" not in panel._zoom_ranges
    assert panel._zoom_ranges["5min"] == (0, 10, 50)
    assert panel._mouse_position is None
    assert panel._pan_start_position is None
    assert panel._pan_start_range is None
    assert panel._history_request_period is None
    assert panel._history_exhausted_periods == set()
    assert not panel._is_panning


@pytest.mark.parametrize("period,visible", (
    ("intraday", False), ("five_day", False), ("5min", False),
    ("day", True), ("week", True), ("month", True), ("year", True),
))
def test_adjustment_control_only_shown_for_long_kline(panel, period, visible):
    panel.set_data(chart_data(period))
    assert panel._adjustment_selector.isVisible() is visible


def test_adjustment_control_fits_toolbar_and_does_not_count_as_outside_click(panel):
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    panel.render(image)
    selector = panel._adjustment_selector.geometry()

    assert all(selector.left() > rect.right() for rect in panel._period_tab_rects.values())
    assert all(selector.left() > rect.right() for rect in panel._indicator_button_rects.values())
    assert selector.right() < panel._quote_panel_toggle.geometry().left()
    assert panel._is_chart_plot_position(QPointF(selector.center()))
    panel.set_quote_panel_collapsed(True)
    assert panel.rect().contains(panel._adjustment_selector.geometry())


def test_loaded_series_synchronizes_adjustment_control(panel):
    panel.set_data(chart_data(adjustment="hfq"))
    assert panel.adjustment == "hfq"
    assert panel._adjustment_selector.currentText() == "后复权"


class TextPainter(QPainter):
    def __init__(self, device):
        super().__init__(device)
        self.texts = []

    def drawText(self, *args):
        self.texts.append(str(args[-1]))
        return super().drawText(*args)


@pytest.mark.parametrize("adjusted_latest,expected", (
    (480, "至今：+380.00%"), (None, "至今：--"),
))
def test_hfq_comparison_uses_independent_hfq_snapshot_instead_of_raw_quote(
    panel, adjusted_latest, expected
):
    panel.set_data(chart_data(adjustment="hfq", latest=240, adjusted_latest=adjusted_latest))
    panel._zoom_ranges["day"] = (0, 20, 30)
    main, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(main, panel._data.series.bars[:20], "day")
    panel._mouse_position = QPointF(positions[0], main.center().y())
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    painter = TextPainter(image)

    panel._draw_latest_comparison(painter, panel._data, main)
    painter.end()

    assert painter.texts == [expected]


def test_negative_qfq_base_keeps_invalid_percentage_and_explains_hfq_solution(panel):
    negative = MarketBar(datetime(2018, 6, 29), -5.42, 19.79, -5.42, 17.79, 1000)
    high = MarketBar(datetime(2026, 5, 29), 456.1, 467.35, 398.6, 422.6, 1000)
    data = chart_data("month")
    panel.set_data(replace(data, series=replace(data.series, bars=(negative, high))))
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    panel.render(image)

    assert "前复权最低价≤0，无法计算有效涨跌幅" in panel._price_spread_lines
    assert "切换后复权可查看长期涨跌幅" in panel._price_spread_lines
    assert panel._price_spread_lines[-1] == "区间涨跌：--"


@pytest.mark.parametrize("known_amount", (None, 1_000_000))
def test_hfq_transaction_amount_uses_source_amount_without_adjusted_price_estimate(
    panel, known_amount
):
    data = chart_data(adjustment="hfq")
    bar = replace(data.series.bars[0], amount=known_amount)
    series = replace(data.series, bars=(bar,))
    expected = "--" if known_amount is None else "100.00万"

    assert panel._historical_overview_rows("day", bar, None, adjustment="hfq")[3][-1] == expected
    assert panel._volume_panel_text(bar, adjustment="hfq").endswith(f"成交额：{expected}")
    assert panel._hover_text_lines(series, (bar,), 0)[-1] == f"成交额：{expected}"

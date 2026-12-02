from dataclasses import replace
from datetime import datetime, timedelta
import math

import pytest
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontDatabase, QImage, QMouseEvent, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui import intraday_chart
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def make_bar(index, close):
    stamp = datetime(2026, 1, 1) + timedelta(days=index)
    return MarketBar(stamp, close, close + 1, max(close - 1, 0), close, 1000)


def make_data(bars=None, latest=60, period="day", symbol="603489"):
    if bars is None:
        bars = tuple(make_bar(index, 20 + index) for index in range(80))
    return MarketChartData(
        symbol, "八方股份", latest, 50, 0, datetime(2026, 11, 2, 13, 45), period,
        ChartSeries(symbol, "八方股份", period, bars),
    )


@pytest.fixture
def panel(qtbot):
    widget = IntradayChartPanel()
    qtbot.addWidget(widget)
    widget.set_data(make_data())
    widget._zoom_ranges["day"] = (0, 30, 80)
    return widget


def bar_position(panel, full_index):
    chart, _, _ = panel._chart_rectangles()
    series = panel._data.series
    start, end = panel._visible_range(series.period, len(series.bars))
    positions = panel._bar_x_positions(chart, series.bars[start:end], series.period)
    return QPointF(positions[full_index - start], chart.center().y())


def hover(panel, full_index):
    position = bar_position(panel, full_index)
    panel.mouseMoveEvent(QMouseEvent(
        QEvent.Type.MouseMove, position, position, position,
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    ))
    return position


class TextPainter(QPainter):
    records = []

    def __init__(self, device):
        super().__init__(device)
        self.texts = []
        self.records.append(self.texts)

    def drawText(self, *args):
        if isinstance(args[0], QRectF):
            rect = QRectF(args[0])
        else:
            metrics = self.fontMetrics()
            rect = QRectF(args[0], args[1] - metrics.ascent(),
                          metrics.horizontalAdvance(str(args[-1])), metrics.height())
        self.texts.append((str(args[-1]), self.pen().color().name(), rect))
        super().drawText(*args)


def draw_comparison(panel):
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    chart, _, _ = panel._chart_rectangles()
    series = panel._data.series
    if series is not None and series.bars:
        start, end = panel._visible_range(series.period, len(series.bars))
        painter = QPainter(image)
        painter.setFont(panel.font())
        panel._draw_price_spread(painter, chart, series.bars[start:end])
        painter.end()
        image.fill(0)
    painter = TextPainter(image)
    painter.setFont(panel.font())
    panel._draw_latest_comparison(painter, panel._data, chart)
    painter.end()
    return painter.texts, image


def test_hovered_historical_day_compares_with_live_price_outside_visible_window(panel):
    hover(panel, 10)
    chart, _, _ = panel._chart_rectangles()

    assert panel._comparison_bar_selection(panel._data, chart) == panel._data.series.bars[10]
    text, _ = draw_comparison(panel)
    assert [value for value, _, _ in text] == ["至今：+100.00%"]


@pytest.mark.parametrize("latest, expected, color", (
    (50, "至今：+25.00%", "#d6575f"),
    (30, "至今：-25.00%", "#2f956d"),
    (40, "至今：0.00%", "#4c6275"),
))
def test_compact_field_shows_signed_rise_fall_or_flat(panel, latest, expected, color):
    panel.set_data(make_data((make_bar(0, 40),), latest=latest))
    hover(panel, 0)

    text, _ = draw_comparison(panel)

    assert len(text) == 1
    assert text[0][:2] == (expected, color)


@pytest.mark.parametrize("latest", (None, 0, -1, math.nan, math.inf))
def test_invalid_latest_price_has_no_invented_return(panel, latest):
    panel.set_data(make_data((make_bar(0, 40),), latest=latest))
    hover(panel, 0)

    text, _ = draw_comparison(panel)

    assert [value for value, _, _ in text] == ["至今：--"]
    assert panel._comparison_percent(panel._data.series.bars[0], latest) is None


@pytest.mark.parametrize("close", (0, -1, math.nan, math.inf))
def test_invalid_historical_close_cannot_be_a_comparison_base(panel, close):
    invalid_bar = make_bar(0, close)
    panel.set_data(make_data((invalid_bar,), latest=40))
    hover(panel, 0)

    text, _ = draw_comparison(panel)

    assert [value for value, _, _ in text] == ["至今：--"]
    assert panel._comparison_percent(invalid_bar, 40) is None


def test_moving_to_another_day_immediately_changes_the_comparison(panel):
    hover(panel, 10)
    assert draw_comparison(panel)[0][0][0] == "至今：+100.00%"

    hover(panel, 20)

    assert draw_comparison(panel)[0][0][0] == "至今：+50.00%"


def test_live_refresh_uses_the_updated_close_and_latest_price(panel):
    hover(panel, 10)
    updated_bars = list(panel._data.series.bars)
    updated_bars[10] = replace(updated_bars[10], close=25)

    panel.set_data(make_data(tuple(updated_bars), latest=75))

    assert draw_comparison(panel)[0][0][0] == "至今：+200.00%"


def test_panning_changes_the_day_under_the_same_mouse_position(panel):
    position = hover(panel, 10)
    chart, _, _ = panel._chart_rectangles()
    assert draw_comparison(panel)[0][0][0] == "至今：+100.00%"

    panel._apply_pan_delta("day", 80, 0, 30, -chart.width() / 3, chart.width())
    panel._mouse_position = position

    assert draw_comparison(panel)[0][0][0] == "至今：+50.00%"


def test_zooming_keeps_the_comparison_on_the_displayed_bar(panel):
    panel._zoom_ranges["day"] = (0, 60, 80)
    hover(panel, 20)
    assert draw_comparison(panel)[0][0][0] == "至今：+50.00%"

    panel._apply_zoom_step("day", 80, True, anchor_ratio=1)
    hover(panel, 30)

    assert draw_comparison(panel)[0][0][0] == "至今：+20.00%"


@pytest.mark.parametrize("period", ("intraday", "five_day", "week", "month", "5min"))
def test_other_periods_do_not_draw_the_day_comparison(panel, period):
    panel.set_data(make_data(period=period))
    panel._mouse_position = panel._chart_rectangles()[0].center()

    assert draw_comparison(panel)[0] == []


def test_no_hover_or_leaving_the_plot_shows_placeholder(panel):
    assert draw_comparison(panel)[0][0][0] == "至今：--"
    hover(panel, 10)
    panel.leaveEvent(QEvent(QEvent.Type.Leave))

    assert draw_comparison(panel)[0][0][0] == "至今：--"


def test_mouse_outside_price_plot_does_not_use_a_historical_day(panel):
    chart, _, _ = panel._chart_rectangles()
    panel._mouse_position = QPointF(chart.left() - 1, chart.center().y())

    assert draw_comparison(panel)[0][0][0] == "至今：--"


@pytest.mark.parametrize("replacement", ("empty", "no_series"))
def test_missing_day_data_shows_placeholder(panel, replacement):
    panel.set_data(make_data(()) if replacement == "empty" else replace(make_data(), series=None))
    panel._mouse_position = panel._chart_rectangles()[0].center()

    assert draw_comparison(panel)[0][0][0] == "至今：--"


def test_comparison_is_below_spread_right_aligned_and_transparent(panel):
    font_id = QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
    families = QFontDatabase.applicationFontFamilies(font_id)
    assert families
    panel.setFont(QFont(families[0], 9))
    hover(panel, 10)

    text, image = draw_comparison(panel)

    assert len(text) == 1
    value, _, rect = text[0]
    chart, _, _ = panel._chart_rectangles()
    assert value == "至今：+100.00%"
    assert rect.right() == pytest.approx(chart.right() - 8)
    assert rect.top() >= panel._price_spread_rect.bottom() + 2
    assert chart.contains(rect)
    assert not rect.intersects(panel._price_spread_rect)
    assert image.pixelColor(rect.left(), rect.top()).alpha() == 0
    assert image.pixelColor(chart.left() + 10, rect.center().y()).alpha() == 0
    pixels_with_ink = sum(image.pixelColor(x, y).alpha() > 0
                          for x in range(int(rect.left()), int(rect.right()))
                          for y in range(int(rect.top()), int(rect.bottom())))
    assert 0 < pixels_with_ink < rect.width() * rect.height() / 2


def test_comparison_is_drawn_in_the_actual_chart_without_footer_details(panel, monkeypatch):
    TextPainter.records.clear()
    monkeypatch.setattr(intraday_chart, "QPainter", TextPainter)
    hover(panel, 10)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)

    panel.render(image)

    text = TextPainter.records[-1]
    comparisons = [(value, rect) for value, _, rect in text if value.startswith("至今")]
    assert len(comparisons) == 1
    assert comparisons[0][0] == "至今：+100.00%"
    assert comparisons[0][1].top() >= panel._price_spread_rect.bottom() + 2
    footer_texts = [value for value, _, rect in text if rect.top() >= panel.height() - 32]
    assert not any("至今" in value or "固定" in value or "收盘" in value or "最新" in value
                   for value in footer_texts)

from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFont, QImage

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


class PriceLabelRecorder:
    """Observe real text layout while the panel paints its price axis."""

    def __init__(self, painter, labels):
        self.painter = painter
        self.labels = labels

    def __getattr__(self, name):
        return getattr(self.painter, name)

    def drawText(self, rectangle, flags, text):
        metrics = self.painter.fontMetrics()
        self.labels.append((
            text, QRectF(rectangle),
            self.painter.boundingRect(rectangle, flags, text),
            metrics.horizontalAdvance(text),
        ))
        self.painter.drawText(rectangle, flags, text)


def market_data(period, price, *, index=False):
    start = datetime(2026, 11, 17, 9, 30)
    prices = (
        (3566.130, 3584.580, 3603.820) * 4
        if index else tuple(price * (1 + (i - 6) / 100) for i in range(12))
    )
    bars = tuple(
        MarketBar(
            start + (timedelta(minutes=i) if period == "intraday" else timedelta(days=i)),
            value, value, value, value, 100 + i,
        )
        for i, value in enumerate(prices)
    )
    previous_close = 3602.570 if index else price if price > 0 else None
    symbol = "000001" if index else "TEST"
    series = ChartSeries(symbol, "上证指数" if index else "测试", period, bars, previous_close)
    return MarketChartData(symbol, series.name, price, 50, 0, start, period, series=series)


def render_axis(panel):
    labels = []
    draw_labels = panel._draw_price_labels

    def capture(painter, chart, minimum, maximum, series):
        draw_labels(PriceLabelRecorder(painter, labels), chart, minimum, maximum, series)

    panel._draw_price_labels = capture
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    panel.render(image)
    return labels


@pytest.mark.parametrize("period", ("intraday", "five_day", "day", "week", "month"))
@pytest.mark.parametrize("price,index", ((2.204, False), (3584.580, True), (12345.678, False), (123456.789, False)))
@pytest.mark.parametrize("point_size", (9, 14))
@pytest.mark.parametrize("collapsed", (False, True))
def test_prices_fit_their_real_painted_bounds(qtbot, period, price, index, point_size, collapsed):
    panel = IntradayChartPanel(quote_panel_collapsed=collapsed)
    qtbot.addWidget(panel)
    font = QFont(panel.font())
    font.setPointSizeF(point_size)
    panel.setFont(font)
    panel.set_data(market_data(period, price, index=index))
    labels = render_axis(panel)

    assert labels
    for text, rectangle, painted, advance in labels:
        assert advance <= rectangle.width() + 1, text
        assert rectangle.adjusted(-1, -1, 1, 1).contains(painted), text
        assert 0 <= painted.left() < painted.right() <= panel._MAIN_CARD_WIDTH, text
        assert 0 <= painted.top() < painted.bottom() <= panel.height(), text
    main, volume, indicator = panel._chart_rectangles()
    assert main.left() == volume.left() == indicator.left()
    assert main.right() == volume.right() == indicator.right()
    assert main.width() > 0
    if index and period == "intraday":
        assert labels[0][0] == "3639.010"


@pytest.mark.parametrize("period", ("day", "week", "month"))
@pytest.mark.parametrize("point_size", (9, 14))
@pytest.mark.parametrize("collapsed", (False, True))
def test_negative_adjusted_prices_keep_the_minus_and_all_digits(qtbot, period, point_size, collapsed):
    panel = IntradayChartPanel(quote_panel_collapsed=collapsed)
    qtbot.addWidget(panel)
    font = QFont(panel.font())
    font.setPointSizeF(point_size)
    panel.setFont(font)
    panel.set_data(market_data(period, -12345.678))
    labels = render_axis(panel)

    assert all(text.startswith("-") for text, *_ in labels)
    for text, rectangle, painted, advance in labels:
        assert advance <= rectangle.width() + 1, text
        assert rectangle.adjusted(-1, -1, 1, 1).contains(painted), text
        assert 0 <= painted.left() < painted.right() <= panel._MAIN_CARD_WIDTH, text


@pytest.mark.parametrize("period", ("day", "week", "month"))
def test_dragging_the_same_history_keeps_all_three_plots_aligned(qtbot, period):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = market_data(period, 123456.789)
    panel.set_data(data)
    panel._zoom_ranges[period] = (0, 5, len(data.series.bars))
    before = panel._chart_rectangles()
    panel._zoom_ranges[period] = (7, 12, len(data.series.bars))
    after = panel._chart_rectangles()

    assert tuple((rect.left(), rect.width()) for rect in before) == tuple(
        (rect.left(), rect.width()) for rect in after
    )

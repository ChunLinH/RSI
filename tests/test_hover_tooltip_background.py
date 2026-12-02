from datetime import datetime

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel


class TooltipPainter(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.backgrounds = []
        self.text_bounds = []

    def drawRoundedRect(self, rect, x_radius, y_radius):
        self.backgrounds.append(QRectF(rect))
        super().drawRoundedRect(rect, x_radius, y_radius)

    def drawText(self, x, y, text):
        metrics = self.fontMetrics()
        bounds = QRectF(
            x,
            y - metrics.ascent(),
            metrics.horizontalAdvance(text),
            metrics.ascent() + metrics.descent(),
        )
        self.text_bounds.append(bounds)
        super().drawText(x, y, text)


@pytest.mark.parametrize("period", ("day", "intraday"))
@pytest.mark.parametrize("index", (0, 2))
def test_compact_hover_tooltip_blends_with_chart_and_fits_text_at_edges(
    qtbot, period, index
):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = tuple(
        MarketBar(datetime(2026, 10, 30, 9, 30 + minute), 10, 11, 9, 10, 100)
        for minute in range(3)
    )
    series = ChartSeries("300124", "汇川技术", period, bars, 9.8)
    main_chart = QRectF(48, 90, 656, 240)
    indicator_chart = QRectF(48, 430, 656, 100)
    positions = panel._bar_x_positions(main_chart, bars, period)
    panel._mouse_position = QPointF(positions[index], main_chart.center().y())
    image = QImage(800, 560, QImage.Format.Format_ARGB32)
    image.fill(QColor("#e53935"))
    painter = TooltipPainter(image)
    lines = panel._hover_text_lines(series, bars, index)
    text_width = max(painter.fontMetrics().horizontalAdvance(line) for line in lines)
    font_height = painter.fontMetrics().height()

    panel._draw_hover(
        painter, main_chart, indicator_chart, bars, bars, 0, series, positions, 9, 11
    )
    painter.end()

    assert len(painter.backgrounds) == 1
    background = painter.backgrounds[0]
    assert main_chart.contains(background)
    assert background.width() == text_width + 12
    assert background.height() == font_height * len(lines) + len(lines) - 1 + 8
    assert len(painter.text_bounds) == len(lines)
    assert all(background.contains(bounds) for bounds in painter.text_bounds)
    # The pale fill softens chart content while preserving a visible contribution
    # from the underlying red candle instead of completely hiding it.
    # Sample the clear top padding, away from text, crosshair and border.
    fill = image.pixelColor(
        int(background.right() - 20), int(background.top() + 2)
    )
    assert fill.alpha() == 255
    expected = tuple(
        round(foreground * 195 / 255 + underneath * 60 / 255)
        for foreground, underneath in zip((255, 253, 245), (229, 57, 53))
    )
    assert all(
        abs(actual - target) <= 1
        for actual, target in zip((fill.red(), fill.green(), fill.blue()), expected)
    )
    assert fill.green() < 240


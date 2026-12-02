from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


class RecordingPainter(QPainter):
    def __init__(self, device):
        super().__init__(device)
        self.extreme_texts = []
        self.extreme_lines = []

    def drawText(self, *args):
        if str(args[-1]).startswith(("高 ", "低 ")):
            self.extreme_texts.append((QRectF(args[0]), str(args[-1])))
        super().drawText(*args)

    def drawLine(self, *args):
        if self.pen().color().name() == "#59636e":
            self.extreme_lines.append((QPointF(args[0]), QPointF(args[1])))
        super().drawLine(*args)


def candle(index, high, low, close=10):
    return MarketBar(datetime(2026, 1, 1) + timedelta(days=index),
                     close, high, low, close, 1000 + index)


def draw_price_chart(panel, period, all_bars, start=0, end=None, previous_close=None):
    end = len(all_bars) if end is None else end
    bars = all_bars[start:end]
    data = MarketChartData(
        "300124", "汇川技术", all_bars[-1].close, 50, 0,
        all_bars[-1].timestamp, period,
        ChartSeries("300124", "汇川技术", period, all_bars, previous_close),
    )
    panel.set_data(data)
    chart, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(chart, bars, period)
    minimum, maximum = panel._price_range(bars, data.series, all_bars, start)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor("#f1f3f6"))
    painter = RecordingPainter(image)
    panel._draw_price_chart(painter, chart, bars, all_bars, start,
                            data.series, positions, minimum, maximum)
    painter.end()
    return painter, chart, positions, minimum, maximum


@pytest.mark.parametrize("period", ("day", "week", "month", "5min"))
def test_kline_extremes_are_visible_wick_values_and_point_to_their_candles(qtbot, period):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    all_bars = (candle(0, 999, 1), candle(1, 11, 9),
                candle(2, 16, 8), candle(3, 13, 6), candle(4, 800, 2))

    painter, chart, positions, minimum, maximum = draw_price_chart(
        panel, period, all_bars, 1, 4
    )

    assert [text for _, text in painter.extreme_texts] == ["高 16.000", "低 6.000"]
    assert len(painter.extreme_lines) == 4
    for label_index, (bar_index, value) in enumerate(((1, 16), (2, 6))):
        wick_tip, elbow = painter.extreme_lines[label_index * 2]
        expected_y = chart.bottom() - (value - minimum) / (maximum - minimum) * chart.height()
        assert wick_tip.x() == pytest.approx(positions[bar_index])
        assert wick_tip.y() == pytest.approx(expected_y)
        assert elbow.y() == wick_tip.y()


@pytest.mark.parametrize("period", ("intraday", "five_day"))
def test_trend_charts_do_not_draw_kline_extreme_labels(qtbot, period):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = tuple(
        MarketBar(datetime(2026, 11, 2, 9, 30 + index), 10, 11, 9, 10, 1000)
        for index in range(3)
    )

    painter, *_ = draw_price_chart(panel, period, bars)

    assert painter.extreme_texts == []
    assert painter.extreme_lines == []


@pytest.mark.parametrize("scenario", ("left_high_right_low", "right_high_left_low", "single", "flat"))
def test_extreme_labels_stay_inside_chart_away_from_legend_and_dates(qtbot, scenario):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    if scenario == "left_high_right_low":
        bars = (candle(0, 20, 9), candle(1, 12, 3))
    elif scenario == "right_high_left_low":
        bars = (candle(0, 12, 3), candle(1, 20, 9))
    elif scenario == "single":
        bars = (candle(0, 20, 3),)
    else:
        bars = (candle(0, 10, 10),)

    painter, chart, *_ = draw_price_chart(panel, "day", bars)

    assert len(painter.extreme_texts) == 2
    for rect, _ in painter.extreme_texts:
        assert chart.contains(rect)
        assert rect.top() >= chart.top() + 25
        assert rect.bottom() <= chart.bottom() - 21
    assert not painter.extreme_texts[0][0].intersects(painter.extreme_texts[1][0])


@pytest.mark.parametrize("price", (9, 11))
@pytest.mark.parametrize("count", (1, 3))
def test_gap_from_previous_close_keeps_flat_candle_labels_separate(qtbot, price, count):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = tuple(candle(index, price, price, price) for index in range(count))

    painter, chart, *_ = draw_price_chart(
        panel, "day", bars, previous_close=10
    )

    assert [text for _, text in painter.extreme_texts] == [
        f"高 {price:.3f}", f"低 {price:.3f}"
    ]
    high_rect, low_rect = (rect for rect, _ in painter.extreme_texts)
    assert not high_rect.intersects(low_rect)
    assert high_rect.bottom() < low_rect.top()
    for rect in (high_rect, low_rect):
        assert chart.contains(rect)
        assert rect.top() >= chart.top() + 25
        assert rect.bottom() <= chart.bottom() - 21


def test_full_panel_pan_and_zoom_update_labels_to_the_visible_window(qtbot, monkeypatch):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = tuple(candle(i, 20 + i, 5 + i, 10 + i) for i in range(60))
    data = MarketChartData("300124", "汇川技术", bars[-1].close, 50, 0,
                           bars[-1].timestamp, "day",
                           ChartSeries("300124", "汇川技术", "day", bars))
    panel.set_data(data)
    panel._zoom_ranges["day"] = (0, 30, len(bars))
    records = []
    original = panel._draw_price_extremes

    def capture(painter, chart, visible, positions, minimum, maximum):
        # Record actual label drawing from the full QWidget paint path.
        image = QImage(panel.size(), QImage.Format.Format_ARGB32)
        image.fill(0)
        recorder = RecordingPainter(image)
        original(recorder, chart, visible, positions, minimum, maximum)
        recorder.end()
        records.append([text for _, text in recorder.extreme_texts])
        original(painter, chart, visible, positions, minimum, maximum)

    monkeypatch.setattr(panel, "_draw_price_extremes", capture)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    panel.render(image)
    assert records[-1] == ["高 49.000", "低 5.000"]

    chart, _, _ = panel._chart_rectangles()
    # Drag one third of the visible width left: the visible window advances 10 bars.
    panel._apply_pan_delta("day", len(bars), 0, 30, -chart.width() / 3, chart.width())
    panel.render(image)
    assert records[-1] == ["高 59.000", "低 15.000"]

    panel._apply_zoom_step("day", len(bars), True, anchor_ratio=1)
    panel.render(image)
    assert records[-1] == ["高 59.000", "低 21.000"]


def test_render_extreme_label_review_image(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = tuple(
        candle(i, 58 + (i % 9) * .3, 54 + (i % 7) * .2, 56 + (i % 5) * .15)
        for i in range(65)
    )
    panel.set_data(MarketChartData(
        "300124", "汇川技术", bars[-1].close, 50, 0, bars[-1].timestamp, "day",
        ChartSeries("300124", "汇川技术", "day", bars),
    ))
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    panel.render(image)
    target = Path("D:/RSI/build-review/chart-extremes.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(target))


def test_rightmost_high_label_does_not_overlap_latest_comparison_or_ma(qtbot, monkeypatch):
    from rsi_monitor.ui import intraday_chart

    texts = []

    class LayoutPainter(QPainter):
        def drawText(self, *args):
            if isinstance(args[0], QRectF):
                rect = QRectF(args[0])
            else:
                metrics = self.fontMetrics()
                rect = QRectF(args[0], args[1] - metrics.ascent(),
                              metrics.horizontalAdvance(str(args[-1])), metrics.height())
            texts.append((str(args[-1]), rect))
            super().drawText(*args)

    monkeypatch.setattr(intraday_chart, "QPainter", LayoutPainter)
    panel = IntradayChartPanel(quote_panel_collapsed=True)
    qtbot.addWidget(panel)
    font_id = QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
    families = QFontDatabase.applicationFontFamilies(font_id)
    assert families
    panel.setFont(QFont(families[0], 9))
    bars = tuple(
        candle(index, 40.41 if index == 89 else 31,
               22.91 if index == 64 else 29,
               22.91 if index == 64 else 30)
        for index in range(90)
    )
    panel.set_data(MarketChartData(
        "603489", "八方股份", 25.52, 50, 0, datetime(2026, 11, 2), "day",
        ChartSeries("603489", "八方股份", "day", bars),
    ))
    panel._zoom_ranges["day"] = (0, len(bars), len(bars))
    chart, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(chart, bars, "day")
    panel._mouse_position = QPointF(positions[64], chart.center().y())
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)

    panel.render(image)

    latest = [rect for text, rect in texts if text == "至今：+11.39%"]
    assert len(latest) == 1
    assert latest[0] == panel._latest_comparison_rect
    extremes = [(text, rect) for text, rect in texts if text.startswith(("高 ", "低 "))]
    assert [text for text, _ in extremes] == ["高 40.410", "低 22.910"]
    high_rect = extremes[0][1]
    assert high_rect.right() > 600
    assert high_rect.top() > latest[0].bottom()
    ma_rects = [rect for text, rect in texts if text.startswith(("MA5 ", "MA10 ", "MA20 ", "MA60 "))]
    assert len(ma_rects) == 4
    for _, rect in extremes:
        assert chart.contains(rect)
        assert not rect.intersects(latest[0].adjusted(-3, -3, 3, 3))
        assert not rect.intersects(panel._price_spread_rect.adjusted(-3, -3, 3, 3))
        assert all(not rect.intersects(ma) for ma in ma_rects)
    assert not extremes[0][1].intersects(extremes[1][1])

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


class SignalPainter(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.count_texts = []
        self.signal_boxes = []
        self.count_boxes = []

    def drawText(self, *args):
        if isinstance(args[0], QRectF) and str(args[-1]) in tuple("123456789"):
            self.count_texts.append((str(args[-1]), QRectF(args[0]), self.pen().color().name()))
        super().drawText(*args)

    def drawRoundedRect(self, *args):
        background = self.brush().color()
        if background.getRgb() in {(249, 169, 176, 120), (255, 217, 133, 115)}:
            record = (QRectF(args[0]), background.getRgb(), self.pen().style())
            self.count_boxes.append(record)
            if background.red() == 249:
                self.signal_boxes.append(record)
        super().drawRoundedRect(*args)


def candles(closes):
    return tuple(
        MarketBar(datetime(2026, 1, 1, 9, 30) + timedelta(days=index),
                  close, close + .4, close - .4, close, 100, 100_000)
        for index, close in enumerate(closes)
    )


def anchored_closes(direction=1, run_length=10):
    return [50] * 5 + [50 + direction * index for index in range(1, run_length + 1)]


def minute_bars(closes, day=datetime(2026, 11, 9), interval=1):
    bars = []
    for index, close in enumerate(closes):
        minute = index * interval
        start = day.replace(hour=9, minute=30) if minute <= 120 else day.replace(hour=13, minute=0)
        timestamp = start + timedelta(minutes=minute if minute <= 120 else minute - 121)
        bars.append(MarketBar(timestamp, close, close + .4, close - .4, close, 100, 100_000))
    return tuple(bars)


def chart_data(bars, period="day", adjustment="qfq", quote_price=None):
    return MarketChartData(
        "300124", "汇川技术", bars[-1].close if quote_price is None else quote_price,
        50, 0, bars[-1].timestamp, period,
        ChartSeries("300124", "汇川技术", period, bars, adjustment=adjustment),
    )


def render_chart(panel, data, start=0, end=None):
    panel.set_data(data)
    all_bars = data.series.bars
    bars = all_bars[start:end]
    chart, _, _ = panel._chart_rectangles()
    positions = panel._bar_x_positions(chart, bars, data.period)
    minimum, maximum = panel._price_range(bars, data.series, all_bars, start)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor("#f1f3f6"))
    painter = SignalPainter(image)
    panel._draw_price_chart(
        painter, chart, bars, all_bars, start, data.series,
        positions, minimum, maximum,
    )
    painter.end()
    return painter, chart


@pytest.mark.parametrize("period", ("day", "week", "month"))
@pytest.mark.parametrize("direction", (1, -1))
def test_nine_uses_reference_style_on_daily_weekly_monthly_charts(qtbot, period, direction):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes(direction))

    painter, chart = render_chart(panel, chart_data(bars, period))

    assert [text for text, _, _ in painter.count_texts] == ["9"]
    assert len(painter.signal_boxes) == 1
    rect, background, border = painter.signal_boxes[0]
    assert background == (249, 169, 176, 120)
    assert border == Qt.PenStyle.NoPen
    assert next(color for text, _, color in painter.count_texts if text == "9") == "#d84a5b"
    assert painter.count_boxes == painter.signal_boxes
    assert chart.contains(rect)


@pytest.mark.parametrize("period", ("intraday", "1min", "5min", "15min"))
def test_nine_is_available_on_intraday_and_minute_charts(qtbot, period):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    interval = 1 if period == "intraday" else int(period.removesuffix("min"))
    bars = minute_bars(anchored_closes(), interval=interval)

    painter, _ = render_chart(panel, chart_data(bars, period))

    assert [text for text, _, _ in painter.count_texts] == ["9"]
    assert len(painter.signal_boxes) == 1
    assert painter.count_boxes == painter.signal_boxes
    lines = panel._hover_text_lines(ChartSeries("300124", "汇川技术", period, bars), bars, 13)
    assert lines[-1] == "九转：上涨 9/9"


def test_five_day_chart_draws_independent_signals_for_each_trading_day(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    first = minute_bars(anchored_closes(), datetime(2026, 11, 6))
    second = minute_bars(anchored_closes(-1), datetime(2026, 11, 9))
    bars = first + second

    painter, _ = render_chart(panel, chart_data(bars, "five_day"))

    assert [text for text, _, _ in painter.count_texts] == ["9", "9"]
    assert painter.count_boxes == painter.signal_boxes
    assert panel._hover_text_lines(
        ChartSeries("300124", "汇川技术", "five_day", bars), bars, len(first) + 13,
    )[-1] == "九转：下跌 9/9"


def test_year_chart_does_not_add_nine_turn(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes())

    painter, _ = render_chart(panel, chart_data(bars, "year"))

    assert painter.count_texts == []
    assert painter.signal_boxes == []
    assert all(not text.startswith("九转：") for text in panel._hover_text_lines(
        ChartSeries("300124", "汇川技术", "year", bars), bars, 13,
    ))


def test_visible_history_keeps_the_setup_count_from_before_the_view(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes())

    painter, _ = render_chart(panel, chart_data(bars), start=11, end=15)

    assert [text for text, _, _ in painter.count_texts] == ["9"]
    historical_lines = panel._hover_text_lines(
        ChartSeries("300124", "汇川技术", "day", bars), bars[11:15], 2,
        all_bars=bars, full_index=13,
    )
    assert historical_lines[-1] == "九转：上涨 9/9"


def test_zoomed_out_chart_keeps_completed_nine_without_small_counts(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes(run_length=195))

    painter, _ = render_chart(panel, chart_data(bars))

    assert [text for text, _, _ in painter.count_texts] == ["9"]


def test_dense_chart_hides_the_latest_incomplete_countdown(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles([50] * 195 + [51, 52, 53])

    painter, _ = render_chart(panel, chart_data(bars))

    assert painter.count_texts == []
    assert painter.count_boxes == []
    assert painter.signal_boxes == []


def test_intraday_signal_is_anchored_to_close_instead_of_the_candle_wick(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = minute_bars(anchored_closes(run_length=9))
    exaggerated_wicks = tuple(replace(bar, high=999, low=1) for bar in bars)
    chart = QRectF(0, 0, 650, 240)
    positions = tuple(20.0 + index * 40 for index in range(len(bars)))
    image = QImage(700, 280, QImage.Format.Format_ARGB32)
    painter = SignalPainter(image)

    ordinary = panel._draw_nine_turn(
        painter, chart, bars, bars, 0, positions, 30, 90, period="intraday",
    )
    exaggerated = panel._draw_nine_turn(
        painter, chart, exaggerated_wicks, exaggerated_wicks, 0, positions, 30, 90,
        period="intraday",
    )
    painter.end()

    assert ordinary == exaggerated
    assert any(count == 9 for _, count, _ in ordinary)


def test_opening_auction_does_not_change_intraday_signal_counts(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    regular = minute_bars(anchored_closes())
    auction = tuple(replace(
        regular[0], timestamp=regular[0].timestamp.replace(minute=minute), close=price,
    ) for minute, price in ((15, 150), (20, 100), (25, 20)))

    ordinary, _ = render_chart(panel, chart_data(regular, "intraday"))
    combined, _ = render_chart(panel, chart_data(auction + regular, "intraday"))

    assert [text for text, _, _ in ordinary.count_texts] == [
        text for text, _, _ in combined.count_texts
    ]
    assert len(combined.signal_boxes) == 1
    combined_series = ChartSeries("300124", "汇川技术", "intraday", auction + regular)
    assert panel._hover_text_lines(combined_series, combined_series.bars, len(auction) + 13)[-1] == "九转：上涨 9/9"
    assert all(not line.startswith("九转：")
               for line in panel._hover_text_lines(combined_series, combined_series.bars, 2))


def test_intraday_latest_nine_hover_is_marked_as_forming(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = minute_bars(anchored_closes(run_length=9))

    painter, _ = render_chart(panel, chart_data(bars, "intraday"))

    assert len(painter.signal_boxes) == 1
    assert painter.signal_boxes[0][2] == Qt.PenStyle.SolidLine
    series = ChartSeries("300124", "汇川技术", "intraday", bars)
    assert panel._hover_text_lines(series, bars, len(bars) - 1)[-1] == "九转：上涨 9/9（形成中）"


def test_a_page_start_in_an_existing_trend_does_not_draw_a_false_nine(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    full_bars = candles(range(40))
    tail = full_bars[20:]

    painter, _ = render_chart(panel, chart_data(tail))

    assert painter.count_texts == []
    assert painter.signal_boxes == []
    lines = panel._hover_text_lines(
        ChartSeries("300124", "汇川技术", "day", tail), tail, 12,
    )
    assert all(not line.startswith("九转：") for line in lines)


def test_signal_avoids_existing_labels_and_stays_inside_price_plot(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles([10] * 5 + list(range(11, 20)))
    chart = QRectF(0, 0, 650, 240)
    positions = panel._bar_x_positions(chart, bars, "day")
    image = QImage(700, 280, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = SignalPainter(image)
    original = panel._draw_nine_turn(painter, chart, bars, bars, 0, positions, 8, 26)
    original_nine = next(rect for _, count, rect in original if count == 9)
    panel._price_spread_rect = original_nine.translated(0, original_nine.height() + 2)
    panel._latest_comparison_rect = QRectF(450, 5, 100, 15)

    moved = panel._draw_nine_turn(
        painter, chart, bars, bars, 0, positions, 8, 26, (original_nine,),
    )
    painter.end()

    assert any(count == 9 for _, count, _ in moved)
    for _, _, rect in moved:
        assert chart.contains(rect)
        assert rect.top() >= chart.top() + 26
        assert rect.bottom() <= chart.bottom() - 21
        assert not any(rect.intersects(protected) for protected in (
            original_nine, panel._price_spread_rect, panel._latest_comparison_rect,
        ))
    for index, (_, _, rect) in enumerate(moved):
        assert all(not rect.intersects(other) for _, _, other in moved[index + 1:])


def test_latest_nine_has_a_thin_border_and_keeps_the_translucent_fill(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes(run_length=9))

    forming, _ = render_chart(panel, chart_data(bars))
    assert [border for _, _, border in forming.signal_boxes] == [Qt.PenStyle.SolidLine]
    assert [background for _, background, _ in forming.signal_boxes] == [(249, 169, 176, 120)]
    series = ChartSeries("300124", "汇川技术", "day", bars)
    assert panel._hover_text_lines(series, bars, 13)[-1] == "九转：上涨 9/9（形成中）"

    closed_bars = candles(anchored_closes())
    closed, _ = render_chart(panel, chart_data(closed_bars))
    assert [border for _, _, border in closed.signal_boxes] == [Qt.PenStyle.NoPen]
    closed_series = replace(series, bars=closed_bars)
    assert panel._hover_text_lines(closed_series, closed_bars, 13)[-1] == "九转：上涨 9/9"


def test_adjusted_bar_counts_do_not_use_the_unadjusted_live_quote(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    bars = candles(anchored_closes())
    ordinary, _ = render_chart(panel, chart_data(bars, quote_price=1000))
    adjusted_bars = tuple(replace(
        bar, open=bar.open * 25 + 100, high=bar.high * 25 + 100,
        low=bar.low * 25 + 100, close=bar.close * 25 + 100,
    ) for bar in bars)

    adjusted, _ = render_chart(
        panel, chart_data(adjusted_bars, adjustment="hfq", quote_price=1),
    )

    assert [text for text, _, _ in ordinary.count_texts] == [
        text for text, _, _ in adjusted.count_texts
    ]
    assert len(adjusted.signal_boxes) == 1

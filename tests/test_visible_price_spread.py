from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QEvent, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui import intraday_chart
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


class RecordingPainter(QPainter):
    records = []

    def __init__(self, device):
        super().__init__(device)
        self.record = {"texts": [], "text_colors": [], "lines": [], "tooltips": []}
        self.records.append(self.record)

    def drawText(self, *args):
        text = str(args[-1])
        if isinstance(args[0], QRectF):
            rect = QRectF(args[0])
        else:
            metrics = self.fontMetrics()
            rect = QRectF(args[0], args[1] - metrics.ascent(),
                          metrics.horizontalAdvance(text), metrics.height())
        self.record["texts"].append((text, rect, self.font().bold()))
        self.record["text_colors"].append((text, self.pen().color().name()))
        super().drawText(*args)

    def drawLine(self, *args):
        self.record["lines"].append(self.pen().color().name())
        super().drawLine(*args)

    def drawRoundedRect(self, rect, *args):
        if self.brush().color().alpha() == 195:
            self.record["tooltips"].append(QRectF(rect))
        super().drawRoundedRect(rect, *args)


@pytest.fixture
def recorded_panel(qtbot, monkeypatch):
    RecordingPainter.records.clear()
    monkeypatch.setattr(intraday_chart, "QPainter", RecordingPainter)
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    return panel


def bar(index, high=10, low=8, close=9):
    stamp = datetime(2026, 1, 1, 9, 30) + timedelta(days=index)
    return MarketBar(stamp, close, high, low, close, 1000, close * 100_000)


def data(bars, period="day", symbol="300124"):
    return MarketChartData(
        symbol, "汇川技术", bars[-1].close if bars else 9, 50, 0,
        bars[-1].timestamp if bars else datetime(2026, 1, 1), period,
        ChartSeries(symbol, "汇川技术", period, bars),
    )


def render(panel):
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    panel.render(image)
    return RecordingPainter.records[-1]


def texts(record):
    return [text for text, _, _ in record["texts"]]


@pytest.mark.parametrize("period", ("day", "week", "month", "5min"))
def test_painted_spread_uses_visible_high_low_instead_of_close_or_full_history(
    recorded_panel, period
):
    panel = recorded_panel
    bars = (bar(0, 999, .1), bar(1, 10, 8.5), bar(2, 9.5, 8.4),
            bar(3, 9.7, 8), bar(4, 800, .2))
    panel.set_data(data(bars, period))
    panel._zoom_ranges[period] = (1, 4, len(bars))

    record = render(panel)

    assert "区间跌幅 " in texts(record)
    assert "-20.00%" in texts(record)
    assert panel._price_spread_lines == (
        "区间最高：10.000", "区间最低：8.000", "价格差额：2.000",
        "区间跌幅：-20.00%（按最高价计算）"
    )
    chart, _, _ = panel._chart_rectangles()
    assert chart.contains(panel._price_spread_rect)


def test_pan_and_zoom_repaint_the_current_window_spread(recorded_panel):
    panel = recorded_panel
    bars = tuple(bar(i, 20 + i, 10 + i, 15 + i) for i in range(60))
    panel.set_data(data(bars))
    panel._zoom_ranges["day"] = (0, 30, len(bars))
    assert "+390.00%" in texts(render(panel))

    chart, _, _ = panel._chart_rectangles()
    panel._apply_pan_delta("day", 60, 0, 30, -chart.width() / 3, chart.width())
    assert "+195.00%" in texts(render(panel))

    panel._apply_zoom_step("day", 60, True, anchor_ratio=1)
    assert "+126.92%" in texts(render(panel))


def test_new_live_bar_refreshes_spread_without_reusing_old_value(recorded_panel):
    panel = recorded_panel
    initial = data((bar(0), bar(1)))
    panel.set_data(initial)
    assert "25.00%" in texts(render(panel))

    updated_bars = (*initial.series.bars, bar(2, 16, 9, 12))
    panel.set_data(data(updated_bars))
    assert panel._price_spread_rect.isEmpty()
    assert panel._price_spread_lines == ()
    assert "+100.00%" in texts(render(panel))


@pytest.mark.parametrize("replacement", ("intraday", "five_day", "empty", "no_series", "none"))
def test_leaving_kline_or_losing_data_clears_spread_hit_area(recorded_panel, replacement):
    panel = recorded_panel
    initial = data((bar(0), bar(1)))
    panel.set_data(initial)
    render(panel)
    assert not panel._price_spread_rect.isEmpty()
    if replacement == "none":
        panel._data = None
    elif replacement == "no_series":
        panel.set_data(replace(initial, series=None))
    elif replacement == "empty":
        panel.set_data(data(()))
    else:
        panel.set_data(data(initial.series.bars, replacement))

    record = render(panel)

    assert panel._price_spread_rect.isEmpty()
    assert panel._price_spread_lines == ()
    assert not any(text in texts(record) for text in (
        "区间涨幅 ", "区间跌幅 ", "区间幅度 ", "区间涨跌 "
    ))


def test_switching_symbol_and_period_discards_previous_spread(recorded_panel):
    panel = recorded_panel
    panel.set_data(data((bar(0), bar(1))))
    render(panel)
    panel.set_data(data((bar(0, 20, 10, 15),), "week", "000001"))
    assert panel._price_spread_lines == ()

    assert "100.00%" in texts(render(panel))
    assert panel._price_spread_lines[0] == "区间最高：20.000"


@pytest.mark.parametrize("high, low, label, expected, detail", (
    (10, 10, "区间涨跌 ", "0.00%", "区间涨跌：0.00%"),
    (10, 0, "区间涨跌 ", "--", "区间涨跌：--"),
    (0, -1, "区间涨跌 ", "--", "区间涨跌：--"),
    (20, 10, "区间幅度 ", "100.00%", "区间幅度：100.00%（同根K线，不判断涨跌）"),
))
def test_flat_single_or_zero_low_candle_keeps_percentage_valid(
    recorded_panel, high, low, label, expected, detail
):
    panel = recorded_panel
    panel.set_data(data((bar(0, high, low, high),)))

    record = render(panel)
    assert label in texts(record)
    assert expected in texts(record)
    assert panel._price_spread_lines[-1] == detail


@pytest.mark.parametrize("high, low, expected, rebound", (
    (40.41, 22.91, "-43.31%", "+76.39%"),
    (40, 10, "-75.00%", "+300.00%"),
))
def test_decline_uses_high_as_base_instead_of_required_rebound(
    recorded_panel, high, low, expected, rebound
):
    panel = recorded_panel
    panel.set_data(data((bar(0, high, high - 1, high - .5),
                         bar(1, low + 1, low, low + .5))))

    record = render(panel)

    assert "区间跌幅 " in texts(record)
    assert expected in texts(record)
    assert rebound not in texts(record)
    assert panel._price_spread_lines == (
        f"区间最高：{high:.3f}", f"区间最低：{low:.3f}",
        f"价格差额：{high - low:.3f}",
        f"区间跌幅：{expected}（按最高价计算）",
    )
    assert (expected, "#2f956d") in record["text_colors"]


@pytest.mark.parametrize("high, low, expected, decline", (
    (40.41, 22.91, "+76.39%", "-43.31%"),
    (40, 10, "+300.00%", "-75.00%"),
))
def test_rise_uses_low_as_base_when_low_precedes_high(
    recorded_panel, high, low, expected, decline
):
    panel = recorded_panel
    panel.set_data(data((bar(0, low + 1, low, low + .5),
                         bar(1, high, high - 1, high - .5))))

    record = render(panel)

    assert "区间涨幅 " in texts(record)
    assert expected in texts(record)
    assert decline not in texts(record)
    assert panel._price_spread_lines == (
        f"区间最高：{high:.3f}", f"区间最低：{low:.3f}",
        f"价格差额：{high - low:.3f}",
        f"区间涨幅：{expected}（按最低价计算）",
    )
    assert (expected, "#d6575f") in record["text_colors"]


def test_same_candle_extremes_do_not_guess_direction_from_its_body(recorded_panel):
    panel = recorded_panel
    panel.set_data(data((MarketBar(datetime(2026, 1, 1), 35, 40.41, 22.91, 25, 1000),)))

    record = render(panel)

    assert "区间幅度 " in texts(record)
    assert "76.39%" in texts(record)
    assert "区间涨幅 " not in texts(record)
    assert "区间跌幅 " not in texts(record)
    assert panel._price_spread_lines[-1] == "区间幅度：76.39%（同根K线，不判断涨跌）"
    assert ("76.39%", "#4c6275") in record["text_colors"]


@pytest.mark.parametrize("high, low", ((float("inf"), 8), (10, float("nan")),
                                         (float("nan"), 8), (10, -1)))
def test_invalid_extreme_does_not_display_non_finite_percentage(recorded_panel, high, low):
    panel = recorded_panel
    chart, _, _ = panel._chart_rectangles()
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    painter = RecordingPainter(image)
    panel._draw_price_spread(painter, chart, (bar(0, high, low),))
    painter.end()

    assert "区间涨跌 " in texts(painter.record)
    assert "--" in texts(painter.record)
    assert panel._price_spread_lines[-1] == "区间涨跌：--"


def test_repeated_extremes_follow_first_occurrences(recorded_panel):
    panel = recorded_panel
    panel.set_data(data((bar(0, 40.41, 39.41, 40),
                         bar(1, 23.91, 22.91, 23),
                         bar(2, 40.41, 39.41, 40))))

    record = render(panel)

    assert "区间跌幅 " in texts(record)
    assert "-43.31%" in texts(record)
    assert "+76.39%" not in texts(record)


def test_spread_hover_replaces_bar_tooltip_and_leaving_restores_it(recorded_panel):
    panel = recorded_panel
    panel.set_data(data((bar(0), bar(1), bar(2))))
    render(panel)
    panel._mouse_position = panel._price_spread_rect.center()

    hovered = render(panel)

    assert set(panel._price_spread_lines) <= set(texts(hovered))
    assert not any(text.startswith(("时间：", "点位：")) for text in texts(hovered))
    assert "#70757a" not in hovered["lines"]
    assert len(hovered["tooltips"]) == 1
    chart, _, _ = panel._chart_rectangles()
    assert chart.contains(hovered["tooltips"][0])

    panel._mouse_position = chart.center()
    normal = render(panel)
    assert any(text.startswith("时间：") for text in texts(normal))
    assert not any(text.startswith("区间最高：") for text in texts(normal))
    assert "#70757a" in normal["lines"]
    panel.leaveEvent(QEvent(QEvent.Type.Leave))
    assert render(panel)["tooltips"] == []


@pytest.mark.parametrize("high, low, close", ((10, 8, 9), (12345.678, .001, 5000)))
def test_spread_and_ma_share_one_line_without_overlapping(recorded_panel, high, low, close):
    panel = recorded_panel
    font_id = QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
    families = QFontDatabase.applicationFontFamilies(font_id)
    assert families
    panel.setFont(QFont(families[0], 9))
    panel.set_data(data(tuple(bar(i, high, low, close) for i in range(65))))

    record = render(panel)

    spread_texts = [(text, rect, bold) for text, rect, bold in record["texts"]
                    if text in {"区间涨幅 ", "区间跌幅 ", "区间幅度 ", "区间涨跌 "}
                    or (text.endswith("%") and bold)]
    assert len(spread_texts) == 2
    value = next(item for item in spread_texts if item[2])
    label = next(item for item in spread_texts if not item[2])
    assert label[1].right() <= value[1].left()
    ma_rects = [rect for text, rect, _ in record["texts"]
                if text.startswith(("MA5 ", "MA10 ", "MA20 ", "MA60 "))]
    assert len(ma_rects) == 4
    assert all(rect.right() < panel._price_spread_rect.left() for rect in ma_rects)
    chart, _, _ = panel._chart_rectangles()
    assert chart.contains(panel._price_spread_rect)
    assert value[1].bottom() == label[1].bottom()


def test_spread_label_paints_only_text_on_a_transparent_background(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    chart, _, _ = panel._chart_rectangles()
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    panel._draw_price_spread(painter, chart, (bar(0),))
    painter.end()
    rect = panel._price_spread_rect.toAlignedRect()
    opaque = sum(image.pixelColor(x, y).alpha() > 0
                 for x in range(rect.left(), rect.right() + 1)
                 for y in range(rect.top(), rect.bottom() + 1))

    assert opaque > 0
    assert opaque < rect.width() * rect.height() / 2
    assert image.pixelColor(rect.left(), rect.top()).alpha() == 0

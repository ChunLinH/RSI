from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage, QPainter

from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketQuote
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def book_data(ask_levels=(), bid_levels=(), *, with_quote=True, trading=True):
    stamp = datetime(2026, 10, 30, 15, 0, 3)
    quote = MarketQuote(
        "300124", 55.91, stamp, name="汇川技术", is_trading=trading,
        ask_levels=ask_levels, bid_levels=bid_levels,
    )
    bars = tuple(
        MarketBar(stamp - timedelta(days=3-index), 50, 57, 49, 55, 1000)
        for index in range(3)
    )
    return MarketChartData(
        "300124", "汇川技术", 55.91, 50, 1, stamp, "day",
        series=ChartSeries("300124", "汇川技术", "day", bars, 54),
        quote=quote if with_quote else None,
    )


def draw_book(panel, data, *, historical_hover=False):
    panel.set_data(data)
    main, _, _ = panel._chart_rectangles()
    if historical_hover:
        positions = panel._bar_x_positions(main, data.series.bars, "day")
        panel._mouse_position = QPointF(positions[0], main.center().y())
    calls = []
    panel._draw_order_book_row = lambda _p, _r, _y, *values: calls.append(values)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    panel.render(image)
    return calls


@pytest.mark.parametrize("historical_hover", (False, True))
def test_complete_order_book_keeps_all_ten_levels(qtbot, historical_hover):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    asks = tuple((56 + i * .01, 10 + i) for i in range(5))
    bids = tuple((55.9 - i * .01, 20 + i) for i in range(5))
    calls = draw_book(panel, book_data(asks, bids), historical_hover=historical_hover)

    assert [(side, level) for side, level, *_ in calls] == [
        *(('卖', level) for level in range(5, 0, -1)),
        *(('买', level) for level in range(1, 6)),
    ]
    assert [(price, volume) for _, _, price, volume, _ in calls] == [
        *reversed(asks), *bids,
    ]


@pytest.mark.parametrize("with_quote", (False, True))
@pytest.mark.parametrize("historical_hover", (False, True))
def test_empty_order_book_still_draws_ten_placeholder_levels(
    qtbot, with_quote, historical_hover
):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    calls = draw_book(
        panel, book_data(with_quote=with_quote), historical_hover=historical_hover
    )

    assert len(calls) == 10
    assert [(side, level) for side, level, *_ in calls] == [
        *(('卖', level) for level in range(5, 0, -1)),
        *(('买', level) for level in range(1, 6)),
    ]
    assert all(not price and not volume for _, _, price, volume, _ in calls)


def test_single_level_response_preserves_its_position_and_empty_rows(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    calls = draw_book(panel, book_data(((56, 300),), ((55.9, 200),), trading=False))

    assert len(calls) == 10
    assert calls[4][0:4] == ("卖", 1, 56, 300)
    assert calls[5][0:4] == ("买", 1, 55.9, 200)
    assert all(not price and not volume for _, _, price, volume, _ in calls[:4])
    assert all(not price and not volume for _, _, price, volume, _ in calls[6:])


class RecordingPainter(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.texts = []
        self.amount_bars = []

    def drawText(self, *args):
        self.texts.append(str(args[-1]))
        super().drawText(*args)

    def fillRect(self, rect, *args):
        self.amount_bars.append(QRectF(rect))
        super().fillRect(rect, *args)


@pytest.mark.parametrize("price, volume", ((0, 300), (56, 0), (0, 0), (-56, 300)))
def test_missing_price_or_volume_does_not_show_a_normal_order_amount(qtbot, price, volume):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    image = QImage(300, 100, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = RecordingPainter(image)

    panel._draw_order_book_row(painter, QRectF(0, 0, 250, 90), 30, "卖", 1,
                               price, volume, 1000000)
    painter.end()

    assert "--" in painter.texts
    assert painter.texts[-1] == "--"
    assert all(rect.width() <= 0 for rect in painter.amount_bars)


@pytest.mark.parametrize(
    "quote_changes, expected",
    (
        ({}, "实时 · 15:00:03"),
        ({"is_trading": False}, "盘后 · 15:00:03"),
        ({"is_trading": False, "timestamp": datetime(2026, 10, 30, 12, 0, 3)},
         "休市 · 12:00:03"),
        ({"is_stale": True}, "缓存 · 10-30 15:00:03"),
    ),
)
def test_order_book_status_exposes_quote_time_and_market_state(
    qtbot, quote_changes, expected
):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = book_data(((56, 300),), ((55.9, 200),))
    data = replace(data, quote=replace(data.quote, **quote_changes))
    panel.set_data(data)
    main, _, indicator = panel._chart_rectangles()
    panel._mouse_position = main.center()
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = RecordingPainter(image)

    panel._draw_quote_panel(painter, data, main, indicator)
    painter.end()

    assert expected in painter.texts
    assert "五档买卖" in painter.texts


def test_no_quote_shows_waiting_status_alongside_fixed_book(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = book_data(with_quote=False)
    panel.set_data(data)
    main, _, indicator = panel._chart_rectangles()
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = RecordingPainter(image)

    panel._draw_quote_panel(painter, data, main, indicator)
    painter.end()

    assert "等待盘口数据" in painter.texts
    assert sum(text == "--" for text in painter.texts) == 20


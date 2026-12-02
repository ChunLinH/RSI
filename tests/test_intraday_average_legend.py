from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QFont, QFontMetrics

from rsi_monitor.market_data.base import MarketBar
from rsi_monitor.ui.intraday_chart import IntradayChartPanel


def minute(
    timestamp: datetime, close: float, volume: float, amount: float | None
) -> MarketBar:
    return MarketBar(timestamp, close, close, close, close, volume, amount)


class LegendPainter:
    def __init__(self):
        self.texts = []

    def setPen(self, _pen):
        pass

    def drawText(self, x, y, text):
        self.texts.append((x, y, text))

    def fontMetrics(self):
        return QFontMetrics(QFont())


def draw_legend(panel, bars, all_bars=None, visible_start=0):
    painter = LegendPainter()
    chart = QRectF(0, 0, 500, 200)
    positions = tuple(float(50 + index * 100) for index in range(len(bars)))
    panel._draw_series = lambda *args: None
    panel._draw_trend_lines(
        painter, chart, bars, positions, 5, 50, fill_area=False,
        all_bars=all_bars, visible_start=visible_start,
    )
    return painter.texts


def test_intraday_legend_follows_hover_then_restores_latest(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    date = datetime(2026, 11, 2, 9, 30)
    bars = (
        minute(date, 10.1, 100, 100_000),
        minute(date + timedelta(minutes=1), 12.1, 300, 360_000),
    )

    assert [text for _, _, text in draw_legend(panel, bars)] == [
        "价格 12.100", "均价 11.500"
    ]
    panel._mouse_position = QPointF(50, 100)
    hovered = draw_legend(panel, bars)
    assert [text for _, _, text in hovered] == ["价格 10.100", "均价 10.000"]
    assert hovered[1][0] > hovered[0][0] + panel.fontMetrics().horizontalAdvance(hovered[0][2])

    panel._mouse_position = None
    assert [text for _, _, text in draw_legend(panel, bars)] == [
        "价格 12.100", "均价 11.500"
    ]


def test_five_day_average_resets_at_each_trading_day():
    bars = (
        minute(datetime(2026, 10, 30, 14, 59), 10, 100, 100_000),
        minute(datetime(2026, 11, 2, 9, 30), 20, 100, 200_000),
        minute(datetime(2026, 11, 2, 9, 31), 24, 300, 720_000),
    )

    assert IntradayChartPanel._intraday_average_values(bars) == pytest.approx(
        (10, 20, 23)
    )


def test_missing_traded_amount_stays_unknown_until_next_day(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    date = datetime(2026, 10, 30, 9, 30)
    bars = (
        minute(date, 10, 100, 100_000),
        minute(date + timedelta(minutes=1), 11, 100, None),
        minute(date + timedelta(minutes=2), 12, 100, 120_000),
        minute(datetime(2026, 11, 2, 9, 30), 20, 100, 200_000),
    )

    assert panel._intraday_average_values(bars) == (10, None, None, 20)
    panel._mouse_position = QPointF(250, 100)
    assert [text for _, _, text in draw_legend(panel, bars)] == [
        "价格 12.000", "均价 --"
    ]


def test_zero_volume_minute_preserves_known_average():
    date = datetime(2026, 11, 2, 9, 30)
    bars = (
        minute(date, 10, 0, None),
        minute(date + timedelta(minutes=1), 10, 100, 100_000),
        minute(date + timedelta(minutes=2), 10, 0, None),
    )

    assert IntradayChartPanel._intraday_average_values(bars) == (None, 10, 10)


def test_visible_slice_keeps_earlier_minutes_in_cumulative_average(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    date = datetime(2026, 11, 2, 9, 30)
    bars = (
        minute(date, 10, 100, 100_000),
        minute(date + timedelta(minutes=1), 12, 300, 360_000),
        minute(date + timedelta(minutes=2), 14, 100, 140_000),
    )

    assert [text for _, _, text in draw_legend(panel, bars[2:], bars, 2)] == [
        "价格 14.000", "均价 12.000"
    ]


@pytest.mark.parametrize("auction_amount", (90_000, None))
def test_regular_average_does_not_double_count_displayed_auction(auction_amount):
    auction = minute(datetime(2026, 11, 2, 9, 25), 9, 100, auction_amount)
    regular = (
        minute(datetime(2026, 11, 2, 9, 30), 10, 200, 190_000),
        minute(datetime(2026, 11, 2, 9, 31), 11, 100, 110_000),
    )

    shown = IntradayChartPanel._intraday_average_values((auction, *regular))
    hidden = IntradayChartPanel._intraday_average_values(regular)

    assert shown[0] == (9 if auction_amount is not None else None)
    assert shown[1:] == hidden == (9.5, 10)


def test_regular_average_legend_is_identical_with_auction_shown_or_hidden(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    auction = minute(datetime(2026, 11, 2, 9, 25), 9, 100, 90_000)
    regular = (minute(datetime(2026, 11, 2, 9, 30), 10, 200, 190_000),)

    assert [text for _, _, text in draw_legend(panel, regular, (auction, *regular), 1)] == [
        text for _, _, text in draw_legend(panel, regular)
    ] == ["价格 10.000", "均价 9.500"]

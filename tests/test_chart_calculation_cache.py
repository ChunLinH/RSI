from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.ui import chart_calculations
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData


def chart_data(period="day"):
    bars = tuple(
        MarketBar(datetime(2010, 1, 1) + timedelta(days=index),
                  10 + index % 40 / 10, 10.5 + index % 40 / 10,
                  9.5 + index % 40 / 10, 10.1 + index % 40 / 10, 1000)
        for index in range(2000)
    )
    return MarketChartData("600000", "测试", bars[-1].close, 50, 0,
                           bars[-1].timestamp, period,
                           ChartSeries("600000", "测试", period, bars))


@pytest.mark.parametrize("period", ["day", "week", "month"])
@pytest.mark.parametrize("indicator", ["rsi", "macd", "kdj"])
def test_pan_and_hover_reuse_full_history_calculations(qtbot, monkeypatch, period, indicator):
    calls = Counter()
    for name in ("calculate_sma_series", "calculate_rsi_series", "calculate_macd_series",
                 "calculate_kdj_series", "calculate_chart_nine_turn_series"):
        original = getattr(chart_calculations, name)

        def count(*args, _name=name, _original=original, **kwargs):
            calls[_name] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(chart_calculations, name, count)

    panel = IntradayChartPanel(indicator)
    qtbot.addWidget(panel)
    data = chart_data(period)
    panel.set_data(data)
    image = QImage(panel.size(), QImage.Format.Format_ARGB32)
    main = panel._chart_rectangles()[0]
    for start in (200, 240, 300, 320):
        panel._zoom_ranges[period] = (start, start + 180, len(data.series.bars))
        panel._mouse_position = QPointF(main.center())
        panel.render(image)

    assert calls["calculate_sma_series"] == 4
    assert calls["calculate_chart_nine_turn_series"] == 1
    assert calls["calculate_rsi_series"] == 1  # Shared with the hover tooltip.
    if indicator != "rsi":
        assert calls[f"calculate_{indicator}_series"] == 1

    cache = panel._calculations_for(data.series.bars)
    start = 320
    bars = data.series.bars[start:start + 180]
    expected = panel._hover_text_lines(data.series, bars, 50, all_bars=data.series.bars,
                                       full_index=start + 50)
    actual = panel._hover_text_lines(data.series, bars, 50, all_bars=data.series.bars,
                                     full_index=start + 50, rsi_values=cache.rsi,
                                     nine_turn_counts=cache.nine_turn(period))
    assert actual == expected
    assert panel._price_range(bars, data.series, data.series.bars, start,
                              cache.moving_averages) == panel._price_range(
                                  bars, data.series, data.series.bars, start)


def test_cache_refreshes_for_same_length_live_correction_and_prepended_history(qtbot):
    panel = IntradayChartPanel()
    qtbot.addWidget(panel)
    data = chart_data()
    panel.set_data(data)
    first = panel._calculations_for(data.series.bars)
    previous_ma = first.moving_averages[5][-1]

    # A quote-only update keeps history and its expensive calculations intact.
    panel.set_data(replace(data, price=99))
    assert panel._calculations_for(data.series.bars) is first

    corrected = data.series.bars[:-1] + (replace(data.series.bars[-1], close=50),)
    panel.set_data(replace(data, series=replace(data.series, bars=corrected)))
    second = panel._calculations_for(corrected)
    assert second is not first
    assert second.moving_averages[5][-1] != previous_ma

    older = replace(corrected[0], timestamp=corrected[0].timestamp - timedelta(days=1))
    combined = (older,) + corrected
    third = panel._calculations_for(combined)
    assert third is not second
    assert len(third.rsi) == len(combined)
    assert third.moving_averages[5][5:] == pytest.approx(second.moving_averages[5][4:])

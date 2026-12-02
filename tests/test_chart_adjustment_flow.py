from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketDataError, MarketQuote
from rsi_monitor.market_data.chart_periods import CHART_PERIODS
from rsi_monitor.notifications.base import NotificationResult
from rsi_monitor.ui.main_window import ChartUpdateWorker, MainWindow, MonitorSession


STAMP = datetime(2026, 11, 3, 10, 0)


def series(mode="qfq", period="month", close=480, index=0):
    bar = MarketBar(STAMP + timedelta(days=index), close, close + 10, close - 10, close, 100)
    return ChartSeries("300750", "宁德时代", period, (bar,), adjustment=mode,
                       adjusted_latest_price=close if mode == "hfq" else None,
                       adjusted_latest_timestamp=STAMP if mode == "hfq" else None)


class Engine:
    def __init__(self):
        self.calls = []

    def fetch_display_quote(self):
        return MarketQuote("300750", 244, STAMP, previous_close=240)

    def fetch_chart_series(self, period, limit, adjustment="qfq"):
        self.calls.append((period, limit, adjustment))
        return series(adjustment, period)

    def fetch_chart_series_before(self, period, before, limit, adjustment="qfq"):
        self.calls.append((period, before, limit, adjustment))
        return replace(series(adjustment, period, index=-10),
                       adjusted_latest_price=None, adjusted_latest_timestamp=None)


@pytest.fixture
def flow(qtbot, monkeypatch):
    engine = Engine()
    window = MainWindow(
        engine_factory=lambda *args: engine, initial_symbol="300750",
        monitoring_periods=("1min",), default_monitoring_period="1min",
        default_buy_rsi_threshold=25, default_sell_rsi_threshold=75,
        test_notification_sender=lambda *args: NotificationResult(True, ""),
        system_tray_available=lambda: False,
    )
    qtbot.addWidget(window)
    session = MonitorSession(engine, "300750", "1min", 25, 75)
    window._sessions.append(session)
    window._chart_symbol = session.symbol
    window._chart_period_index = CHART_PERIODS.index("month")
    queued = []
    monkeypatch.setattr(window._chart_thread_pool, "start", queued.append)
    return window, session, queued


def test_mode_switch_clears_only_long_charts_and_rejects_old_inflight_result(flow):
    window, session, queued = flow
    session.chart_series = {"month": series(), "intraday": series(period="intraday")}
    window._request_current_chart_series()
    old = queued[-1]

    window._select_chart_adjustment("hfq")

    assert "month" not in session.chart_series
    assert "intraday" in session.chart_series
    assert window._intraday_chart.adjustment == "hfq"
    new = queued[-1]
    assert new is not old
    old.run()
    assert "month" not in session.chart_series
    assert window._active_chart_requests[(session.symbol, "month")] == new._request_id

    new.run()
    assert session.chart_series["month"].adjustment == "hfq"
    assert session.chart_series["month"].bars[-1].close == 480
    assert session.price == 244
    assert window._intraday_chart._data.series.previous_close is None


def test_roundtrip_switch_cannot_accept_an_earlier_generation_with_same_mode(flow):
    window, session, queued = flow
    window._request_current_chart_series()
    stale = queued[-1]
    window._select_chart_adjustment("hfq")
    window._select_chart_adjustment("qfq")
    current = queued[-1]
    current.run()
    original = session.chart_series["month"]

    stale.run()

    assert session.chart_series["month"] is original
    assert not window._chart_request_generations.get(stale._request_id)


def test_hfq_historical_request_uses_same_mode_and_preserves_latest_snapshot(flow):
    window, session, queued = flow
    window._select_chart_adjustment("hfq")
    queued[-1].run()
    current = session.chart_series["month"]

    window._request_chart_history("month")
    queued[-1].run()

    merged = session.chart_series["month"]
    assert len(merged.bars) == 2
    assert session.engine.calls[-1][-1] == "hfq"
    assert merged.adjusted_latest_price == current.adjusted_latest_price
    assert merged.adjusted_latest_timestamp == current.adjusted_latest_timestamp


def test_refresh_updates_latest_hfq_snapshot_without_discarding_history():
    current = replace(series("hfq", index=-10), adjusted_latest_price=475)
    incoming = replace(series("hfq", close=490), adjusted_latest_timestamp=STAMP + timedelta(seconds=15))

    merged = MainWindow._merge_chart_series(current, incoming, prefer_incoming=True)

    assert len(merged.bars) == 2
    assert merged.adjusted_latest_price == 490
    assert merged.adjusted_latest_timestamp == incoming.adjusted_latest_timestamp


def test_merging_different_modes_is_explicitly_rejected():
    with pytest.raises(MarketDataError, match="不同复权"):
        MainWindow._prepend_chart_series(series("hfq"), series("qfq"))


def test_minutes_do_not_request_hfq_even_when_chart_default_is_hfq():
    engine = Engine()
    session = MonitorSession(engine, "300750", "1min", 25, 75)
    worker = ChartUpdateWorker(1, session, "intraday", 240, adjustment="hfq")
    worker.run()
    assert engine.calls == [("intraday", 240, "qfq")]

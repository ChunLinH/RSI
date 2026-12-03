from dataclasses import replace
from datetime import datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from rsi_monitor.indicators.rsi import RsiCalculator
from rsi_monitor.market_data.base import ChartMarketDataProvider, ChartSeries, MarketBar, MarketQuote
from rsi_monitor.market_data.chart_periods import CHART_PERIODS
from rsi_monitor.market_data.convertible_rsi import ConvertibleRsiEntry, ConvertibleRsiSnapshot
from rsi_monitor.market_data.sector_linkage import SectorOverview
from rsi_monitor.market_data.speed_ranking import SpeedRankingEntry, SpeedRankingSnapshot
from rsi_monitor.monitoring.engine import MonitorEngine
from rsi_monitor.monitoring.session_store import MonitorDefinition
from rsi_monitor.notifications.base import NotificationResult
from rsi_monitor.notifications.console import ConsoleNotificationService
from rsi_monitor.signals.evaluator import SignalDetector
from rsi_monitor.ui.main_window import MainWindow


class RankingChartProvider(ChartMarketDataProvider):
    chart_adjustments = ("qfq", "hfq")

    def __init__(self, symbol):
        self.symbol = symbol

    def fetch_latest_quote(self):
        return MarketQuote(self.symbol, 13.4, datetime.now().astimezone(), name=f"公司{self.symbol}", previous_close=13)

    def fetch_recent_quotes(self, limit):
        return [self.fetch_latest_quote()]

    def fetch_chart_series(self, period, limit, adjustment="qfq"):
        timestamp = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0)
        return ChartSeries(
            self.symbol, f"公司{self.symbol}", period,
            tuple(MarketBar(timestamp + timedelta(minutes=i), 13, 14, 12, 13.4, 100, 134000) for i in range(3)),
            previous_close=13, adjustment=adjustment,
        )


def ranking_snapshot(*symbols):
    now = datetime.now().astimezone()
    return SpeedRankingSnapshot(tuple(
        SpeedRankingEntry(symbol, f"公司{symbol}", 13.4, 6.7, 4.6 - i, now)
        for i, symbol in enumerate(symbols or ("002889", "601566", "300516"))
    ), now)


def definitions(window):
    return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in window._sessions]


@pytest.fixture
def speed_window(qtbot):
    saved = []
    window = MainWindow(
        engine_factory=lambda symbol, period, buy, sell: MonitorEngine(
            provider=RankingChartProvider(symbol), rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell), notifier=ConsoleNotificationService(),
            price_history_size=10,
        ),
        initial_symbol="600000", monitoring_periods=("1min",), default_monitoring_period="1min",
        default_buy_rsi_threshold=30, default_sell_rsi_threshold=70,
        test_notification_sender=lambda *args: NotificationResult(True, "sent"),
        saved_monitors=[MonitorDefinition("600000", "1min", 22, 78)],
        session_saver=saved.append, system_tray_available=lambda: False,
        initial_chart_auto_hide=False,
    )
    qtbot.addWidget(window)
    window.show()
    window.stop_monitoring()
    window._chart_refresh_timer.stop()
    qtbot.waitUntil(lambda: not window._active_updates)
    window._finish_speed_ranking_update(ranking_snapshot(), None)
    window._mini_overlay.show()
    yield window, saved
    window._speed_ranking_timer.stop()
    window._watchlist_intraday_pool.waitForDone(5000)
    window._chart_thread_pool.waitForDone(5000)
    window.close()


def test_clicking_ranking_company_loads_intraday_without_changing_watchlist(speed_window, qtbot):
    window, saved = speed_window
    before = definitions(window)

    QTest.mouseClick(window._mini_overlay._speed_buttons[0], Qt.MouseButton.LeftButton)

    qtbot.waitUntil(lambda: (
        window._chart_session_for_symbol("002889") is not None
        and "intraday" in window._chart_session_for_symbol("002889").chart_series
    ))
    assert window._chart_symbol == "002889"
    assert window._current_chart_period == "intraday"
    assert window._intraday_chart.isVisible()
    assert window._intraday_chart._data.series.symbol == "002889"
    assert window._intraday_chart._data.series.bars
    assert definitions(window) == before
    assert not saved


def test_visible_watchlist_seeds_and_updates_sparkline_from_existing_quote(speed_window, qtbot):
    window, saved = speed_window
    session = window._sessions[0]
    timestamp = datetime(2026, 12, 2, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    bars = tuple(
        MarketBar(timestamp + timedelta(minutes=i), 13, 14, 12, 13.4, 100)
        for i in range(3)
    )
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        return ChartSeries(symbol, "浦发银行", "intraday", bars, previous_close=13)

    window._watchlist_intraday_fetcher = fetch
    window._mini_overlay.hide()
    window._refresh_visible_chart()
    assert not window._active_watchlist_intraday
    session.quote = None
    window._show_mini_overlay()
    qtbot.waitUntil(lambda: window._mini_overlay._rows[0].intraday is not None)
    assert window._mini_overlay._rows[0].intraday.bars == bars

    quote = MarketQuote(session.symbol, 13.7, timestamp + timedelta(minutes=1, seconds=44), previous_close=13)
    snapshot = replace(session.engine.tick(), quote=quote)
    window._render_snapshot(0, session, snapshot)
    window._refresh_visible_chart()
    updated_bars = window._mini_overlay._rows[0].intraday.bars
    assert updated_bars[:-1] == bars[:-1]
    assert updated_bars[-1].timestamp == bars[-1].timestamp
    assert updated_bars[-1].close == 13.7
    assert calls == [session.symbol]
    assert not saved


def test_clicking_t0_rsi_loads_intraday_without_adding_a_watchlist_item(speed_window, qtbot, monkeypatch):
    window, saved = speed_window
    monkeypatch.setattr("rsi_monitor.ui.main_window.is_china_market_open", lambda: True)
    now = datetime.now().astimezone()
    entry = ConvertibleRsiEntry("518880", "黄金ETF", 7.84, now, 3e9, 5.6)
    window._finish_convertible_rsi_update(ConvertibleRsiSnapshot(entry, "ready", now, 1, 1), None)

    QTest.mouseClick(window._mini_overlay._convertible_rsi_name, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(window._intraday_chart._data and window._intraday_chart._data.series))

    assert window._intraday_chart.isVisible()
    assert window._intraday_chart._data.series.symbol == "518880"
    assert window._intraday_chart._data.series.period == "intraday"
    assert definitions(window) == [("600000", "1min", 22, 78)]
    assert not saved


def test_sector_lookup_does_not_apply_previous_stock_info(speed_window, qtbot):
    window, _ = speed_window
    first_started = Event()
    release_first = Event()
    calls = []
    concepts = ("商业航天", "海工装备", "风电", "绿色电力", "储能")

    def fetch(symbol):
        calls.append(symbol)
        if symbol == "301216":
            first_started.set()
            release_first.wait(3)
            return SectorOverview(symbol, "塑料", ("PEEK材料",), "万凯新材")
        return SectorOverview(symbol, "风电设备", concepts, "金风科技")

    window._sector_info_fetcher = fetch
    try:
        window._open_ranking_chart("301216")
        qtbot.waitUntil(first_started.is_set)
        assert window._intraday_chart._sector_info.loading
        window._open_ranking_chart("002202")
        assert window._intraday_chart._sector_info.loading
        release_first.set()
        qtbot.waitUntil(lambda: window._sector_active_symbol is None and not window._intraday_chart._sector_info.loading)
        assert window._intraday_chart._sector_info.industry == "风电设备"
        assert window._intraday_chart._sector_info.concepts == concepts
        assert calls == ["301216", "002202"]
        window._select_chart_period("day")
        assert window._intraday_chart._sector_info.industry == "风电设备"
        assert calls == ["301216", "002202"]
    finally:
        release_first.set()
        window._sector_thread_pool.waitForDone(5000)


@pytest.mark.parametrize("period", ["day", "week", "month"])
def test_ranking_stock_supports_period_switch_and_next_company_returns_to_intraday(
    speed_window, qtbot, period
):
    window, saved = speed_window
    window._open_speed_stock_chart("002889")
    qtbot.waitUntil(lambda: not window._active_chart_requests)

    window._select_chart_period(period)
    qtbot.waitUntil(lambda: not window._active_chart_requests)
    assert window._intraday_chart._data.period == period
    assert window._intraday_chart._data.series.bars

    QTest.mouseClick(window._mini_overlay._speed_buttons[1], Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not window._active_chart_requests)
    assert window._chart_symbol == "601566"
    assert window._current_chart_period == "intraday"
    assert window._intraday_chart._data.series.symbol == "601566"
    assert definitions(window) == [("600000", "1min", 22, 78)]
    assert not saved


def test_ranking_click_reuses_existing_watchlist_session(speed_window, qtbot):
    window, saved = speed_window
    watchlist_session = window._sessions[0]
    window._finish_speed_ranking_update(ranking_snapshot("600000", "601566", "300516"), None)

    QTest.mouseClick(window._mini_overlay._speed_buttons[0], Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not window._active_chart_requests)

    assert window._chart_session_for_symbol("600000") is watchlist_session
    assert window._intraday_chart._data.series.symbol == "600000"
    assert definitions(window) == [("600000", "1min", 22, 78)]
    assert not saved


def test_failed_ranking_refresh_keeps_last_successful_companies(speed_window):
    window, _ = speed_window
    previous = window._speed_ranking

    window._finish_speed_ranking_update(None, RuntimeError("network interrupted"))

    assert window._speed_ranking is previous
    assert [b.property("speedSymbol") for b in window._mini_overlay._speed_buttons] == [
        entry.symbol for entry in previous.entries
    ]


def test_old_ranking_company_request_cannot_overwrite_new_company(speed_window, monkeypatch):
    window, saved = speed_window
    monkeypatch.setattr(window, "_request_current_chart_series", lambda: None)
    window._open_speed_stock_chart("002889")
    old_session = window._chart_session_for_symbol("002889")
    window._active_chart_requests[("002889", "intraday")] = 100
    window._chart_request_sessions[100] = old_session
    window._chart_request_history_before[100] = None
    window._open_speed_stock_chart("601566")
    old_series = old_session.engine.fetch_chart_series("intraday", 240)

    window._finish_chart_update(
        100, "002889", "intraday", old_series,
        old_session.engine.fetch_display_quote(), None, None,
    )

    assert window._chart_symbol == "601566"
    assert window._intraday_chart._data.symbol == "601566"
    assert window._intraday_chart._data.series is None
    assert definitions(window) == [("600000", "1min", 22, 78)]
    assert not saved

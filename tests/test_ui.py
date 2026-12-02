from dataclasses import replace
from datetime import datetime
from threading import Event
from unittest.mock import Mock

import pytest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from rsi_monitor.indicators.rsi import RsiCalculator
from rsi_monitor.market_data.base import (
    ChartMarketDataProvider,
    ChartSeries,
    MarketBar,
    MarketDataError,
    MarketDataProvider,
    MarketQuote,
)
from rsi_monitor.market_data.breadth import MarketBreadth
from rsi_monitor.market_data.chart_periods import CHART_PERIODS
from rsi_monitor.market_data.security_search import SecuritySearchResult
from rsi_monitor.monitoring.engine import MonitorEngine, MonitorSnapshot
from rsi_monitor.monitoring.session_store import MonitorDefinition
from rsi_monitor.notifications.console import ConsoleNotificationService
from rsi_monitor.notifications.base import NotificationResult
from rsi_monitor.signals.evaluator import SignalCondition, SignalDetector
from rsi_monitor.ui.main_window import ChartUpdateWorker, MainWindow, MonitorSession


@pytest.fixture
def persistence_window(qtbot):
    def create(**kwargs):
        window = MainWindow(
            engine_factory=lambda symbol, period, buy, sell: MonitorEngine(
                provider=OneQuoteProvider(symbol),
                rsi_calculator=RsiCalculator(2),
                signal_detector=SignalDetector(buy, sell),
                notifier=ConsoleNotificationService(),
                price_history_size=10,
            ),
            initial_symbol="159952",
            monitoring_periods=("1min", "5min"),
            default_monitoring_period="5min",
            default_buy_rsi_threshold=25,
            default_sell_rsi_threshold=75,
            test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
            system_tray_available=lambda: False,
            **kwargs,
        )
        qtbot.addWidget(window)
        window.show()
        return window

    return create


def test_unreadable_watchlist_blocks_edits_without_saving(persistence_window) -> None:
    saved = []
    window = persistence_window(
        saved_monitors=[MonitorDefinition("159952", "5min", 25, 75)],
        session_load_error="invalid UTF-8",
        session_saver=saved.append,
    )
    assert window._session_persistence_banner.isVisible()
    assert "已保护原数据，暂停保存" in window._session_persistence_label.text()
    assert not window._session_recover_button.isEnabled()
    assert not window._add_button.isEnabled()
    window._symbol_input.setText("600000")
    window.add_monitor()
    remove = window._table.cellWidget(0, 2)
    assert not remove.isEnabled()
    remove.click()
    assert window._sessions[0].buy_threshold == 25
    assert len(window._sessions) == 1
    window.stop_monitoring()
    window.close()
    assert not saved


def test_watchlist_recovery_saves_before_restoring_and_deduplicates(
    persistence_window, monkeypatch
) -> None:
    recovered = []
    saved = []

    def recover(definitions):
        assert window._session_load_error
        assert not window._sessions
        recovered.append(definitions)

    window = persistence_window(
        session_load_error="cannot read",
        session_recoverer=recover,
        session_saver=saved.append,
    )
    monkeypatch.setattr(
        "rsi_monitor.ui.main_window.QInputDialog.getMultiLineText",
        lambda *args: ("159952，600000\n159952 000001", True),
    )
    window._session_recover_button.click()
    expected = [MonitorDefinition(symbol, "5min", 25, 75) for symbol in ("159952", "600000", "000001")]
    assert recovered == [expected]
    assert [session.symbol for session in window._sessions] == [item.symbol for item in expected]
    assert window._session_load_error is None
    assert window._add_button.isEnabled()
    assert "已恢复 3 个自选" in window._session_persistence_label.text()
    assert not saved
    window.stop_monitoring()


@pytest.mark.parametrize("text,accepted", [("", True), ("159952 bad", True), ("159952", False)])
def test_watchlist_recovery_rejects_invalid_or_cancelled_input(
    persistence_window, monkeypatch, text, accepted
) -> None:
    recovered = []
    window = persistence_window(session_load_error="cannot read", session_recoverer=recovered.append)
    monkeypatch.setattr(
        "rsi_monitor.ui.main_window.QInputDialog.getMultiLineText",
        lambda *args: (text, accepted),
    )
    window._session_recover_button.click()
    assert not recovered
    assert window._session_load_error
    assert not window._sessions
    assert not window._add_button.isEnabled()


def test_failed_watchlist_recovery_keeps_original_list_protected(
    persistence_window, monkeypatch
) -> None:
    def fail(_definitions):
        raise OSError("disk unavailable")

    window = persistence_window(session_load_error="cannot read", session_recoverer=fail)
    monkeypatch.setattr(
        "rsi_monitor.ui.main_window.QInputDialog.getMultiLineText",
        lambda *args: ("159952", True),
    )
    window._session_recover_button.click()
    assert window._session_load_error
    assert not window._sessions
    assert "恢复保存失败" in window._session_persistence_label.text()
    assert "disk unavailable" in window._events.toPlainText()


def test_watchlist_save_failure_is_visible_and_can_be_retried(persistence_window) -> None:
    attempts = []

    def save(definitions):
        attempts.append(definitions)
        if len(attempts) == 1:
            raise OSError("disk unavailable")

    window = persistence_window(session_saver=save)
    window.add_monitor()
    assert window._session_persistence_banner.isVisible()
    assert "自选保存失败" in window._session_persistence_label.text()
    assert window._add_button.isEnabled()
    window._symbol_input.setText("600000")
    window.add_monitor()
    assert len(attempts) == 2
    assert len(attempts[-1]) == 2
    assert window._session_persistence_banner.isHidden()


class OneQuoteProvider(ChartMarketDataProvider):
    def __init__(self, symbol: str) -> None:
        self._symbol = symbol

    def fetch_latest_quote(self) -> MarketQuote:
        return MarketQuote(
            self._symbol,
            100.0,
            datetime.now().astimezone(),
            name="测试标的",
            change_percent=1.75,
        )

    def fetch_recent_quotes(self, limit: int) -> list[MarketQuote]:
        return [self.fetch_latest_quote()]

    def fetch_chart_series(self, period: str, limit: int) -> ChartSeries:
        timestamp = datetime.now().astimezone()
        return ChartSeries(
            self._symbol,
            "测试标的",
            period,
            (MarketBar(timestamp, 99, 101, 98, 100, 1_000),),
            98.28,
        )


def test_compact_watchlist_adds_and_removes_symbols_while_polling(qtbot) -> None:
    saved_monitors: list[list[MonitorDefinition]] = []

    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        assert symbol in {"159952", "600000"}
        assert period == "1min"
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min", "5min", "15min"),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        session_saver=saved_monitors.append,
    )
    qtbot.addWidget(window)

    window.add_monitor()
    window._symbol_input.setText("600000")
    window.add_monitor()

    qtbot.waitUntil(lambda: window._sessions[0].price == 100.0)

    assert window._timer.isActive()
    assert window._timer.interval() == 1_000
    assert window._watchlist_count.text() == "2 只"
    assert window._table.rowCount() == 2
    assert window._table.columnCount() == 3
    assert window._table.item(0, 0).text() == "159952"
    assert window._table.item(0, 1).text() == window._sessions[0].name
    assert window._sessions[0].change_percent == 1.75
    assert [item.symbol for item in saved_monitors[-1]] == ["159952", "600000"]

    window._table.selectRow(1)
    window.test_notification()
    assert "测试通知成功：已发送" in window._events.toPlainText()
    window._events.close()

    window._table.cellWidget(0, 2).click()
    assert saved_monitors[-1] == [MonitorDefinition("600000", "1min", 30, 70)]
    assert window._watchlist_count.text() == "1 只"
    assert window._timer.isActive()

    window._table.cellWidget(0, 2).click()
    assert saved_monitors[-1] == []
    assert window._table.rowCount() == 0
    assert not window._timer.isActive()


def test_window_restores_saved_monitor_list(qtbot) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min", "5min", "15min"),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        saved_monitors=[MonitorDefinition("159952", "5min", 25, 75)],
    )
    qtbot.addWidget(window)

    assert window._table.rowCount() == 1
    assert window._table.item(0, 0).text() == "159952"
    session = window._sessions[0]
    assert (session.period, session.buy_threshold, session.sell_threshold) == ("5min", 25, 75)
    assert window._timer.isActive()
    window.stop_monitoring()


def test_window_resolves_chinese_security_name_before_adding_monitor(qtbot) -> None:
    searched_queries: list[str] = []

    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        assert symbol == "600000"
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    def search_security(query: str) -> list[SecuritySearchResult]:
        searched_queries.append(query)
        return [SecuritySearchResult("600000", "浦发银行", "sh")]

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        security_searcher=search_security,
        system_tray_available=lambda: False,
    )
    qtbot.addWidget(window)

    window._symbol_input.setText("浦发银行")
    window.add_monitor()

    assert searched_queries == ["浦发银行"]
    assert window._symbol_input.text() == ""
    assert window._sessions[0].symbol == "600000"
    assert window._table.item(0, 0).text() == "600000"


def test_window_close_hides_to_system_tray_and_keeps_monitoring(qtbot) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        system_tray_available=lambda: True,
    )
    qtbot.addWidget(window)
    window.show()
    window.add_monitor()
    window.start_monitoring()

    window.close()

    assert window.has_system_tray
    assert window.isHidden()
    assert window._timer.isActive()
    qtbot.wait(250)
    assert not window._mini_overlay.isVisible()

    window._allow_quit = True
    window.close()


def test_window_shows_mini_overlay_when_minimized(qtbot, monkeypatch) -> None:
    saved_preferences = []

    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        system_tray_available=lambda: True,
        preference_saver=saved_preferences.append,
    )
    qtbot.addWidget(window)
    window.show()
    window.add_monitor()
    window.start_monitoring()
    qtbot.waitUntil(lambda: window._sessions[0].change_percent == 1.75)

    window.showMinimized()
    qtbot.wait(200)

    assert window.isHidden()
    assert window._mini_overlay.isVisible()
    labels = [label for row in window._mini_overlay._row_labels for label in row]
    assert [label.text() for label in labels[:7]] == [
        "测试标的",
        "--",
        "100.000",
        "+1.75%",
        "沪深京全A",
        "涨--",
        "跌--",
    ]
    assert all(text in labels[7].text() for text in ("平--", "涨停--", "跌停--", "额--"))

    # Foreground ownership varies when other Windows apps are active during this test.
    window._intraday_chart.set_auto_hide_on_focus_loss(False)
    activate_chart = Mock(wraps=window._activate_intraday_chart)
    monkeypatch.setattr(window, "_activate_intraday_chart", activate_chart)
    QTest.mouseClick(
        window._mini_overlay,
        Qt.MouseButton.LeftButton,
        pos=window._mini_overlay._row_labels[0][0].geometry().center(),
    )
    qtbot.waitUntil(
        lambda: window._intraday_chart._data is not None
        and window._intraday_chart._data.series is not None
    )

    assert window._intraday_chart.isVisible()
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.symbol == "159952"
    assert window._intraday_chart._data.series is not None
    assert [bar.close for bar in window._intraday_chart._data.series.bars] == [100]
    qtbot.waitUntil(lambda: activate_chart.call_count == 1)

    # 悬浮条可能在打开图表后重新取得焦点，快捷键仍应切换图表周期。
    QTest.keyClick(window._mini_overlay, Qt.Key.Key_PageDown)
    qtbot.waitUntil(
        lambda: window._intraday_chart._data is not None
        and window._intraday_chart._data.period == "five_day"
        and window._intraday_chart._data.series is not None
    )

    assert window._intraday_chart._data.period == "five_day"

    window._intraday_chart._period_selector.setCurrentIndex(
        window._intraday_chart._period_selector.findData("15min")
    )
    qtbot.waitUntil(
        lambda: window._intraday_chart._data is not None
        and window._intraday_chart._data.period == "15min"
        and window._intraday_chart._data.series is not None
    )

    assert window._intraday_chart._data.period == "15min"

    window._auto_hide_chart_action.setChecked(False)
    window._show_call_auction_action.setChecked(False)
    window._intraday_chart.set_quote_panel_collapsed(True)
    window._intraday_chart._indicator_selector.setCurrentIndex(2)

    assert saved_preferences[-1].chart_auto_hide is False
    assert saved_preferences[-1].chart_indicator == "kdj"
    assert saved_preferences[-1].show_call_auction is False
    assert saved_preferences[-1].quote_panel_collapsed is True
    assert window._intraday_chart._data.show_call_auction is False

    window._toggle_intraday_chart("159952")

    assert not window._intraday_chart.isVisible()

    window._restore_from_mini_overlay()

    assert not window._mini_overlay.isVisible()
    assert window.isVisible()

    dragged_position = window._mini_overlay.pos() + QPoint(-80, 50)
    window._mini_overlay.move(dragged_position)
    window._show_mini_overlay()

    assert window._mini_overlay.pos() == dragged_position


def test_mini_overlay_sorts_rows_by_rsi_descending(qtbot) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
    )
    qtbot.addWidget(window)
    window.add_monitor()
    window._symbol_input.setText("159142")
    window.add_monitor()
    window._symbol_input.setText("159325")
    window.add_monitor()
    window._sessions[0].name = "跌幅小"
    window._sessions[0].change_percent = -1.0
    window._sessions[0].rsi = 82.0
    window._sessions[1].name = "涨幅大"
    window._sessions[1].change_percent = 2.1
    window._sessions[1].rsi = 38.0
    window._sessions[2].name = "暂无涨跌"
    window._sessions[2].change_percent = None
    window._sessions[2].rsi = 50.0
    window._market_breadth = MarketBreadth(
        "沪深京全A", 500, 4650, 60, -2.23,
        limit_up_count=68, limit_down_count=9,
    )

    window._update_mini_overlay()

    row_labels = [row[0] for row in window._mini_overlay._row_labels]
    assert [label.text() for label in row_labels] == [
        "跌幅小",
        "暂无涨跌",
        "涨幅大",
        "沪深京全A",
    ]
    footer_text = window._mini_overlay._row_labels[-1][3].text()
    assert "涨停" in footer_text and "68" in footer_text
    assert "跌停" in footer_text and "9" in footer_text

    window._mini_overlay._sort_actions["change_percent"].trigger()

    assert window._overlay_sort_mode == "change_percent"
    assert [label.text() for label in [row[0] for row in window._mini_overlay._row_labels]] == [
        "涨幅大",
        "跌幅小",
        "暂无涨跌",
        "沪深京全A",
    ]


def test_market_update_passes_arithmetic_average_to_the_visible_footer(persistence_window):
    window = persistence_window()
    snapshot = MarketBreadth(
        "沪深京全A", 3579, 837, 1165, 1.31,
        average_change_percent=-0.72,
    )

    window._finish_market_breadth_update(snapshot, None)

    details = window._mini_overlay._row_labels[-1][3]
    assert "均跌-0.72%" in details.text()
    assert "+1.31%" not in details.text()
    assert "算术平均" in details.toolTip()


def test_market_footer_uses_its_own_timer_during_trading(persistence_window, qtbot, monkeypatch):
    market_open = False
    monkeypatch.setattr("rsi_monitor.ui.main_window.is_china_market_open", lambda: market_open)
    calls = []

    def fetch():
        calls.append(1)
        return MarketBreadth("沪深京全A", 3000 + len(calls), 2000, 100, 0)

    window = persistence_window(
        market_breadth_fetcher=fetch,
        market_breadth_refresh_interval_seconds=0.03,
    )
    qtbot.waitUntil(lambda: window._market_breadth is not None)
    qtbot.wait(100)
    assert len(calls) == 1
    assert not window._speed_ranking_timer.isActive()

    market_open = True
    qtbot.waitUntil(lambda: window._market_breadth.up_count >= 3003)
    assert window._mini_overlay._row_labels[-1][1].text() == f"涨{window._market_breadth.up_count}"
    window.close()
    assert not window._market_breadth_timer.isActive()


def test_each_market_snapshot_updates_visible_unfinished_kline(qtbot) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
    )
    qtbot.addWidget(window)
    window.add_monitor()
    session = window._sessions[0]
    timestamp = datetime.now().astimezone().replace(second=0, microsecond=0)
    session.chart_series["intraday"] = ChartSeries(
        "159952",
        "测试标的",
        "intraday",
        (MarketBar(timestamp, 100, 100, 99, 100, 500),),
        98,
    )
    session.quote = MarketQuote(
        "159952",
        100,
        timestamp,
        name="测试标的",
        cumulative_volume=1_000,
    )
    window._chart_symbol = "159952"
    latest_quote = MarketQuote(
        "159952",
        101,
        timestamp.replace(second=1),
        name="测试标的",
        change_percent=3.06,
        cumulative_volume=1_020,
    )
    snapshot = MonitorSnapshot(
        quote=latest_quote,
        rsi=61.5,
        rsi_values={6: 61.5},
        signal=SignalCondition.NONE,
        notification_status="等待信号",
        connection_status="已连接",
        price_history=(99, 100, 101),
    )

    window._render_snapshot(0, session, snapshot)

    updated = session.chart_series["intraday"].bars[-1]
    assert updated.close == 101
    assert updated.high == 101
    assert updated.volume == 520
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.series is not None
    assert window._intraday_chart._data.series.bars[-1].close == 101


def test_chart_refresh_populates_closed_quote_overview_without_monitoring(qtbot) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="600839",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
    )
    qtbot.addWidget(window)
    window.add_monitor()
    session = window._sessions[0]
    window._chart_symbol = session.symbol
    timestamp = datetime.now().astimezone().replace(hour=15, minute=0)
    quote = MarketQuote(
        session.symbol,
        7.05,
        timestamp,
        name="四川长虹",
        is_trading=False,
        previous_close=6.86,
        open_price=6.87,
        high_price=7.26,
        low_price=6.85,
        cumulative_volume=1_672_941,
        cumulative_amount=1_174_935_764,
        bid_levels=((7.04, 7269),),
        ask_levels=((7.05, 9535),),
    )
    series = ChartSeries(
        session.symbol,
        quote.name,
        "intraday",
        (MarketBar(timestamp, 7.05, 7.05, 7.05, 7.05, 100),),
        quote.previous_close,
    )

    window._finish_chart_update(1, session.symbol, "intraday", series, quote, None, None)

    assert session.price == 7.05
    assert session.quote is not None
    assert session.quote.is_trading is False
    assert session.quote.bid_levels == ((7.04, 7269),)
    assert session.quote.ask_levels == ((7.05, 9535),)
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.quote == session.quote


def test_stale_intraday_refresh_never_creates_synthetic_gap_bar_and_recovers(
    qtbot,
) -> None:
    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="301216",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        system_tray_available=lambda: False,
    )
    qtbot.addWidget(window)
    window.add_monitor()
    session = window._sessions[0]
    window._chart_symbol = session.symbol
    trading_day = datetime.now().astimezone().replace(
        hour=10, minute=11, second=0, microsecond=0
    )
    cached_bar = MarketBar(trading_day, 20.0, 20.1, 19.9, 20.0, 100, 200_000)
    stale = ChartSeries(
        session.symbol,
        "万凯新材",
        "intraday",
        (cached_bar,),
        previous_close=19.8,
        is_stale=True,
    )

    for request_id, minute in ((1, 26), (2, 27)):
        quote = MarketQuote(
            session.symbol,
            20.3,
            trading_day.replace(minute=minute),
            name="万凯新材",
            cumulative_volume=1_000 + request_id * 10,
            cumulative_amount=2_000_000 + request_id * 20_000,
        )
        window._finish_chart_update(
            request_id, session.symbol, "intraday", stale, quote, None, None
        )
        displayed = session.chart_series["intraday"]
        assert displayed.bars == (cached_bar,)
        assert displayed.is_stale is True

    fresh_bar = MarketBar(
        trading_day.replace(minute=26), 20.2, 20.3, 20.1, 20.25, 20, 40_000
    )
    fresh = replace(stale, bars=(cached_bar, fresh_bar), is_stale=False)
    fresh_quote = MarketQuote(
        session.symbol,
        20.35,
        trading_day.replace(minute=27),
        name="万凯新材",
        cumulative_volume=1_030,
        cumulative_amount=2_060_000,
    )

    window._finish_chart_update(
        3, session.symbol, "intraday", fresh, fresh_quote, None, None
    )

    recovered = session.chart_series["intraday"]
    assert recovered.is_stale is False
    assert [bar.timestamp.minute for bar in recovered.bars] == [11, 26, 27]
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.series == recovered


def test_display_quote_refresh_does_not_erase_previous_order_book() -> None:
    timestamp = datetime.now().astimezone()
    previous = MarketQuote(
        "600839",
        7.05,
        timestamp,
        name="四川长虹",
        previous_close=6.86,
        bid_levels=((7.04, 7269),),
        ask_levels=((7.05, 9535),),
    )
    current = MarketQuote("600839", 7.06, timestamp, name="四川长虹")

    merged = MainWindow._merge_display_quote(previous, current)

    assert merged.price == 7.06
    assert merged.previous_close == 6.86
    assert merged.bid_levels == previous.bid_levels
    assert merged.ask_levels == previous.ask_levels


def test_chart_worker_fetches_quote_and_series_for_the_display(qtbot) -> None:
    engine = MonitorEngine(
        provider=OneQuoteProvider("600839"),
        rsi_calculator=RsiCalculator(2),
        signal_detector=SignalDetector(30, 70),
        notifier=ConsoleNotificationService(),
        price_history_size=10,
    )
    session = MonitorSession(engine, "600839", "1min", 30, 70)
    worker = ChartUpdateWorker(7, session, "intraday", 240)
    results: list[tuple] = []
    worker.signals.finished.connect(lambda *args: results.append(args))

    worker.run()

    assert len(results) == 1
    request_id, symbol, period, series, quote, chart_error, quote_error = results[0]
    assert (request_id, symbol, period) == (7, "600839", "intraday")
    assert series.name == "测试标的"
    assert quote.price == 100.0
    assert chart_error is None
    assert quote_error is None


def test_chart_error_survives_quote_refresh_and_is_scoped_until_retry_succeeds(
    qtbot,
) -> None:
    def create_test_engine(
        symbol: str, period: str, buy: float, sell: float
    ) -> MonitorEngine:
        return MonitorEngine(
            provider=OneQuoteProvider(symbol),
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="002249",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        system_tray_available=lambda: False,
    )
    qtbot.addWidget(window)
    window.add_monitor()
    window._symbol_input.setText("600000")
    window.add_monitor()
    failing_session, other_session = window._sessions
    window._chart_symbol = failing_session.symbol
    window._chart_period_index = CHART_PERIODS.index("day")

    request_key = (failing_session.symbol, "day")
    window._chart_request_history_before[1] = None
    window._chart_request_sessions[1] = failing_session
    window._active_chart_requests[request_key] = 1
    window._finish_chart_update(
        1,
        failing_session.symbol,
        "day",
        None,
        None,
        MarketDataError("日 K 接口暂不可用"),
        None,
    )

    assert failing_session.chart_errors == {"day": "日 K 接口暂不可用"}
    assert other_session.chart_errors == {}
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.error == "日 K 接口暂不可用"

    timestamp = datetime.now().astimezone().replace(second=0, microsecond=0)
    quote = MarketQuote(
        failing_session.symbol,
        7.70,
        timestamp,
        name="大洋电机",
        change_percent=10.0,
    )
    window._render_snapshot(
        0,
        failing_session,
        MonitorSnapshot(
            quote=quote,
            rsi=80.0,
            rsi_values={6: 80.0},
            signal=SignalCondition.NONE,
            notification_status="等待信号",
            connection_status="已连接",
            price_history=(7.0, 7.7),
        ),
    )

    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.error == "日 K 接口暂不可用"

    window._chart_period_index = CHART_PERIODS.index("week")
    window._update_intraday_chart()
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.error == ""

    window._chart_period_index = CHART_PERIODS.index("day")
    window._chart_symbol = other_session.symbol
    window._update_intraday_chart()
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.error == ""

    window._chart_symbol = failing_session.symbol
    window._chart_request_history_before[2] = None
    window._chart_request_sessions[2] = failing_session
    window._active_chart_requests[request_key] = 2
    window._update_intraday_chart()
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.loading is True
    assert window._intraday_chart._data.error == "日 K 接口暂不可用"

    series = ChartSeries(
        failing_session.symbol,
        "大洋电机",
        "day",
        (MarketBar(timestamp, 7.0, 7.7, 6.9, 7.7, 1_000),),
        previous_close=7.0,
    )
    window._finish_chart_update(
        2,
        failing_session.symbol,
        "day",
        series,
        quote,
        None,
        None,
    )

    assert failing_session.chart_errors == {}
    assert window._intraday_chart._data is not None
    assert window._intraday_chart._data.loading is False
    assert window._intraday_chart._data.error == ""
    assert window._intraday_chart._data.series is not None


def test_chart_history_merge_is_sorted_and_keeps_current_overlap() -> None:
    timestamp = datetime(2025, 1, 1).astimezone()
    current = ChartSeries(
        "600839",
        "测试标的",
        "day",
        (
            MarketBar(timestamp.replace(day=2), 2, 2, 2, 20, 1),
            MarketBar(timestamp.replace(day=3), 3, 3, 3, 30, 1),
        ),
        previous_close=19,
    )
    older = ChartSeries(
        "600839",
        "测试标的",
        "day",
        (
            MarketBar(timestamp, 1, 1, 1, 10, 1),
            MarketBar(timestamp.replace(day=2), 2, 2, 2, 99, 1),
        ),
        previous_close=9,
    )

    merged = MainWindow._prepend_chart_series(current, older)

    assert [bar.timestamp.day for bar in merged.bars] == [1, 2, 3]
    assert merged.bars[1].close == 20
    assert merged.previous_close == 19

    refreshed = MainWindow._merge_chart_series(
        current,
        ChartSeries(
            "600839",
            "测试标的",
            "day",
            (MarketBar(timestamp.replace(day=2), 2, 2, 2, 22, 1),),
            previous_close=21,
        ),
        prefer_incoming=True,
    )
    assert refreshed.bars[0].close == 22
    assert refreshed.previous_close == 21


class BlockingQuoteProvider(MarketDataProvider):
    def __init__(self, symbol: str, started: Event, release: Event) -> None:
        self._symbol = symbol
        self._started = started
        self._release = release
        self.call_count = 0

    def fetch_latest_quote(self) -> MarketQuote:
        self.call_count += 1
        self._started.set()
        self._release.wait(timeout=2)
        return MarketQuote(self._symbol, 100.0, datetime.now().astimezone(), name="测试标的")


def test_slow_market_request_does_not_block_ui_or_repeat(qtbot) -> None:
    started = Event()
    release = Event()
    providers: list[BlockingQuoteProvider] = []

    def create_test_engine(symbol: str, period: str, buy: float, sell: float) -> MonitorEngine:
        provider = BlockingQuoteProvider(symbol, started, release)
        providers.append(provider)
        return MonitorEngine(
            provider=provider,
            rsi_calculator=RsiCalculator(2),
            signal_detector=SignalDetector(buy, sell),
            notifier=ConsoleNotificationService(),
            price_history_size=10,
        )

    window = MainWindow(
        engine_factory=create_test_engine,
        initial_symbol="159952",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=30,
        default_sell_rsi_threshold=70,
        test_notification_sender=lambda symbol, period: NotificationResult(True, "已发送"),
        system_tray_available=lambda: True,
    )
    qtbot.addWidget(window)
    window.show()
    window.add_monitor()

    window.start_monitoring()
    qtbot.waitUntil(started.is_set)
    window._poll_due_monitors()
    window._poll_due_monitors()

    assert window._timer.isActive()
    assert providers[0].call_count == 1

    window.close()
    assert window.isHidden()

    release.set()
    qtbot.waitUntil(lambda: not window._active_updates)
    window._allow_quit = True
    window.close()

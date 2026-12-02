from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.notifications.base import NotificationResult
from rsi_monitor.ui import main_window
from rsi_monitor.ui.main_window import MainWindow, MonitorSession


SHANGHAI = ZoneInfo("Asia/Shanghai")


def at(hour, minute=0, second=0, day=19):
    return datetime(2026, 11, day, hour, minute, second, tzinfo=SHANGHAI)


@pytest.fixture
def auction_window(qtbot):
    saved = []
    window = MainWindow(
        engine_factory=lambda *_args: None,
        initial_symbol="300604",
        monitoring_periods=("1min",),
        default_monitoring_period="1min",
        default_buy_rsi_threshold=25,
        default_sell_rsi_threshold=75,
        test_notification_sender=lambda *_args: NotificationResult(True, "测试"),
        system_tray_available=lambda: False,
        preference_saver=saved.append,
    )
    qtbot.addWidget(window)
    qtbot.addWidget(window._intraday_chart)
    qtbot.addWidget(window._mini_overlay)
    window._call_auction_timer.stop()
    window._chart_refresh_timer.stop()
    window.show()
    return window, saved


@pytest.mark.parametrize("now,visible", [
    (at(8, 59, 59), False),
    (at(9), True),
    (at(9, 29, 59), True),
    (at(9, 30), False),
    (at(15), False),
    (datetime(2026, 11, 19, 1, 0, tzinfo=timezone.utc), True),
    (datetime(2026, 11, 19, 1, 30, tzinfo=timezone.utc), False),
])
def test_auction_menu_item_follows_beijing_time_boundaries(auction_window, now, visible):
    window, saved = auction_window

    window._update_call_auction_visibility(now)

    action = window._show_call_auction_action
    assert action.isVisible() is visible
    assert window._call_auction_time_active is visible
    assert action.isChecked()
    assert saved == []


def test_next_morning_restores_menu_item_without_resetting_saved_choice(auction_window):
    window, saved = auction_window
    window._show_call_auction_action.setChecked(False)
    saved.clear()

    for now, expected in [(at(9, 30), False), (at(0, day=20), False), (at(9, day=20), True)]:
        window._update_call_auction_visibility(now)
        assert window._show_call_auction_action.isVisible() is expected
        assert not window._show_call_auction_action.isChecked()
    assert saved == []


def install_intraday_series(window):
    auction = MarketBar(at(9, 20), 10, 10, 10, 10, 100)
    regular = MarketBar(at(9, 30), 11, 11, 11, 11, 200)
    series = ChartSeries("300604", "测试", "intraday", (regular,), auction_bars=(auction,))
    session = MonitorSession(None, "300604", "1min", 25, 75)
    session.chart_series["intraday"] = series
    session.opening_auction_bars = (auction,)
    window._sessions.append(session)
    window._chart_symbol = session.symbol
    window._chart_period_index = 0
    return series, auction, regular


def displayed_bars(window):
    data = window._intraday_chart._data
    return window._intraday_chart._visible_bars(
        data.series, data.show_call_auction, data.opening_auction_bars
    )


def test_open_intraday_chart_drops_only_auction_bars_at_0930(auction_window):
    window, saved = auction_window
    series, auction, regular = install_intraday_series(window)
    window._update_call_auction_visibility(at(9, 29, 59))
    window._update_intraday_chart()
    assert displayed_bars(window) == (auction, regular)

    window._update_call_auction_visibility(at(9, 30))

    assert displayed_bars(window) == (regular,)
    assert window._intraday_chart._data.series is series
    assert window._show_call_auction_action.isChecked()
    assert saved == []


def test_unchecked_auction_stays_off_even_during_display_window(auction_window):
    window, saved = auction_window
    _series, _auction, regular = install_intraday_series(window)
    window._show_call_auction_action.setChecked(False)
    saved.clear()

    window._update_call_auction_visibility(at(9, 20))
    window._update_intraday_chart()

    assert window._show_call_auction_action.isVisible()
    assert displayed_bars(window) == (regular,)
    assert saved == []


def test_timer_switches_existing_window_without_monitoring_or_reopening(
    auction_window, monkeypatch, qtbot
):
    window, saved = auction_window
    window._update_call_auction_visibility(at(9, 29, 59))

    class AfterOpening(datetime):
        @classmethod
        def now(cls, tz=None):
            now = at(9, 30)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(main_window, "datetime", AfterOpening)
    assert not window._timer.isActive()
    assert window._call_auction_timer.interval() <= 1000
    window._call_auction_timer.start()

    qtbot.waitUntil(lambda: not window._show_call_auction_action.isVisible(), timeout=2500)

    assert not window._call_auction_time_active
    assert saved == []

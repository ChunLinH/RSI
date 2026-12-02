from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from rsi_monitor.market_data.speed_ranking import SpeedRankingEntry, SpeedRankingSnapshot
from rsi_monitor.ui.mini_overlay import MiniOverlay, MiniOverlayFooter, MiniOverlayRow


def _snapshot(*, age_seconds: int = 0) -> SpeedRankingSnapshot:
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    quote_time = now - timedelta(seconds=age_seconds)
    return SpeedRankingSnapshot(
        entries=(
            SpeedRankingEntry("002889", "东方嘉盛", 13.41, 6.77, 4.60, quote_time),
            SpeedRankingEntry("601566", "九牧王", 11.23, 6.95, 4.27, quote_time),
            SpeedRankingEntry("300516", "久之洋", 36.00, 12.96, 4.05, quote_time),
        ),
        fetched_at=now,
    )


def _overlay(qtbot) -> MiniOverlay:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows(
        [MiniOverlayRow("300750", "宁德时代", 68.42, 247.82, 3.18)],
        MiniOverlayFooter("全A", 3000, 2000, 100, 1.2),
    )
    overlay.show()
    qtbot.waitExposed(overlay)
    return overlay


def test_speed_line_stays_compact_and_retains_existing_watchlist(qtbot) -> None:
    overlay = _overlay(qtbot)
    original_labels = list(overlay._row_labels)
    original_text = [[label.text() for label in row] for row in original_labels]
    overlay._speed_line.hide()
    overlay._root_layout.activate()
    overlay.adjustSize()
    previous_size = overlay.size()

    overlay.set_speed_ranking(_snapshot())
    overlay._speed_line.show()
    overlay._root_layout.activate()
    overlay.adjustSize()

    assert overlay.height() == previous_size.height() + 22
    assert overlay.width() == previous_size.width()
    assert overlay._speed_details.isHidden()
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert [name.text() for name, _ in overlay._speed_labels] == [
        "东方嘉盛", "九牧王", "久之洋"
    ]
    assert [speed.text() for _, speed in overlay._speed_labels] == [
        "+4.60%", "+4.27%", "+4.05%"
    ]
    assert overlay._row_labels == original_labels
    assert [[label.text() for label in row] for row in overlay._row_labels] == original_text


def test_speed_company_click_keeps_symbol_captured_before_ranking_update(qtbot) -> None:
    overlay = _overlay(qtbot)
    snapshot = _snapshot()
    overlay.set_speed_ranking(snapshot)
    clicked = []
    overlay.speed_stock_clicked.connect(clicked.append)
    button = overlay._speed_buttons[0]

    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    overlay.set_speed_ranking(
        SpeedRankingSnapshot(tuple(reversed(snapshot.entries)), snapshot.fetched_at)
    )
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)

    assert clicked == ["002889"]
    assert button.property("speedSymbol") == "300516"
    assert [row.symbol for row in overlay._rows] == ["300750"]


def test_speed_details_toggle_source_time_and_return_to_one_line(qtbot) -> None:
    overlay = _overlay(qtbot)
    snapshot = _snapshot()
    overlay.set_speed_ranking(snapshot)
    compact_size = overlay.size()

    QTest.mouseClick(overlay._speed_toggle, Qt.MouseButton.LeftButton)

    assert overlay._speed_details.isVisible()
    detail = overlay._speed_detail_labels[0]
    assert "13.410" in detail.text()
    assert "+6.77%" in detail.text()
    assert snapshot.entries[0].quote_time.strftime("%H:%M:%S") in detail.text()
    assert snapshot.entries[0].quote_time.strftime("%Y-%m-%d") in detail.toolTip()

    QTest.mouseClick(overlay._speed_toggle, Qt.MouseButton.LeftButton)

    assert overlay._speed_details.isHidden()
    assert overlay.size() == compact_size


def test_speed_interruption_retains_ranking_and_marks_old_data(qtbot) -> None:
    overlay = _overlay(qtbot)
    overlay.set_speed_ranking(_snapshot())
    original_names = [name.text() for name, _ in overlay._speed_labels]

    overlay.set_speed_ranking(None, "请求超时")

    assert overlay._speed_status.text() == "中断"
    assert "请求超时" in overlay._speed_status.toolTip()
    assert [name.text() for name, _ in overlay._speed_labels] == original_names
    assert all("#909090" in speed.styleSheet() for _, speed in overlay._speed_labels)
    assert all(button.isEnabled() for button in overlay._speed_buttons)


def test_speed_source_delay_and_closed_market_are_distinguished(qtbot) -> None:
    overlay = _overlay(qtbot)
    snapshot = _snapshot(age_seconds=90)
    overlay.set_speed_ranking(snapshot)

    assert overlay._speed_status.text() == "延迟"
    assert "已延迟" in overlay._speed_buttons[0].toolTip()

    overlay.set_speed_ranking(snapshot, market_open=False)

    assert overlay._speed_status.text() == "休市"
    assert "休市快照" in overlay._speed_detail_time.text()
    assert all("#909090" in speed.styleSheet() for _, speed in overlay._speed_labels)


def test_speed_missing_timestamp_does_not_use_fetch_time_as_quote_time(qtbot) -> None:
    overlay = _overlay(qtbot)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    snapshot = SpeedRankingSnapshot(
        (SpeedRankingEntry("002889", "东方嘉盛", 13.41, 6.77, 4.6, None),), now
    )

    overlay.set_speed_ranking(snapshot)

    assert overlay._speed_status.text() == "延迟"
    assert "行情时间未提供" in overlay._speed_buttons[0].toolTip()
    assert "时间未提供" in overlay._speed_detail_labels[0].text()
    assert not overlay._speed_buttons[1].isEnabled()

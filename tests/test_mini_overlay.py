from dataclasses import replace
from datetime import datetime
import re

import pytest

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QCursor, QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolTip
from rsi_monitor.market_data.base import ChartSeries, MarketBar
from rsi_monitor.market_data.convertible_rsi import ConvertibleRsiEntry, ConvertibleRsiSnapshot
from rsi_monitor.ui.mini_overlay import MiniOverlay, MiniOverlayFooter, MiniOverlayRow
from rsi_monitor.ui.preferences import OVERLAY_FIELDS


def test_t0_rsi_shows_funds_in_one_compact_transparent_row(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows([MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75)])
    overlay.show()
    qtbot.waitExposed(overlay)
    baseline_height = overlay.height()
    line = overlay._convertible_rsi_line
    assert line.isHidden()
    timestamp = datetime(2026, 12, 1, 13, 22, 1)
    entry = ConvertibleRsiEntry("159941", "纳指ETF", 7.841, timestamp, 3e9, 5.6)

    overlay.set_convertible_rsi(ConvertibleRsiSnapshot(entry=entry, status="ready", timestamp=timestamp))

    button = overlay._convertible_rsi_name
    assert line.isVisible()
    assert overlay.height() == baseline_height + line.height()
    assert overlay._speed_line.geometry().bottom() < line.geometry().top()
    assert line.geometry().bottom() < overlay._header_divider.geometry().top()
    assert overlay._convertible_rsi_label.text() == "T+0 RSI<10"
    assert button.text() == "纳指ETF"
    assert overlay._convertible_rsi_value.text() == "7.84"
    assert "#5dcc8a" in overlay._convertible_rsi_value.styleSheet()
    assert "1分钟 RSI(6)" in button.toolTip()
    assert "沪深 T+0 场内基金（剔除债券类）" in button.toolTip()
    assert "场内基金 · 纳指ETF 159941" in button.toolTip()
    assert "13:22:01" in button.toolTip()
    assert "市值 > 20亿元" in button.toolTip()
    assert "当前市值：30.00亿元" in button.toolTip()
    assert "日内振幅 > 5%" in button.toolTip()
    assert "日内振幅：5.60%" in button.toolTip()
    assert overlay.grab().toImage().pixelColor(line.geometry().right() - 2, line.geometry().center().y()).alpha() <= 3

    clicked = []
    overlay.convertible_rsi_clicked.connect(clicked.append)
    with qtbot.waitSignal(overlay.convertible_rsi_clicked, timeout=1_000) as click:
        QTest.mousePress(button, Qt.MouseButton.LeftButton)
        updated = replace(entry, symbol="518880", name="黄金ETF", rsi=9.998)
        overlay.set_convertible_rsi(ConvertibleRsiSnapshot(entry=updated, status="ready"))
        QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    assert click.args == ["159941"]
    assert clicked == ["159941"]
    assert overlay._convertible_rsi_value.text() == "9.99"
    assert button.text() == "黄金ETF"
    assert "场内基金 · 黄金ETF 518880" in button.toolTip()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert clicked == ["159941", "518880"]


def test_convertible_rsi_clears_the_candidate_when_it_cannot_rank(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    timestamp = datetime(2026, 12, 1, 13, 22, 1)
    entry = ConvertibleRsiEntry("159941", "纳指ETF", 7.841, timestamp, 3e9, 5.6)
    ready = ConvertibleRsiSnapshot(entry=entry, status="ready")
    button = overlay._convertible_rsi_name

    for snapshot, args, expected in (
        (None, {}, "载入中"),
        (replace(ready, status="loading", scanned_count=12, total_count=301), {}, "载入中"),
        (replace(ready, entry=None), {}, "暂无"),
        (replace(ready, entry=replace(entry, rsi=10)), {}, "暂无"),
        (replace(ready, entry=replace(entry, market_cap=2e9)), {}, "暂无"),
        (replace(ready, entry=replace(entry, market_cap=1e9)), {}, "暂无"),
        (replace(ready, entry=replace(entry, amplitude=5)), {}, "暂无"),
        (replace(ready, entry=replace(entry, amplitude=4.99)), {}, "暂无"),
        (replace(ready, status="stale"), {}, "延迟"),
        (ready, {"error": "请求超时"}, "延迟"),
        (ready, {"market_open": False}, "休市"),
        (replace(ready, status="closed"), {}, "休市"),
    ):
        overlay.set_convertible_rsi(ready)
        overlay.set_convertible_rsi(snapshot, **args)
        assert button.text() == expected
        assert not button.isEnabled()
        assert button.property("convertibleSymbol") is None
        assert overlay._convertible_rsi_value.text() == ""


def test_overlay_shows_name_rsi_price_and_change_percent(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)

    overlay.set_rows([MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75)])

    assert [label.text() for label in overlay._row_labels[0]] == [
        "创业板ETF广发",
        "58.13",
        "2.204",
        "+1.75%",
    ]
    labels = list(overlay._row_labels[0])
    assert all("font-size: 12px" in label.styleSheet() for label in labels)
    assert all("font-weight" not in label.styleSheet() for label in labels)

    overlay.set_rows([MiniOverlayRow("159952", "创业板ETF广发", 58.14, 2.205, 1.76)])

    assert list(overlay._row_labels[0]) == labels
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus


def test_intraday_sparkline_uses_full_session_width_and_repaints_in_place(qtbot) -> None:
    clicked = []
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None, clicked.append)
    qtbot.addWidget(overlay)
    row = MiniOverlayRow("301216", "一只名称会超过新宽度的股票", 65.2, 10.5, 5.0)
    overlay.set_rows([row])
    overlay.show()
    qtbot.waitExposed(overlay)
    initial_geometry = overlay.geometry()
    name, rsi, price, change = overlay._row_labels[0]
    label_geometry = [label.geometry() for label in (rsi, price, change)]
    sparkline = overlay._sparklines[0]
    assert name.toolTip() == row.name
    assert name.text().endswith("…")
    assert name.geometry().right() < sparkline.geometry().left()
    assert sparkline.geometry().right() < rsi.geometry().left()

    bars = tuple(
        MarketBar(datetime(2026, 12, 2, hour, minute), close, close, close, close, 0)
        for hour, minute, close in [(9, 30, 10.0), (10, 30, 10.2), (11, 30, 10.5)]
    )
    intraday = ChartSeries(row.symbol, row.name, "intraday", bars, previous_close=10.0)
    overlay.set_rows([replace(row, intraday=intraday)])
    assert overlay._sparklines[0] is sparkline
    assert sparkline._points == ((0.0, 10.0), (0.25, 10.2), (0.5, 10.5))
    morning_image = overlay.grab().toImage()
    trace = sparkline.grab().toImage()
    def rightmost_red_pixel() -> int:
        return max(
            x
            for x in range(trace.width())
            for y in range(trace.height())
            if (pixel := trace.pixelColor(x, y)).alpha() > 50
            and pixel.red() > pixel.green() + 50
        )

    assert abs(rightmost_red_pixel() - trace.width() / 2) <= 2

    for hour, minute, fraction in [(9, 40, 1 / 24), (13, 0, 0.5), (14, 0, 0.75), (15, 0, 1.0)]:
        latest = replace(bars[-1], timestamp=datetime(2026, 12, 2, hour, minute))
        overlay.set_rows([replace(row, intraday=replace(intraday, bars=(bars[0], latest)))])
        trace = sparkline.grab().toImage()
        assert abs(rightmost_red_pixel() - (2 + fraction * (trace.width() - 4))) <= 2

    live = replace(bars[-1], close=9.8)
    overlay.set_rows([replace(row, intraday=replace(intraday, bars=(*bars[:-1], live)))])
    image = overlay.grab().toImage()
    assert sparkline._points[-1] == (0.5, 9.8)
    assert image != morning_image
    assert image.pixelColor(sparkline.geometry().right() - 2, sparkline.geometry().top() + 2).alpha() <= 3
    assert overlay.geometry() == initial_geometry
    assert [label.geometry() for label in (rsi, price, change)] == label_geometry

    QTest.mouseClick(overlay._drag_surface, Qt.MouseButton.LeftButton, pos=sparkline.geometry().center())
    assert clicked == [row.symbol]


def test_entire_overlay_surface_can_be_dragged(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows(
        [
            MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75),
            MiniOverlayRow("159142", "科创创业ETF", 54.24, 1.261, 2.10),
            MiniOverlayRow("159325", "半导体ETF南方", 63.44, 2.250, 2.09),
        ]
    )
    overlay.move(200, 200)
    overlay.show()
    qtbot.waitExposed(overlay)
    surface = overlay._drag_surface
    assert surface.geometry() == overlay.rect()
    assert surface.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert "rgba(0, 0, 0, 0.01)" in surface.styleSheet()
    assert all(
        label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        for labels in overlay._row_labels
        for label in labels
    )
    original_position = overlay.pos()
    drag_distance = QPoint(80, 50)
    press_position = QPoint(surface.width() - 5, surface.height() - 5)
    start_position = surface.mapToGlobal(press_position)

    QCursor.setPos(start_position)
    QTest.qWait(50)
    QTest.mousePress(surface, Qt.MouseButton.LeftButton, pos=press_position)
    QCursor.setPos(start_position + drag_distance)
    QTest.qWait(100)
    QTest.mouseRelease(surface, Qt.MouseButton.LeftButton, pos=press_position)

    actual_distance = overlay.pos() - original_position
    # Windows 的逻辑像素换算会让合成光标产生少量取整误差。
    assert actual_distance.x() >= 20
    assert actual_distance.y() >= 20


def test_overlay_has_no_panel_background_or_shadow(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows([MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75)])
    overlay.show()
    qtbot.waitExposed(overlay)

    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert overlay.graphicsEffect() is None
    image = overlay.grab().toImage()
    # Windows 透明窗口保留极低 alpha 的命中层，空白处仍可拖动。
    for point in (QPoint(2, 2), QPoint(overlay.width() // 2, 5), QPoint(2, overlay.height() // 2)):
        assert image.pixelColor(point).alpha() <= 3
    assert all("#e53935" in label.styleSheet() for label in overlay._row_labels[0])


def test_clicking_a_row_reports_its_symbol(qtbot) -> None:
    clicked_symbols: list[str] = []
    overlay = MiniOverlay(
        lambda: None,
        lambda: None,
        lambda: None,
        clicked_symbols.append,
    )
    qtbot.addWidget(overlay)
    overlay.set_rows(
        [
            MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75),
            MiniOverlayRow("159142", "科创创业ETF", 54.24, 1.261, 2.10),
        ]
    )
    overlay.show()
    qtbot.waitExposed(overlay)
    first_row_height = overlay._row_labels[0][0].height()
    second_row_position = overlay._row_labels[1][0].geometry().center()

    QTest.mouseClick(overlay._drag_surface, Qt.MouseButton.LeftButton, pos=second_row_position)

    assert clicked_symbols == ["159142"]


def test_overlay_shows_fixed_market_breadth_footer(qtbot) -> None:
    clicked_symbols: list[str] = []
    overlay = MiniOverlay(
        lambda: None,
        lambda: None,
        lambda: None,
        clicked_symbols.append,
    )
    qtbot.addWidget(overlay)
    overlay.set_rows(
        [MiniOverlayRow("159952", "创业板ETF广发", 58.13, 2.204, 1.75)],
        MiniOverlayFooter(
            "全A",
            500,
            4650,
            60,
            -2.23,
            turnover_amount=500_000_000_000,
            previous_same_time_amount=300_000_000_000,
            average_change_percent=-1.23,
        ),
    )
    overlay.show()
    qtbot.waitExposed(overlay)

    labels = [label for row in overlay._row_labels for label in row]
    assert [label.text() for label in labels[:7]] == [
        "创业板ETF广发",
        "58.13",
        "2.204",
        "+1.75%",
        "全A",
        "涨500",
        "跌4650",
    ]
    footer_details = overlay._row_labels[-1][3]
    assert "平60" in footer_details.text()
    assert "均跌-1.23%" in footer_details.text()
    assert "-2.23%" not in footer_details.text()
    assert "额5000亿" in footer_details.text()
    assert "较上日+2000亿" in footer_details.text()
    assert footer_details.width() >= footer_details.sizeHint().width()
    footer_name, up_count, down_count, _ = overlay._row_labels[-1]
    assert "#aeb8c5" in footer_name.styleSheet()
    assert "#ff6b70" in up_count.styleSheet()
    assert "#5dcc8a" in down_count.styleSheet()

    first_row_height = overlay._row_labels[0][0].height()
    footer_position = QPoint(20, 6 + first_row_height + 2 + first_row_height // 2)

    QTest.mouseClick(overlay._drag_surface, Qt.MouseButton.LeftButton, pos=footer_position)

    assert clicked_symbols == []


def test_market_limit_counts_share_the_existing_footer_line(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    rows = [MiniOverlayRow("300124", "汇川技术", 74.61, 57.55, 1.57)]
    footer = MiniOverlayFooter(
        "沪深京全A", 3268, 1886, 107, 0.64,
        turnover_amount=1_250_000_000_000,
        previous_same_time_amount=1_166_400_000_000,
        average_change_percent=2.54,
    )
    overlay.set_rows(rows, footer)
    overlay.show()
    qtbot.waitExposed(overlay)
    original_height = overlay.height()
    original_rows = list(overlay._row_labels)

    overlay.set_rows(rows, replace(footer, limit_up_count=68, limit_down_count=9))
    overlay._root_layout.activate()

    name, up, down, details = overlay._row_labels[-1]
    assert overlay.height() == original_height
    assert overlay._row_labels == original_rows
    assert name.width() < overlay._row_labels[0][0].width()
    assert len({label.geometry().center().y() for label in (name, up, down, details)}) == 1
    assert not details.wordWrap()
    assert details.geometry().right() < overlay.width()
    assert "平107" in details.text()
    assert "均涨+2.54%" in details.text()
    assert "+0.64%" not in details.text()
    assert "涨停68" in details.text()
    assert "跌停9" in details.text()
    assert "额1.25万亿" in details.text()
    assert "较上日+836亿" in details.text()
    assert details.text().index("平107") < details.text().index("涨停68") < details.text().index("额1.25万亿")


def test_market_limits_missing_and_interrupted_values_are_explicit(qtbot) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    footer = MiniOverlayFooter("沪深京全A", 3268, 1886, 107, 0.64)
    overlay.set_rows([], footer)
    details = overlay._row_labels[-1][3]
    assert "涨停--" in details.text()
    assert "跌停--" in details.text()
    assert "暂未获取" in details.toolTip()

    overlay.set_rows([], replace(
        footer, limit_up_count=68, limit_down_count=0,
        limit_timestamp=datetime(2026, 11, 10, 10, 28, 6), limit_error="请求超时",
    ))
    assert "涨停68" in details.text()
    assert "跌停0" in details.text()
    assert "*" in details.text()
    assert "行情分钟：2026-11-10 10:28" in details.toolTip()
    assert "请求超时" in details.toolTip()
    assert "最近有效值" in details.toolTip()


def test_footer_tooltip_works_through_the_transparent_drag_surface(qtbot, monkeypatch) -> None:
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows([], MiniOverlayFooter(
        "沪深京全A", 3268, 1886, 107, 0.64,
        limit_up_count=68, limit_down_count=9,
        limit_timestamp=datetime(2026, 11, 10, 10, 28, 6),
    ))
    overlay.show()
    qtbot.waitExposed(overlay)
    details = overlay._row_labels[-1][3]
    assert details.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    displayed = []
    monkeypatch.setattr(QToolTip, "showText", lambda *args: displayed.append(args))
    position = details.geometry().center()
    event = QHelpEvent(QEvent.Type.ToolTip, position, overlay.mapToGlobal(position))

    QApplication.sendEvent(overlay._drag_surface, event)

    assert len(displayed) == 1
    assert "行情分钟：2026-11-10 10:28" in displayed[0][1]
    assert displayed[0][2] is overlay._drag_surface


@pytest.mark.parametrize("average,text,color", [
    (2.54, "均涨+2.54%", "#e53935"),
    (-1.23, "均跌-1.23%", "#31a24c"),
    (0, "均平0.00%", "#b0b0b0"),
    (None, "均涨--", "#b0b0b0"),
])
def test_average_display_uses_its_own_label_and_color_not_index(qtbot, average, text, color):
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows([], MiniOverlayFooter(
        "沪深京全A", 3579, 837, 1165, -9.87,
        average_change_percent=average,
    ))
    overlay.show()
    qtbot.waitExposed(overlay)
    details = overlay._row_labels[-1][3]

    assert text in details.text()
    assert "-9.87%" not in details.text()
    average_span = re.search(r'<span[^>]*style="([^"]*)"[^>]*>[^<]*' + re.escape(text), details.text())
    assert average_span is not None
    assert color in average_span.group(1)
    flat_span = re.search(r'<span[^>]*style="([^"]*)"[^>]*>[^<]*平1165', details.text())
    assert flat_span is not None
    assert "#b0b0b0" in flat_span.group(1)
    assert "算术平均" in details.toolTip()
    assert "东方财富" in details.toolTip()
    assert details.width() >= details.sizeHint().width()


def test_unavailable_average_is_marked_as_retained_in_the_existing_row(qtbot):
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    footer = MiniOverlayFooter(
        "沪深京全A", 3579, 837, 1165, 1.31,
        average_change_percent=2.54, average_stock_count=5580,
        average_timestamp=datetime(2026, 11, 24, 10, 28),
        limit_up_count=42, limit_down_count=2,
        limit_timestamp=datetime(2026, 11, 24, 10, 28),
    )
    overlay.set_rows([], footer)
    details = overlay._row_labels[-1][3]

    overlay.set_rows([], replace(footer, average_error="请求超时"))

    assert overlay._row_labels[-1][3] is details
    assert "均涨+2.54%" in details.text()
    assert "*" in details.text()
    assert "最近有效值" in details.toolTip()
    assert "2026-11-24 10:28" in details.toolTip()
    assert "5580" in details.toolTip()
    assert len(overlay._row_labels) == 1


def test_limit_source_failure_does_not_mark_a_current_average_as_failed(qtbot):
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None)
    qtbot.addWidget(overlay)
    overlay.set_rows([], MiniOverlayFooter(
        "沪深京全A", 3579, 837, 1165, 1.31,
        average_change_percent=2.54, average_stock_count=5580,
        average_timestamp=datetime(2026, 11, 24, 10, 28),
        limit_up_count=42, limit_down_count=2, limit_error="封板源超时",
    ))
    details = overlay._row_labels[-1][3]

    assert "均涨+2.54%*" not in details.text()
    assert "均涨+2.54%" in details.text()
    assert "5580" in details.toolTip()


def test_display_menu_changes_all_rows_and_keeps_quote_clicks(qtbot):
    opened = []
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None, opened.append)
    qtbot.addWidget(overlay)
    rows = [
        MiniOverlayRow("300394", "天孚通信", 55.0, 155.24, 1.46),
        MiniOverlayRow("588170", "科创半导体ETF华夏", 46.76, 0.788, 1.42),
    ]
    overlay.set_rows(rows)
    overlay.show()
    qtbot.waitExposed(overlay)
    assert set(overlay._display_checks) == OVERLAY_FIELDS
    assert overlay.hidden_fields() == frozenset({"code"})

    QTest.mouseClick(overlay._display_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(overlay._display_menu.isVisible)
    with qtbot.waitSignal(overlay.hidden_fields_changed) as change:
        QTest.mouseClick(overlay._display_checks["rsi"], Qt.MouseButton.LeftButton)
    assert change.args == [frozenset({"code", "rsi"})]
    assert overlay._display_menu.isVisible()
    assert all(rsi.isHidden() for _, rsi, _, _ in overlay._row_labels)
    overlay._display_menu.hide()

    overlay.set_hidden_fields({"name", "trend", "rsi"})
    for row, (identity, _, _, _) in zip(rows, overlay._row_labels, strict=True):
        assert identity.text() == row.symbol
    overlay.set_hidden_fields({"name", "code", "trend", "rsi"})
    first_price = overlay._row_labels[0][2]
    QTest.mouseClick(overlay._drag_surface, Qt.MouseButton.LeftButton, pos=first_price.geometry().center())
    assert opened == [rows[0].symbol]


def test_hidden_overlay_sections_stay_collapsed_on_market_updates(qtbot):
    overlay = MiniOverlay(lambda: None, lambda: None, lambda: None, hidden_fields=OVERLAY_FIELDS)
    qtbot.addWidget(overlay)
    overlay.show()
    qtbot.waitExposed(overlay)
    collapsed_height = overlay.height()
    rows = [MiniOverlayRow("300394", "天孚通信", 55.0, 155.24, 1.46)]
    footer = MiniOverlayFooter("沪深京全A", 1250, 2946, 192, 0.64, limit_up_count=42, limit_down_count=4)

    overlay.set_rows(rows, footer)
    overlay.set_convertible_rsi(None)
    overlay.set_speed_ranking(None)

    assert overlay._display_button.isVisible()
    assert overlay._title_label.isHidden() and overlay._sort_button.isHidden()
    assert overlay._speed_line.isHidden() and overlay._convertible_rsi_line.isHidden()
    assert not overlay._row_labels and overlay._header_divider.isHidden()
    assert overlay.height() == collapsed_height

    overlay.set_hidden_fields(OVERLAY_FIELDS - {"decliners", "limit_down", "tzero"})
    market, advancers, decliners, details = overlay._row_labels[0]
    assert market.isHidden() and advancers.isHidden()
    assert decliners.isVisible() and decliners.text() == "跌2946"
    assert details.isVisible() and "跌停4" in details.text() and "涨停42" not in details.text()
    assert overlay._convertible_rsi_line.isVisible()
    assert overlay.height() > collapsed_height

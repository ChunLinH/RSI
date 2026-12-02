from dataclasses import dataclass
from datetime import datetime, time as clock_time
from math import isfinite

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QHelpEvent,
    QIcon,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QComboBox, QToolButton, QToolTip, QWidget

from rsi_monitor.indicators.series import (
    calculate_kdj_series,
    calculate_macd_series,
    calculate_rsi_series,
    calculate_sma_series,
)
from rsi_monitor.indicators.nine_turn import calculate_chart_nine_turn_series
from rsi_monitor.market_data.base import ChartSeries, MarketBar, MarketQuote
from rsi_monitor.market_data.chart_periods import (
    CHART_PERIOD_LABELS,
    CHART_PERIODS,
)
from rsi_monitor.ui.chart_calculations import ChartCalculations, intraday_time_ratio


@dataclass(frozen=True)
class MarketChartData:
    symbol: str
    name: str
    price: float | None
    rsi: float | None
    change_percent: float | None
    timestamp: datetime | None
    period: str
    series: ChartSeries | None = None
    loading: bool = False
    error: str = ""
    show_call_auction: bool = True
    opening_auction_bars: tuple[MarketBar, ...] = ()
    quote: MarketQuote | None = None


@dataclass(frozen=True)
class _SectorInfo:
    industry: str | None
    linkage: str | None
    tooltip: str
    loading: bool
    change_percent: float | None


class IntradayChartPanel(QWidget):
    """支持分时、K 线、成交量和技术指标的置顶行情图表。"""

    _AUCTION_WIDTH_RATIO = 0.08
    _CLICK_PERIODS = ("intraday", "five_day", "day", "week", "month")
    _INDICATORS = ("rsi", "macd", "kdj")
    _MAIN_CARD_WIDTH = 720.0
    _EXPANDED_WIDTH = 960
    _COMPACT_WIDTH = 720
    _WINDOW_HEIGHT = 560
    # K 线缩放始终按当前可视柱数铺满图框。
    _BAR_BODY_RATIO = 0.8
    # Deep zoom keeps candles slender; extra vertical room carries the detail.
    _BAR_BODY_MAX = 10.0
    _QUICK_PERIODS = (
        ("intraday", "分时"),
        ("five_day", "五日"),
        ("5min", "5分"),
        ("15min", "15分"),
        ("day", "日K"),
        ("week", "周K"),
        ("month", "月K"),
    )

    period_step_requested = Signal(int)
    period_selected = Signal(str)
    history_requested = Signal(str)
    indicator_changed = Signal(str)
    quote_panel_collapsed_changed = Signal(bool)
    adjustment_selected = Signal(str)
    refresh_requested = Signal()

    def __init__(
        self, indicator: str = "rsi", quote_panel_collapsed: bool = False
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setWindowTitle("RSI 行情图表")
        self.resize(
            self._COMPACT_WIDTH if quote_panel_collapsed else self._EXPANDED_WIDTH,
            self._WINDOW_HEIGHT,
        )
        self.setMinimumSize(self._COMPACT_WIDTH, self._WINDOW_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._data: MarketChartData | None = None
        self._sector_info: _SectorInfo | None = None
        self._sector_info_rect = QRectF()
        self._header_quote_rect = QRectF()
        self._header_time_rect = QRectF()
        self._mouse_position: QPointF | None = None
        self._zoom_ranges: dict[str, tuple[int, int, int]] = {}
        self._pan_start_position: QPointF | None = None
        self._pan_last_position: QPointF | None = None
        self._pan_start_range: tuple[int, int, int] | None = None
        self._is_panning = False
        self._history_request_period: str | None = None
        self._history_exhausted_periods: set[str] = set()
        self._period_tab_rects: dict[str, QRectF] = {}
        self._indicator_button_rects: dict[str, QRectF] = {}
        self._refresh_rect = QRectF()
        self._price_spread_rect = QRectF()
        self._price_spread_lines: tuple[str, ...] = ()
        self._latest_comparison_rect = QRectF()
        self._click_press_position: QPointF | None = None
        self._click_press_region: str | None = None
        self._click_press_button = Qt.MouseButton.NoButton
        self._quote_panel_collapsed = quote_panel_collapsed
        self._adjustment = "qfq"
        self._close_rect = QRectF()
        self._auto_hide_on_focus_loss = True
        self._outside_click_hide_pending = False
        self._focus_loss_timer = QTimer(self)
        self._focus_loss_timer.setSingleShot(True)
        self._focus_loss_timer.setInterval(80)
        self._focus_loss_timer.timeout.connect(self._hide_if_inactive)
        self._indicator_selector = QComboBox(self)
        self._indicator_selector.addItem("RSI", "rsi")
        self._indicator_selector.addItem("MACD", "macd")
        self._indicator_selector.addItem("KDJ", "kdj")
        self._indicator_selector.currentIndexChanged.connect(self._emit_indicator_changed)
        self._period_selector = QComboBox(self)
        for period in CHART_PERIODS:
            self._period_selector.addItem(CHART_PERIOD_LABELS[period], period)
        self._period_selector.currentIndexChanged.connect(self._emit_period_selected)
        self._adjustment_selector = QComboBox(self)
        self._adjustment_selector.addItem("前复权", "qfq")
        self._adjustment_selector.addItem("后复权", "hfq")
        self._adjustment_selector.setToolTip(
            "前复权以最新价格为基准；后复权可查看长期涨跌幅。\n"
            "后复权价格随图表刷新（约15秒）；顶部实时报价和五档为实际成交价。"
        )
        self._adjustment_selector.setStyleSheet(
            "QComboBox { border: 1px solid #dce2e7; border-radius: 5px;"
            " padding: 2px 5px; background: #eef1f4; color: #4e565f; }"
            "QComboBox:hover { border-color: #9aadb9; }"
        )
        self._adjustment_selector.currentIndexChanged.connect(
            self._emit_adjustment_selected
        )
        self._adjustment_selector.hide()
        self._quote_panel_toggle = QToolButton(self)
        self._quote_panel_toggle.setAutoRaise(True)
        self._quote_panel_icons = {
            collapsed: self._quote_panel_icon(collapsed) for collapsed in (False, True)
        }
        self._quote_panel_toggle.setIconSize(QSize(20, 20))
        self._quote_panel_toggle.clicked.connect(self._toggle_quote_panel)
        self._quote_panel_toggle.setStyleSheet(
            "QToolButton { border: none; color: #737b84; font-size: 16px; }"
            "QToolButton:hover { background: #eef1f4; border-radius: 5px; }"
        )
        self._indicator_selector.setStyleSheet(
            "QComboBox { border: 1px solid #d9dde2; border-radius: 7px;"
            " padding: 2px 8px; background: #ffffff; }"
        )
        self._event_filter_installed = False
        self.set_indicator(indicator)
        self._update_quote_panel_toggle()

    @property
    def indicator(self) -> str:
        return str(self._indicator_selector.currentData())

    def set_indicator(self, indicator: str) -> None:
        index = self._indicator_selector.findData(indicator)
        if index < 0:
            raise ValueError(f"不支持的图表指标：{indicator}")
        self._indicator_selector.blockSignals(True)
        self._indicator_selector.setCurrentIndex(index)
        self._indicator_selector.blockSignals(False)
        self.update()

    def set_auto_hide_on_focus_loss(self, enabled: bool) -> None:
        self._auto_hide_on_focus_loss = enabled
        if not enabled:
            self._focus_loss_timer.stop()

    @property
    def adjustment(self) -> str:
        return self._adjustment

    def set_adjustment(self, adjustment: str) -> None:
        index = self._adjustment_selector.findData(adjustment)
        if index < 0:
            raise ValueError(f"不支持的复权方式：{adjustment}")
        self._adjustment_selector.blockSignals(True)
        self._adjustment_selector.setCurrentIndex(index)
        self._adjustment_selector.blockSignals(False)
        if self._adjustment == adjustment:
            return
        self._adjustment = adjustment
        for period in ("day", "week", "month", "year"):
            self._zoom_ranges.pop(period, None)
        self._mouse_position = None
        self._pan_start_position = None
        self._pan_start_range = None
        self._is_panning = False
        self._history_request_period = None
        self._history_exhausted_periods.clear()
        self._price_spread_rect = QRectF()
        self._price_spread_lines = ()
        self._latest_comparison_rect = QRectF()
        self._clear_click_press()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def set_data(self, data: MarketChartData) -> None:
        previous_data = self._data
        symbol_changed = previous_data is None or previous_data.symbol != data.symbol
        period_changed = previous_data is None or previous_data.period != data.period
        changed_chart = symbol_changed or period_changed
        if data.series is not None and data.period in {"day", "week", "month", "year"}:
            self.set_adjustment(data.series.adjustment)
        self._data = data
        self._price_spread_rect = QRectF()
        self._price_spread_lines = ()
        self._latest_comparison_rect = QRectF()
        if changed_chart:
            if symbol_changed:
                # A range belongs to one symbol; never show a new security at
                # the old security's historical offset.
                self._zoom_ranges.clear()
                self._sector_info = None
                self._sector_info_rect = QRectF()
            elif period_changed:
                # Preserve ranges for other periods of the same symbol, but
                # let the newly selected period start at its latest data.
                self._zoom_ranges.pop(data.period, None)
            self._pan_start_position = None
            self._pan_start_range = None
            self._is_panning = False
            self._history_request_period = None
            self._history_exhausted_periods.clear()
        index = self._period_selector.findData(data.period)
        if index >= 0 and index != self._period_selector.currentIndex():
            self._period_selector.blockSignals(True)
            self._period_selector.setCurrentIndex(index)
            self._period_selector.blockSignals(False)
        self._update_quote_panel_toggle()
        self._adjustment_selector.setVisible(
            data.period in {"day", "week", "month", "year"}
        )
        self.update()

    def set_sector_info(
        self,
        symbol: str,
        industry: str | None = None,
        linkage: str | None = None,
        tooltip: str = "",
        *,
        loading: bool = False,
        change_percent: float | None = None,
    ) -> None:
        """Update the current security's industry and intraday sector linkage."""
        if self._data is None or self._data.symbol != symbol:
            return
        info = _SectorInfo(industry, linkage, tooltip, loading, change_percent)
        if self._sector_info != info:
            self._sector_info = info
            self.update()

    def prepend_history(
        self, period: str, added_count: int, exhausted: bool = False
    ) -> None:
        """将已加载的历史柱接到左侧，并保持拖动窗口的柱数。"""
        stored = self._zoom_ranges.get(period)
        if added_count > 0 and stored is not None:
            start, end, total_bars = stored
            visible_count = max(end - start, 1)
            new_total = total_bars + added_count
            # Inserting data changes indexes, not the dates under the cursor.
            new_start = start + added_count
            new_start = max(0, min(new_start, new_total - visible_count))
            self._zoom_ranges[period] = (
                new_start,
                new_start + min(visible_count, new_total),
                new_total,
            )
            if self._pan_start_position is not None and self._pan_start_range is not None:
                # Rebase at the latest pointer position so loading a page does
                # not end the gesture or replay movement beyond the old edge.
                position = self._pan_last_position if self._is_panning else None
                self._pan_start_position = QPointF(
                    position if position is not None else self._pan_start_position
                )
                self._pan_start_range = self._zoom_ranges[period]
        if self._history_request_period == period:
            self._history_request_period = None
        if exhausted:
            self._history_exhausted_periods.add(period)
        if not self._is_panning:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def history_request_finished(self, period: str, exhausted: bool = False) -> None:
        """结束一次历史请求，即使数据源没有更多数据。"""
        if self._history_request_period == period:
            self._history_request_period = None
        if exhausted:
            self._history_exhausted_periods.add(period)

    @property
    def quote_panel_collapsed(self) -> bool:
        return self._quote_panel_collapsed

    def set_quote_panel_collapsed(self, collapsed: bool) -> None:
        if self._quote_panel_collapsed == collapsed:
            return
        self._quote_panel_collapsed = collapsed
        self.resize(
            self._COMPACT_WIDTH if collapsed else self._EXPANDED_WIDTH,
            self._WINDOW_HEIGHT,
        )
        self._update_quote_panel_toggle()
        self.quote_panel_collapsed_changed.emit(collapsed)
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._period_selector.hide()
        self._indicator_selector.setGeometry(
            int(self._MAIN_CARD_WIDTH - 104), self.height() - 30, 92, 24
        )
        self._adjustment_selector.setGeometry(
            int(self._MAIN_CARD_WIDTH - 132), 59, 86, 25
        )
        self._update_quote_panel_toggle()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        application = QApplication.instance()
        if application is not None and not self._event_filter_installed:
            application.installEventFilter(self)
            self._event_filter_installed = True

    def hideEvent(self, event) -> None:
        self._focus_loss_timer.stop()
        self._outside_click_hide_pending = False
        application = QApplication.instance()
        if application is not None and self._event_filter_installed:
            application.removeEventFilter(self)
            self._event_filter_installed = False
        super().hideEvent(event)

    def _calculations_for(self, bars: tuple[MarketBar, ...]) -> ChartCalculations:
        calculations = getattr(self, "_calculations", None)
        if calculations is None or calculations.bars is not bars:
            calculations = self._calculations = ChartCalculations(bars)
        return calculations

    def paintEvent(self, event) -> None:
        self._price_spread_rect = QRectF()
        self._price_spread_lines = ()
        self._latest_comparison_rect = QRectF()
        self._sector_info_rect = QRectF()
        self._header_quote_rect = QRectF()
        self._header_time_rect = QRectF()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#f1f3f6"))
        self._draw_window_cards(painter)
        self._close_rect = QRectF(self.width() - 31, 8, 22, 22)
        painter.setPen(QPen(QColor("#7a8189"), 1.3))
        painter.drawText(self._close_rect, Qt.AlignmentFlag.AlignCenter, "×")

        if self._data is None:
            painter.drawText(
                QRectF(0, 0, self._MAIN_CARD_WIDTH, self.height()),
                Qt.AlignmentFlag.AlignCenter,
                "暂无行情数据",
            )
            return

        self._draw_header(painter, self._data)
        self._draw_toolbar(painter, self._data)
        main_rect, volume_rect, indicator_rect = self._chart_rectangles()
        self._draw_quote_panel(painter, self._data, main_rect, indicator_rect)
        series = self._data.series
        all_bars = (
            self._visible_bars(
                series,
                self._data.show_call_auction,
                self._data.opening_auction_bars,
                len(series.bars),
            )
            if series is not None
            else ()
        )
        if series is not None and series.period not in {"intraday", "five_day"}:
            visible_start, visible_end = self._visible_range(
                series.period, len(all_bars)
            )
        else:
            visible_start, visible_end = 0, len(all_bars)
        bars = all_bars[visible_start:visible_end]
        if series is None or not bars:
            self._draw_empty_state(painter, main_rect, self._data)
            self._draw_grid(painter, volume_rect, horizontal=2, vertical=6)
            self._draw_grid(painter, indicator_rect, horizontal=3, vertical=6)
        else:
            x_positions = self._bar_x_positions(main_rect, bars, series.period)
            minimum, maximum = self._price_range(
                bars,
                series,
                all_bars=all_bars,
                visible_start=visible_start,
                moving_averages=(
                    self._calculations_for(all_bars).moving_averages
                    if series.period in {"day", "week", "month"} else None
                ),
            )
            self._draw_price_chart(
                painter,
                main_rect,
                bars,
                all_bars,
                visible_start,
                series,
                x_positions,
                minimum,
                maximum,
            )
            display_index = self._display_bar_index(main_rect, x_positions)
            self._draw_volume(
                painter,
                volume_rect,
                bars,
                series,
                x_positions,
                display_index,
            )
            self._draw_indicator(
                painter,
                indicator_rect,
                bars,
                all_bars,
                visible_start,
                x_positions,
            )
            if series.period == "intraday" and any(
                bar.timestamp.time() < clock_time(9, 30) for bar in bars
            ):
                separator_x = (
                    main_rect.left()
                    + main_rect.width() * self._AUCTION_WIDTH_RATIO
                )
                painter.setPen(QPen(QColor("#aeb4bc"), 1, Qt.PenStyle.DashLine))
                painter.drawLine(
                    QPointF(separator_x, main_rect.top()),
                    QPointF(separator_x, volume_rect.bottom()),
                )
                painter.setPen(QColor("#666666"))
                painter.drawText(main_rect.left() + 5, main_rect.top() + 35, "竞价")
            self._draw_hover(
                painter,
                main_rect,
                indicator_rect,
                bars,
                all_bars,
                visible_start,
                series,
                x_positions,
                minimum,
                maximum,
            )
        self._draw_footer(painter, self._data)

    def _draw_header(self, painter: QPainter, data: MarketChartData) -> None:
        painter.save()
        title_font = painter.font()
        title_font.setPointSizeF(title_font.pointSizeF() + 3)
        title_font.setBold(True)
        info_font = painter.font()
        info_font.setPointSizeF(max(info_font.pointSizeF(), 8))
        info_font.setBold(False)
        info_metrics = QFontMetrics(info_font, self)
        title_metrics = QFontMetrics(title_font, self)
        price_text = "--" if data.price is None else f"{data.price:.3f}"
        change_text = "--" if data.change_percent is None else f"{data.change_percent:+.2f}%"
        time_text = (
            "--"
            if data.timestamp is None
            else data.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        )
        change_color = (
            QColor("#d6575f")
            if (data.change_percent or 0) >= 0
            else QColor("#2f956d")
        )
        price_change = ""
        if data.quote is not None:
            price_change_value = data.quote.price_change
            if price_change_value is None and data.quote.previous_close is not None:
                price_change_value = data.quote.price - data.quote.previous_close
            price_change = f" {self._signed(price_change_value)}"
        quote_text = f"{price_text}{price_change}  {change_text}"
        quote_label_width = info_metrics.horizontalAdvance("最新") + 6
        quote_width = quote_label_width + info_metrics.horizontalAdvance(quote_text)
        time_width = max(
            info_metrics.horizontalAdvance(time_text),
            info_metrics.horizontalAdvance("0000-00-00 00:00:00"),
        )
        time_right = self._MAIN_CARD_WIDTH - 60
        self._header_time_rect = QRectF(time_right - time_width, 4, time_width, 22)

        title_left, title_gap = 12, 14
        sector_gap = 12
        sector_width = 122 if self._sector_info is not None else 0
        title_width = int(self._header_time_rect.left() - quote_width - title_left - title_gap
                          - sector_width - sector_gap * (2 if sector_width else 1))
        symbol = f" ({data.symbol})"
        name = title_metrics.elidedText(
            data.name, Qt.TextElideMode.ElideRight,
            max(0, title_width - title_metrics.horizontalAdvance(symbol)),
        )
        title = f"{name}{symbol}" if name else f"({data.symbol})"
        painter.setFont(title_font)
        painter.setPen(QColor("#252a30"))
        painter.drawText(title_left, 30, title)
        quote_left = title_left + title_metrics.horizontalAdvance(title) + title_gap
        self._header_quote_rect = QRectF(quote_left, 14, quote_width, 22)
        painter.setFont(info_font)
        painter.setPen(QColor("#8a9098"))
        painter.drawText(quote_left, 30, "最新")
        painter.setPen(change_color)
        painter.drawText(quote_left + quote_label_width, 30, quote_text)
        painter.setPen(QColor("#646b73"))
        painter.drawText(
            self._header_time_rect,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            time_text,
        )
        self._refresh_rect = QRectF(self._MAIN_CARD_WIDTH - 58, 12, 24, 26)
        painter.setPen(QColor("#7c848c"))
        painter.drawText(self._refresh_rect, Qt.AlignmentFlag.AlignCenter, "⟳")
        sector_left = self._header_quote_rect.right() + sector_gap
        sector_right = self._header_time_rect.left() - sector_gap
        self._draw_sector_info(painter, QRectF(sector_left, 5, sector_right - sector_left, 38))
        cache_status = self._cache_status_text(data)
        if cache_status:
            status_font = painter.font()
            status_font.setPointSizeF(max(status_font.pointSizeF() - 1, 8))
            painter.setFont(status_font)
            painter.setPen(QColor("#ad6800"))
            status_rect = (
                QRectF(title_left, 33, sector_left - sector_gap - title_left, 17)
                if not self._sector_info_rect.isEmpty()
                else QRectF(self._MAIN_CARD_WIDTH - 390, 33, 320, 17)
            )
            painter.drawText(
                status_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(
                    cache_status, Qt.TextElideMode.ElideRight, int(status_rect.width()),
                ),
            )
        painter.restore()

    @staticmethod
    def _cache_status_text(data: MarketChartData) -> str:
        series = data.series
        if series is None or not series.is_stale:
            return ""
        if series.period in {"intraday", "five_day"} and series.bars:
            cached_at = series.bars[-1].timestamp.strftime("%m-%d %H:%M")
            return f"分时暂不可用 · 缓存至 {cached_at}"
        return "缓存"

    def _draw_window_cards(self, painter: QPainter) -> None:
        self._draw_card(
            painter,
            QRectF(0.5, 0.5, self._MAIN_CARD_WIDTH - 1, self.height() - 1),
        )
        if self._quote_panel_visible():
            self._draw_card(painter, self._overview_rect())
            self._draw_card(painter, self._order_book_rect())

    @staticmethod
    def _draw_card(painter: QPainter, rect: QRectF) -> None:
        path = QPainterPath()
        path.addRoundedRect(rect, 9, 9)
        painter.fillPath(path, QColor("#ffffff"))
        painter.setPen(QPen(QColor("#dfe3e8"), 1))
        painter.drawPath(path)

    def _draw_toolbar(self, painter: QPainter, data: MarketChartData) -> None:
        painter.setPen(QPen(QColor("#e3e6ea"), 1))
        painter.drawLine(QPointF(1, 52), QPointF(self._MAIN_CARD_WIDTH - 1, 52))
        painter.drawLine(QPointF(1, 90), QPointF(self._MAIN_CARD_WIDTH - 1, 90))
        self._period_tab_rects.clear()
        self._indicator_button_rects.clear()
        font = painter.font()
        font.setPointSizeF(max(font.pointSizeF(), 9))
        painter.setFont(font)
        x = 10.0
        for period, label in self._QUICK_PERIODS:
            width = painter.fontMetrics().horizontalAdvance(label) + 18
            rect = QRectF(x, 59, width, 25)
            self._period_tab_rects[period] = rect
            active = data.period == period
            painter.setPen(QColor("#52758c") if active else QColor("#59616a"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
            if active:
                painter.setPen(QPen(QColor("#52758c"), 2))
                painter.drawLine(
                    QPointF(rect.left() + 8, rect.bottom() + 3),
                    QPointF(rect.right() - 8, rect.bottom() + 3),
                )
            x = rect.right() + 4
        x += 12
        volume_rect = QRectF(x, 59, 70, 25)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#e9edf1"))
        painter.drawRoundedRect(volume_rect, 5, 5)
        painter.setPen(QColor("#59616a"))
        painter.drawText(volume_rect, Qt.AlignmentFlag.AlignCenter, "▥ 成交量")
        x = volume_rect.right() + 7
        for indicator, label in (("rsi", "RSI"), ("macd", "MACD")):
            rect = QRectF(x, 59, 49 if indicator == "rsi" else 60, 25)
            self._indicator_button_rects[indicator] = rect
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor("#dfe6eb")
                if self.indicator == indicator
                else QColor("#eef1f4")
            )
            painter.drawRoundedRect(rect, 5, 5)
            painter.setPen(QColor("#4e565f"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
            x = rect.right() + 7

    def _price_axis_font(self) -> QFont:
        font = QFont(self.font())
        font.setPointSizeF(max(font.pointSizeF(), 9))
        return font

    def _chart_rectangles(self) -> tuple[QRectF, QRectF, QRectF]:
        left = 48.0
        right_margin = 52.0 if self._data and self._data.period == "intraday" else 16.0
        series = self._data.series if self._data is not None else None
        if series is not None and series.bars:
            # Use cached full-series bounds so dragging does not rescan history
            # or move the plot's left edge as different prices enter view.
            minimum, maximum = self._calculations_for(series.bars).price_bounds
            previous_close = series.previous_close
            metrics = QFontMetrics(self._price_axis_font(), self)
            if series.period == "intraday" and previous_close is not None and previous_close > 0:
                deviation = max(abs(maximum - previous_close), abs(minimum - previous_close))
                minimum, maximum = previous_close - deviation, previous_close + deviation
                percent = deviation / previous_close * 100
                right_margin = max(right_margin, max(
                    metrics.horizontalAdvance(f"{value:+.2f}%") for value in (-percent, percent)
                ) + 10)
            else:
                if previous_close is not None:
                    minimum, maximum = min(minimum, previous_close), max(maximum, previous_close)
                padding = max((maximum - minimum) * 0.08, maximum * 0.001)
                minimum, maximum = minimum - padding, maximum + padding
            if series.period != "five_day":
                left = max(left, max(
                    metrics.horizontalAdvance(f"{value:.3f}") for value in (minimum, maximum)
                ) + 12)
        right = self._MAIN_CARD_WIDTH - right_margin
        main_top = 94.0
        footer_top = self.height() - 34.0
        available_height = footer_top - main_top - 10
        main_share, volume_share = 0.56, 0.16
        if series is not None and series.period in {"day", "week", "month", "year"}:
            visible_start, visible_end = self._visible_range(series.period, len(series.bars))
            visible_count = visible_end - visible_start
            if visible_count <= 24:
                # Keep the 20-bar view, but give its price action more vertical
                # room while preserving usable volume and indicator panes.
                main_share, volume_share = 0.66, 0.14
            elif visible_count <= 48:
                main_share, volume_share = 0.62, 0.15
        main_height = available_height * main_share
        volume_height = available_height * volume_share
        indicator_height = available_height - main_height - volume_height - 10
        main = QRectF(left, main_top, right - left, main_height)
        volume = QRectF(left, main.bottom() + 5, right - left, volume_height)
        indicator = QRectF(left, volume.bottom() + 5, right - left, indicator_height)
        return main, volume, indicator

    def _quote_panel_visible(self) -> bool:
        return not self._quote_panel_collapsed

    def _overview_rect(self) -> QRectF:
        return QRectF(
            self._MAIN_CARD_WIDTH + 8,
            0.5,
            self.width() - self._MAIN_CARD_WIDTH - 8.5,
            240,
        )

    def _order_book_rect(self) -> QRectF:
        return QRectF(
            self._MAIN_CARD_WIDTH + 8,
            248,
            self.width() - self._MAIN_CARD_WIDTH - 8.5,
            self.height() - 248.5,
        )

    def _update_quote_panel_toggle(self) -> None:
        self._quote_panel_toggle.setVisible(self._data is not None)
        self._quote_panel_toggle.setIcon(self._quote_panel_icons[self._quote_panel_collapsed])
        action = "展开右侧行情详情" if self._quote_panel_collapsed else "收起右侧行情详情"
        self._quote_panel_toggle.setToolTip(action)
        self._quote_panel_toggle.setAccessibleName(action)
        self._quote_panel_toggle.setGeometry(
            int(self._MAIN_CARD_WIDTH - 40), 58, 28, 27
        )

    @staticmethod
    def _quote_panel_icon(collapsed: bool) -> QIcon:
        pixmap = QPixmap(40, 40)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(QRectF(13, 4, 4, 12), QColor("#e0e7ec"))
        painter.setPen(QPen(QColor("#657582"), 1.4))
        painter.drawRoundedRect(QRectF(2, 3, 16, 14), 2, 2)
        painter.drawLine(QPointF(13, 3), QPointF(13, 17))
        path = QPainterPath()
        path.moveTo(9 if collapsed else 6, 7)
        path.lineTo(6 if collapsed else 9, 10)
        path.lineTo(9 if collapsed else 6, 13)
        painter.drawPath(path)
        painter.end()
        return QIcon(pixmap)

    def _toggle_quote_panel(self, _checked: bool = False) -> None:
        self.set_quote_panel_collapsed(not self._quote_panel_collapsed)

    def _draw_quote_panel(
        self,
        painter: QPainter,
        data: MarketChartData,
        main_chart: QRectF,
        indicator_chart: QRectF,
    ) -> None:
        if not self._quote_panel_visible():
            return
        selection = self._overview_bar_selection(data, main_chart)
        quote = data.quote
        overview = self._overview_rect()
        order_book = self._order_book_rect()
        painter.save()
        title_font = painter.font()
        title_font.setPointSizeF(title_font.pointSizeF() + 2)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#30353b"))
        overview_title = (
            "ETF概览" if "ETF" in data.name.upper() else "行情概览"
        )
        if selection is not None:
            overview_title = f"{CHART_PERIOD_LABELS[data.period]}详情"
        painter.drawText(overview.left() + 12, overview.top() + 29, overview_title)
        painter.drawText(
            order_book.left() + 12,
            order_book.top() + 29,
            "五档买卖",
        )
        column_font = painter.font()
        column_font.setPointSizeF(max(8.0, title_font.pointSizeF() - 2))
        column_font.setBold(False)
        painter.setFont(column_font)
        painter.setPen(QColor("#777e86"))
        if selection is not None:
            painter.drawText(
                overview.left() + 12,
                overview.top() + 44,
                selection[0].timestamp.strftime("%Y-%m-%d"),
            )
        painter.drawText(
            order_book.left() + 12,
            order_book.top() + 44,
            self._order_book_status(quote),
        )
        painter.drawText(
            QRectF(order_book.right() - 92, order_book.top() + 12, 80, 24),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "金额",
        )
        painter.setPen(QPen(QColor("#e3e6ea"), 1))
        painter.drawLine(
            QPointF(overview.left() + 1, overview.top() + 48),
            QPointF(overview.right() - 1, overview.top() + 48),
        )
        painter.drawLine(
            QPointF(order_book.left() + 1, order_book.top() + 48),
            QPointF(order_book.right() - 1, order_book.top() + 48),
        )
        painter.restore()

        if quote is None and selection is None:
            painter.setPen(QColor("#979da5"))
            painter.drawText(overview, Qt.AlignmentFlag.AlignCenter, "暂无行情概览")
        rows = (
            self._historical_overview_rows(
                data.period, *selection,
                adjustment=data.series.adjustment if data.series is not None else "qfq",
            )
            if selection is not None
            else (
                ("今开", self._price(quote.open_price), "昨收", self._price(quote.previous_close)),
                ("最高", self._price(quote.high_price), "最低", self._price(quote.low_price)),
                ("成交量", self._hands(quote.cumulative_volume), "成交额", self._amount(quote.cumulative_amount)),
                ("换手率", self._percent(quote.turnover_rate), "振幅", self._percent(quote.amplitude)),
                ("市值", self._market_cap(quote.total_market_cap), "PE", self._number(quote.pe_ratio)),
            ) if quote is not None else ()
        )
        row_y = overview.top() + 71
        for left_label, left_value, right_label, right_value in rows:
            self._draw_overview_row(
                painter,
                overview,
                row_y,
                left_label,
                left_value,
                right_label,
                right_value,
            )
            row_y += 28 if selection is not None else 34

        asks = tuple(
            (level, quote.ask_levels[level - 1] if quote and len(quote.ask_levels) >= level else (0.0, 0.0))
            for level in range(5, 0, -1)
        )
        bids = tuple(
            (level, quote.bid_levels[level - 1] if quote and len(quote.bid_levels) >= level else (0.0, 0.0))
            for level in range(1, 6)
        )
        levels = (*asks, *bids)
        maximum_amount = max(
            self._order_amount(price, volume) for _, (price, volume) in levels
        )
        row_height = 25.5
        row_y = order_book.top() + 67
        for side, side_levels in (("卖", asks), ("买", bids)):
            for level, (price, volume) in side_levels:
                self._draw_order_book_row(
                    painter,
                    order_book,
                    row_y,
                    side,
                    level,
                    price,
                    volume,
                    maximum_amount,
                )
                row_y += row_height

    def _draw_sector_info(self, painter: QPainter, bounds: QRectF) -> None:
        info = self._sector_info
        if info is None or bounds.width() < 70:
            return
        self._sector_info_rect = bounds
        painter.save()
        font = painter.font()
        font.setPointSizeF(8.0)
        font.setBold(False)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        label_width = max(metrics.horizontalAdvance("行业"), metrics.horizontalAdvance("联动")) + 5
        for index, (label, value) in enumerate((
            ("行业", info.industry or ("查询中" if info.loading else "—")),
            ("联动", info.linkage or ("查询中" if info.loading else "暂无明显")),
        )):
            row_height = bounds.height() / 2
            rect = QRectF(bounds.left(), bounds.top() + index * row_height, bounds.width(), row_height)
            painter.setPen(QColor("#858e96"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
            value_rect = rect.adjusted(label_width, 0, 0, 0)
            change = info.change_percent if index == 1 and info.linkage else None
            if change is not None and isfinite(change):
                change_text = f"{change:+.2f}%"
                change_width = metrics.horizontalAdvance(change_text) + 5
                if metrics.horizontalAdvance(value[:2] + "…") + change_width <= value_rect.width():
                    change_rect = QRectF(value_rect.right() - change_width, rect.top(), change_width, rect.height())
                    painter.setPen(QColor("#d6575f" if change > 0 else "#2f956d" if change < 0 else "#858e96"))
                    painter.drawText(change_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, change_text)
                    value_rect.adjust(0, 0, -change_width, 0)
            painter.setPen(QColor("#526c80"))
            display = metrics.elidedText(value, Qt.TextElideMode.ElideRight, int(value_rect.width()))
            painter.drawText(value_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, display)
        painter.restore()

    @staticmethod
    def _order_book_status(quote: MarketQuote | None) -> str:
        if quote is None:
            return "等待盘口数据"
        if quote.is_stale:
            return f"缓存 · {quote.timestamp:%m-%d %H:%M:%S}"
        if quote.is_trading:
            status = "实时"
        else:
            status = "盘后" if quote.timestamp.time() >= clock_time(15) else "休市"
        return f"{status} · {quote.timestamp:%H:%M:%S}"

    def _overview_bar_selection(
        self, data: MarketChartData, main_chart: QRectF
    ) -> tuple[MarketBar, float | None] | None:
        series = data.series
        if (
            series is None
            or series.period not in {"day", "week", "month"}
            or not series.bars
            or self._mouse_position is None
            or not main_chart.contains(self._mouse_position)
        ):
            return None
        start, end = self._visible_range(series.period, len(series.bars))
        bars = series.bars[start:end]
        positions = self._bar_x_positions(main_chart, bars, series.period)
        index = start + self._display_bar_index(main_chart, positions)
        previous_close = series.bars[index - 1].close if index > 0 else None
        return series.bars[index], previous_close

    def _comparison_bar_selection(
        self, data: MarketChartData, main_chart: QRectF
    ) -> MarketBar | None:
        series = data.series
        if data.period != "day" or series is None or series.period != "day":
            return None
        if self._mouse_position is not None and any(
            rect.contains(self._mouse_position)
            for rect in (self._price_spread_rect, self._latest_comparison_rect)
        ):
            return None
        selection = self._overview_bar_selection(data, main_chart)
        return None if selection is None else selection[0]

    @staticmethod
    def _comparison_percent(bar: MarketBar, latest_price: float | None) -> float | None:
        if (
            latest_price is None
            or not isfinite(latest_price)
            or latest_price <= 0
            or not isfinite(bar.close)
            or bar.close <= 0
        ):
            return None
        return (latest_price - bar.close) / bar.close * 100

    def _draw_latest_comparison(
        self,
        painter: QPainter,
        data: MarketChartData,
        main_chart: QRectF,
    ) -> None:
        if data.period != "day":
            return
        bar = self._comparison_bar_selection(data, main_chart)
        latest_price = (
            data.series.adjusted_latest_price
            if data.series is not None and data.series.adjustment == "hfq"
            else data.price
        )
        change = None if bar is None else self._comparison_percent(bar, latest_price)
        percent = "--" if change is None else (f"{change:+.2f}%" if change else "0.00%")
        text = f"至今：{percent}"
        painter.save()
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 2
        top = self._price_spread_rect.bottom() + 2 if not self._price_spread_rect.isEmpty() else main_chart.top() + 25
        self._latest_comparison_rect = QRectF(main_chart.right() - 8 - width, top, width, metrics.height())
        color = "#4c6275" if change is None or change == 0 else ("#d6575f" if change > 0 else "#2f956d")
        painter.setPen(QColor(color))
        painter.drawText(
            self._latest_comparison_rect,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()

    @classmethod
    def _historical_overview_rows(
        cls, period: str, bar: MarketBar, previous_close: float | None,
        *, adjustment: str = "qfq",
    ) -> tuple[tuple[str, str, str, str], ...]:
        change = amplitude = None
        if previous_close is not None and previous_close > 0:
            change = (bar.close - previous_close) / previous_close * 100
            amplitude = (bar.high - bar.low) / previous_close * 100
        amount = (
            cls._amount(bar.amount)
            if bar.amount is not None
            else f"≈{cls._amount(bar.close * bar.volume * 100)}"
            if adjustment != "hfq"
            else "--"
        )
        return (
            ("开盘", cls._price(bar.open), "收盘", cls._price(bar.close)),
            ("最高", cls._price(bar.high), "最低", cls._price(bar.low)),
            ("昨收" if period == "day" else "前收", cls._price(previous_close), "涨跌", cls._percent(change)),
            ("成交量", cls._hands(bar.volume), "成交额", amount),
            ("换手率", "--" if bar.turnover_rate is None else f"{bar.turnover_rate:.2f}%", "振幅", cls._percent(amplitude)),
            ("市值", "--", "PE", "--"),
        )

    @staticmethod
    def _draw_overview_row(
        painter: QPainter,
        panel: QRectF,
        row_y: float,
        left_label: str,
        left_value: str,
        right_label: str,
        right_value: str,
    ) -> None:
        content_left = panel.left() + 10
        center_gap = 8
        column_width = (panel.width() - 20 - center_gap) / 2
        for column, label, value in (
            (0, left_label, left_value),
            (1, right_label, right_value),
        ):
            left = content_left + column * (column_width + center_gap)
            painter.setPen(QColor("#777e86"))
            painter.drawText(
                QRectF(left, row_y - 14, 34, 18),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            painter.setPen(QColor("#30353b"))
            painter.drawText(
                QRectF(left + 36, row_y - 14, column_width - 36, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                value,
            )

    def _draw_order_book_row(
        self,
        painter: QPainter,
        panel: QRectF,
        row_y: float,
        side: str,
        level: int,
        price: float,
        volume: float,
        maximum_amount: float,
    ) -> None:
        color = QColor("#b4525d") if side == "卖" else QColor("#2e8b69")
        bar_color = QColor("#f3c5ca") if side == "卖" else QColor("#bfe6d6")
        painter.setPen(QColor("#30353b"))
        painter.drawText(panel.left() + 12, row_y, f"{side}{self._level_name(level)}")
        painter.setPen(color)
        painter.drawText(panel.left() + 66, row_y, self._price(price if price > 0 else None))
        amount = self._order_amount(price, volume) if price > 0 and volume > 0 else None
        if amount is not None and maximum_amount > 0:
            bar_width = 54 * amount / maximum_amount
            painter.fillRect(
                QRectF(panel.left() + 120, row_y - 15, bar_width, 18), bar_color
            )
        painter.setPen(QColor("#30353b"))
        painter.drawText(
            QRectF(panel.right() - 92, row_y - 15, 80, 18),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            self._amount(amount),
        )

    @staticmethod
    def _price(value: float | None) -> str:
        return "--" if value is None else f"{value:.3f}"

    @staticmethod
    def _number(value: float | None) -> str:
        return "--" if value is None else f"{value:.2f}"

    @staticmethod
    def _signed(value: float | None) -> str:
        return "--" if value is None else f"{value:+.3f}"

    @staticmethod
    def _percent(value: float | None) -> str:
        return "--" if value is None else f"{value:+.2f}%"

    @staticmethod
    def _hands(value: float | None) -> str:
        if value is None:
            return "--"
        if abs(value) >= 100_000_000:
            return f"{value / 100_000_000:.2f}亿"
        if abs(value) >= 10_000:
            return f"{value / 10_000:.2f}万"
        return f"{value:.0f}"

    @staticmethod
    def _amount(value: float | None) -> str:
        if value is None:
            return "--"
        if abs(value) >= 100_000_000:
            return f"{value / 100_000_000:.2f}亿"
        if abs(value) >= 10_000:
            return f"{value / 10_000:.2f}万"
        return f"{value:.0f}"

    @staticmethod
    def _order_amount(price: float, volume: float) -> float:
        """将盘口手数换算为委托金额；A 股/ETF 每手按 100 份计算。"""
        return price * volume * 100

    @staticmethod
    def _market_cap(value: float | None) -> str:
        return "--" if value is None else f"{value:.2f}亿"

    @staticmethod
    def _shares(market_cap: float | None, price: float) -> str:
        if market_cap is None or price <= 0:
            return "--"
        return f"{market_cap / price:.2f}亿"

    @staticmethod
    def _level_name(level: int) -> str:
        return ("一", "二", "三", "四", "五")[level - 1]

    def _draw_empty_state(
        self, painter: QPainter, chart: QRectF, data: MarketChartData
    ) -> None:
        self._draw_grid(painter, chart, horizontal=4, vertical=6)
        painter.setPen(QColor("#777777"))
        if data.loading:
            message = "正在加载行情图表…"
        elif data.error:
            message = f"图表加载失败：{data.error}"
        else:
            message = "暂无图表数据"
        painter.drawText(chart, Qt.AlignmentFlag.AlignCenter, message)

    def _draw_price_chart(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        visible_start: int,
        series: ChartSeries,
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
    ) -> None:
        self._draw_grid(
            painter,
            chart,
            horizontal=4 if series.period in {"intraday", "five_day"} else 5,
            vertical=6,
        )
        painter.save()
        painter.setFont(self._price_axis_font())
        self._draw_price_labels(painter, chart, minimum, maximum, series)
        painter.restore()
        extreme_rects = ()
        reference_line_price = series.previous_close
        if reference_line_price is not None:
            y = self._value_y(reference_line_price, chart, minimum, maximum)
            painter.setPen(QPen(QColor("#8b8f96"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        if series.period in {"intraday", "five_day"}:
            self._draw_trend_lines(
                painter,
                chart,
                bars,
                x_positions,
                minimum,
                maximum,
                fill_area=series.period == "intraday",
                all_bars=all_bars,
                visible_start=visible_start,
            )
        else:
            self._draw_candles(
                painter, chart, bars, x_positions, minimum, maximum
            )
            if series.period in {"day", "week", "month"}:
                self._draw_moving_averages(
                    painter,
                    chart,
                    bars,
                    all_bars,
                    visible_start,
                    x_positions,
                    minimum,
                    maximum,
                )
            self._draw_price_spread(painter, chart, bars)
            if self._data is not None:
                self._draw_latest_comparison(painter, self._data, chart)
            extreme_rects = self._draw_price_extremes(
                painter, chart, bars, x_positions, minimum, maximum
            )
        current_price = self._current_chart_price(series)
        if current_price is not None and minimum <= current_price <= maximum:
            y = self._value_y(current_price, chart, minimum, maximum)
            painter.setPen(QPen(QColor("#20c4d4"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        if series.period != "year":
            self._draw_nine_turn(
                painter, chart, bars, all_bars, visible_start,
                x_positions, minimum, maximum, extreme_rects or (),
                period=series.period,
            )
        self._draw_time_labels(painter, chart, bars, series.period, x_positions)

    def _current_chart_price(self, series: ChartSeries) -> float | None:
        """Return the latest price in the same adjustment scale as the chart."""
        data = self._data
        if data is None or data.symbol != series.symbol:
            return None
        price = (
            series.adjusted_latest_price
            if series.period in {"day", "week", "month", "year"}
            and series.adjustment == "hfq"
            else data.price
        )
        return price if price is not None and isfinite(price) and price > 0 else None

    def _draw_nine_turn(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
        protected: tuple[QRectF, ...] = (),
        *,
        period: str = "day",
    ) -> tuple[tuple[int, int, QRectF], ...]:
        # Calculate before slicing so panning never restarts the count at 1.
        counts = self._calculations_for(all_bars).nine_turn(period)
        counts = counts[visible_start : visible_start + len(bars)]
        painter.save()
        base_font = painter.font()
        base_font.setPixelSize(10)
        occupied = [
            chart_rect.adjusted(-2, -2, 2, 2)
            for chart_rect in (*protected, self._price_spread_rect, self._latest_comparison_rect)
            if not chart_rect.isEmpty()
        ]
        markers = []
        # Only show completed setups; hide unfinished counts at every zoom level.
        for index, count in enumerate(counts):
            if count is None or abs(count) != 9:
                continue
            latest = visible_start + index == len(all_bars) - 1
            font = QFont(base_font)
            font.setBold(True)
            font.setPixelSize(11)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            width = metrics.horizontalAdvance(str(abs(count))) + 4
            height = metrics.height() + 2
            x = x_positions[index]
            price = (bars[index].close if period in {"intraday", "five_day"}
                     else bars[index].high if count > 0 else bars[index].low)
            y = self._value_y(price, chart, minimum, maximum)
            top = y - height - 4 if count > 0 else y + 4
            left = max(chart.left() + 2, min(x - width / 2, chart.right() - width - 2))
            top = max(chart.top() + 26, min(top, chart.bottom() - height - 21))
            rect = QRectF(left, top, width, height)
            direction = -1 if count > 0 else 1
            for step in (0, direction, -direction, 2 * direction, -2 * direction):
                candidate = rect.translated(0, step * (height + 2))
                if (candidate.top() >= chart.top() + 26
                        and candidate.bottom() <= chart.bottom() - 21
                        and not any(candidate.intersects(other) for other in occupied)):
                    rect = candidate
                    break
            else:
                continue
            # Match the compact translucent count badges in the reference.
            color = QColor("#d84a5b")
            painter.setPen(QPen(color, 0.8) if latest else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(249, 169, 176, 120))
            painter.drawRoundedRect(rect, 2, 2)
            painter.setPen(color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(abs(count)))
            occupied.append(rect.adjusted(-1, -1, 1, 1))
            markers.append((visible_start + index, count, rect))
        painter.restore()
        return tuple(markers)

    def _draw_price_spread(
        self, painter: QPainter, chart: QRectF, bars: tuple[MarketBar, ...]
    ) -> None:
        if not bars:
            return
        highest_index = max(range(len(bars)), key=lambda index: bars[index].high)
        lowest_index = min(range(len(bars)), key=lambda index: bars[index].low)
        highest = bars[highest_index].high
        lowest = bars[lowest_index].low
        difference = highest - lowest
        color = QColor("#4c6275")
        if not (isfinite(highest) and isfinite(lowest) and highest > 0 and lowest > 0):
            label, percent, detail = "区间涨跌 ", "--", "区间涨跌：--"
        elif highest == lowest:
            label, percent, detail = "区间涨跌 ", "0.00%", "区间涨跌：0.00%"
        elif lowest_index < highest_index:
            label = "区间涨幅 "
            percent = f"{difference / lowest * 100:+.2f}%"
            detail = f"区间涨幅：{percent}（按最低价计算）"
            color = QColor("#d6575f")
        elif highest_index < lowest_index:
            label = "区间跌幅 "
            percent = f"{-difference / highest * 100:.2f}%"
            detail = f"区间跌幅：{percent}（按最高价计算）"
            color = QColor("#2f956d")
        else:
            label = "区间幅度 "
            percent = f"{difference / lowest * 100:.2f}%"
            detail = f"区间幅度：{percent}（同根K线，不判断涨跌）"
        painter.save()
        label_font = painter.font()
        label_font.setBold(False)
        painter.setFont(label_font)
        label_width = painter.fontMetrics().horizontalAdvance(label)
        value_font = painter.font()
        value_font.setBold(True)
        painter.setFont(value_font)
        metrics = painter.fontMetrics()
        value_width = metrics.horizontalAdvance(percent)
        left = chart.right() - 8 - label_width - value_width
        baseline = chart.top() + 18
        self._price_spread_rect = QRectF(
            left - 2, baseline - metrics.ascent() - 2,
            label_width + value_width + 4, metrics.height() + 4,
        )
        self._price_spread_lines = (
            f"区间最高：{highest:.3f}",
            f"区间最低：{lowest:.3f}",
            f"价格差额：{difference:.3f}",
            *(("前复权最低价≤0，无法计算有效涨跌幅", "切换后复权可查看长期涨跌幅")
              if self.adjustment == "qfq" and isfinite(lowest) and lowest <= 0 else ()),
            detail,
        )
        painter.setPen(color)
        painter.drawText(left + label_width, baseline, percent)
        painter.setFont(label_font)
        painter.drawText(left, baseline, label)
        painter.restore()

    def _draw_price_extremes(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
    ) -> tuple[QRectF, ...]:
        if not bars:
            return ()
        highest = max(range(len(bars)), key=lambda index: bars[index].high)
        lowest = min(range(len(bars)), key=lambda index: bars[index].low)
        painter.save()
        metrics = painter.fontMetrics()
        labels = []
        for index, price, label, above in (
            (highest, bars[highest].high, "高", True),
            (lowest, bars[lowest].low, "低", False),
        ):
            text = f"{label} {price:.3f}"
            width = metrics.horizontalAdvance(text) + 6
            height = metrics.height() + 2
            x = x_positions[index]
            y = self._value_y(price, chart, minimum, maximum)
            direction = 1 if x + 10 + width <= chart.right() - 3 else -1
            left = x + 10 if direction == 1 else x - 10 - width
            left = max(chart.left() + 3, min(left, chart.right() - width - 3))
            top = y - height - 4 if above else y + 4
            # Leave the moving-average legend and date labels unobstructed.
            top = max(chart.top() + 25, min(top, chart.bottom() - height - 21))
            rect = QRectF(left, top, width, height)
            for summary in (self._price_spread_rect, self._latest_comparison_rect):
                if not summary.isEmpty() and rect.intersects(summary.adjusted(-3, -3, 3, 3)):
                    rect.moveTop(min(summary.bottom() + 4, chart.bottom() - height - 21))
            labels.append((x, y, direction, text, rect))
        high_rect, low_rect = labels[0][-1], labels[1][-1]
        if high_rect.intersects(low_rect):
            # A flat candle can sit near an edge after a gap from yesterday's
            # close. Keep both labels readable within the same plot limits.
            high_rect.moveTop(max(
                chart.top() + 25,
                min(high_rect.top(), low_rect.top() - high_rect.height() - 3),
            ))
            low_rect.moveTop(max(low_rect.top(), high_rect.bottom() + 3))
        for x, y, direction, text, rect in labels:
            painter.setPen(QPen(QColor("#59636e"), 0.8))
            elbow = QPointF(x + direction * 6, y)
            edge = rect.left() if direction == 1 else rect.right()
            painter.drawLine(QPointF(x, y), elbow)
            painter.drawLine(elbow, QPointF(edge, rect.center().y()))
            painter.fillRect(rect, QColor(241, 243, 246, 190))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()
        return tuple(label[-1] for label in labels)

    def _draw_trend_lines(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
        fill_area: bool,
        *,
        all_bars: tuple[MarketBar, ...] | None = None,
        visible_start: int = 0,
    ) -> None:
        prices = tuple(bar.close for bar in bars)
        points = tuple(
            QPointF(x, self._value_y(price, chart, minimum, maximum))
            for x, price in zip(x_positions, prices)
        )
        if fill_area and points:
            area = QPainterPath(points[0])
            for point in points[1:]:
                area.lineTo(point)
            area.lineTo(points[-1].x(), chart.bottom())
            area.lineTo(points[0].x(), chart.bottom())
            area.closeSubpath()
            gradient = QLinearGradient(0, chart.top(), 0, chart.bottom())
            gradient.setColorAt(0, QColor(190, 218, 237, 125))
            gradient.setColorAt(1, QColor(231, 242, 249, 45))
            painter.fillPath(area, QBrush(gradient))
        averages = self._intraday_average_values(all_bars if all_bars is not None else bars)
        averages = averages[visible_start : visible_start + len(bars)]
        if any(value is not None for value in averages):
            painter.setPen(QPen(QColor("#c2a459"), 1.1))
            self._draw_series(
                painter, averages, x_positions, chart, minimum, maximum
            )
        # 价格线最后绘制，避免与均价重合时被均价线遮住。
        painter.setPen(QPen(QColor("#4b7b98"), 1.25))
        self._draw_series(
            painter, prices, x_positions, chart, minimum, maximum
        )
        display_index = self._display_bar_index(chart, x_positions)
        price = prices[display_index] if prices else None
        average = averages[display_index] if averages else None
        price_text = f"价格 {self._price(price)}"
        painter.setPen(QColor("#4b7b98"))
        painter.drawText(chart.left() + 8, chart.top() + 18, price_text)
        painter.setPen(QColor("#c2a459"))
        painter.drawText(
            chart.left() + 8 + painter.fontMetrics().horizontalAdvance(price_text) + 18,
            chart.top() + 18,
            f"均价 {self._price(average)}",
        )

    @staticmethod
    def _intraday_average_values(
        bars: tuple[MarketBar, ...],
    ) -> tuple[float | None, ...]:
        cumulative_volume = cumulative_amount = 0.0
        trading_session = None
        complete_amount = True
        averages: list[float | None] = []
        for bar in bars:
            session = (
                bar.timestamp.date(),
                bar.timestamp.time() >= clock_time(9, 30),
            )
            if session != trading_session:
                # The first regular minute already includes the auction in
                # its cumulative amount/volume; don't add displayed auction
                # snapshots a second time.
                trading_session = session
                cumulative_volume = cumulative_amount = 0.0
                complete_amount = True
            if bar.volume > 0:
                cumulative_volume += bar.volume
                if bar.amount is None or bar.amount <= 0:
                    # Missing a traded minute means the day's accumulated
                    # amount is unknown, including all later minutes.
                    complete_amount = False
                else:
                    cumulative_amount += bar.amount
            averages.append(
                cumulative_amount / (cumulative_volume * 100)
                if complete_amount and cumulative_volume > 0
                else None
            )
        return tuple(averages)

    def _draw_candles(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
    ) -> None:
        body_width = self._bar_body_width(chart, x_positions, len(bars))
        for bar, x in zip(bars, x_positions):
            color = QColor("#e53935") if bar.close >= bar.open else QColor("#269a49")
            painter.setPen(QPen(color, 1))
            painter.drawLine(
                QPointF(x, self._value_y(bar.high, chart, minimum, maximum)),
                QPointF(x, self._value_y(bar.low, chart, minimum, maximum)),
            )
            open_y = self._value_y(bar.open, chart, minimum, maximum)
            close_y = self._value_y(bar.close, chart, minimum, maximum)
            body = QRectF(
                x - body_width / 2,
                min(open_y, close_y),
                body_width,
                max(abs(close_y - open_y), 1),
            )
            if bar.close >= bar.open:
                painter.fillRect(body, QColor("#ffffff"))
                painter.drawRect(body)
            else:
                painter.fillRect(body, color)

    def _draw_moving_averages(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
    ) -> None:
        averages = self._calculations_for(all_bars).moving_averages
        series = (
            (5, QColor("#222222")),
            (10, QColor("#f39c12")),
            (20, QColor("#2979ff")),
            (60, QColor("#7e57c2")),
        )
        legend_x = chart.left() + 8
        display_index = self._display_bar_index(chart, x_positions)
        for period, color in series:
            values = averages[period][visible_start : visible_start + len(bars)]
            painter.setPen(QPen(color, 1.1))
            self._draw_series(
                painter, values, x_positions, chart, minimum, maximum
            )
            displayed = values[display_index] if values else None
            value_text = "--" if displayed is None else f"{displayed:.3f}"
            painter.drawText(
                legend_x,
                chart.top() + 18,
                f"MA{period} {value_text}",
            )
            legend_x += 92

    @staticmethod
    def _visible_moving_average_values(
        closes: tuple[float, ...],
        period: int,
        visible_start: int,
        visible_count: int,
    ) -> tuple[float | None, ...]:
        all_values = calculate_sma_series(closes, period)
        return all_values[visible_start : visible_start + visible_count]

    def _draw_volume(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        series: ChartSeries,
        x_positions: tuple[float, ...],
        display_index: int,
    ) -> None:
        self._draw_grid(painter, chart, horizontal=2, vertical=6)
        maximum = max((bar.volume for bar in bars), default=0.0)
        width = self._bar_body_width(chart, x_positions, len(bars))
        previous_close = series.previous_close
        for bar, x in zip(bars, x_positions):
            height = 0 if maximum == 0 else bar.volume / maximum * chart.height()
            color = self._volume_color(bar, previous_close, series.period)
            painter.fillRect(
                QRectF(x - width / 2, chart.bottom() - height, width, height),
                color,
            )
            previous_close = bar.close
        painter.setPen(QColor("#555555"))
        painter.drawText(
            chart.left() + 6,
            chart.top() + 16,
            self._volume_panel_text(bars[display_index], adjustment=series.adjustment),
        )

    def _display_bar_index(
        self,
        main_chart: QRectF,
        x_positions: tuple[float, ...],
    ) -> int:
        if not x_positions:
            return 0
        if self._mouse_position is None or not main_chart.contains(self._mouse_position):
            return len(x_positions) - 1
        return min(
            range(len(x_positions)),
            key=lambda item: abs(x_positions[item] - self._mouse_position.x()),
        )

    @classmethod
    def _volume_panel_text(cls, bar: MarketBar, *, adjustment: str = "qfq") -> str:
        # 分时接口会返回精确成交额；K 线接口未提供时按成交均价近似计算。
        amount = bar.amount
        if amount is None and adjustment != "hfq":
            amount = bar.close * bar.volume * 100
        return f"成交量  量：{cls._hands(bar.volume)}手  成交额：{cls._amount(amount)}"

    @staticmethod
    def _volume_color(
        bar: MarketBar,
        previous_close: float | None,
        period: str,
    ) -> QColor:
        if period not in {"intraday", "five_day"}:
            return QColor("#e53935") if bar.close >= bar.open else QColor("#269a49")
        if previous_close is None or bar.close > previous_close:
            return QColor("#e53935")
        if bar.close < previous_close:
            return QColor("#269a49")
        return QColor("#8b8f96")

    def _draw_indicator(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
    ) -> None:
        self._draw_grid(painter, chart, horizontal=3, vertical=6)
        calculations = self._calculations_for(all_bars)
        all_closes = calculations.closes
        if self.indicator == "macd":
            self._draw_macd(
                painter,
                chart,
                bars,
                all_closes,
                visible_start,
                x_positions,
                calculated=calculations.macd,
            )
        elif self.indicator == "kdj":
            self._draw_kdj(
                painter,
                chart,
                bars,
                all_bars,
                all_closes,
                visible_start,
                x_positions,
                calculated=calculations.kdj,
            )
        else:
            self._draw_rsi(
                painter,
                chart,
                bars,
                all_closes,
                visible_start,
                x_positions,
                calculated=calculations.rsi,
            )

    def _draw_rsi(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_closes: tuple[float, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
        calculated: tuple[float | None, ...] | None = None,
    ) -> None:
        all_values = calculated if calculated is not None else calculate_rsi_series(all_closes, 6)
        values = all_values[visible_start : visible_start + len(bars)]
        for reference in (30.0, 70.0):
            y = self._value_y(reference, chart, 0, 100)
            painter.setPen(QPen(QColor("#c4c7cc"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        painter.setPen(QPen(QColor("#9c27b0"), 1.1))
        self._draw_series(painter, values, x_positions, chart, 0, 100)
        latest = next((value for value in reversed(values) if value is not None), None)
        painter.setPen(QColor("#555555"))
        painter.drawText(
            chart.left() + 6,
            chart.top() + 16,
            "RSI(6) --" if latest is None else f"RSI(6) {latest:.2f}",
        )

    def _draw_macd(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_closes: tuple[float, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
        calculated: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]] | None = None,
    ) -> None:
        all_dif, all_dea, all_histogram = (
            calculated if calculated is not None else calculate_macd_series(all_closes)
        )
        visible_end = visible_start + len(bars)
        dif = all_dif[visible_start:visible_end]
        dea = all_dea[visible_start:visible_end]
        histogram = all_histogram[visible_start:visible_end]
        bound = max((abs(value) for value in (*dif, *dea, *histogram)), default=1.0)
        bound = max(bound, 0.0001)
        zero_y = self._value_y(0, chart, -bound, bound)
        painter.setPen(QPen(QColor("#999999"), 1))
        painter.drawLine(QPointF(chart.left(), zero_y), QPointF(chart.right(), zero_y))
        width = self._bar_body_width(chart, x_positions, len(histogram))
        for x, value in zip(x_positions, histogram):
            y = self._value_y(value, chart, -bound, bound)
            color = QColor("#e53935") if value >= 0 else QColor("#269a49")
            painter.fillRect(
                QRectF(x - width / 2, min(y, zero_y), width, abs(y - zero_y)),
                color,
            )
        painter.setPen(QPen(QColor("#222222"), 1))
        self._draw_series(painter, dif, x_positions, chart, -bound, bound)
        painter.setPen(QPen(QColor("#f39c12"), 1))
        self._draw_series(painter, dea, x_positions, chart, -bound, bound)
        painter.setPen(QColor("#555555"))
        painter.drawText(chart.left() + 6, chart.top() + 16, "MACD(12,26,9)")

    def _draw_kdj(
        self,
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        all_closes: tuple[float, ...],
        visible_start: int,
        x_positions: tuple[float, ...],
        calculated: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]] | None = None,
    ) -> None:
        all_k, all_d, all_j = calculated if calculated is not None else calculate_kdj_series(
            tuple(bar.high for bar in all_bars),
            tuple(bar.low for bar in all_bars),
            all_closes,
        )
        visible_end = visible_start + len(bars)
        k = all_k[visible_start:visible_end]
        d = all_d[visible_start:visible_end]
        j = all_j[visible_start:visible_end]
        minimum = min(0.0, *j)
        maximum = max(100.0, *j)
        for values, color in (
            (k, QColor("#222222")),
            (d, QColor("#f39c12")),
            (j, QColor("#ff40d5")),
        ):
            painter.setPen(QPen(color, 1))
            self._draw_series(
                painter, values, x_positions, chart, minimum, maximum
            )
        painter.setPen(QColor("#555555"))
        painter.drawText(chart.left() + 6, chart.top() + 16, "KDJ(9,3,3)")

    def _draw_footer(self, painter: QPainter, data: MarketChartData) -> None:
        label = CHART_PERIOD_LABELS.get(data.period, data.period)
        zoom_hint = (
            ""
            if data.period in {"intraday", "five_day"}
            else " · 滚轮/拖动"
        )
        painter.setPen(QColor("#555555"))
        painter.drawText(
            QRectF(105, self.height() - 32, self._MAIN_CARD_WIDTH - 220, 26),
            Qt.AlignmentFlag.AlignCenter,
            f"上/下图左退右进 · PgUp/PgDn{zoom_hint}    {label}",
        )

    @staticmethod
    def _draw_grid(
        painter: QPainter,
        chart: QRectF,
        horizontal: int,
        vertical: int,
    ) -> None:
        painter.setPen(QPen(QColor("#d9dce1"), 1, Qt.PenStyle.DashLine))
        for index in range(horizontal + 1):
            y = chart.top() + chart.height() * index / horizontal
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        for index in range(vertical + 1):
            x = chart.left() + chart.width() * index / vertical
            painter.drawLine(QPointF(x, chart.top()), QPointF(x, chart.bottom()))
        painter.setPen(QPen(QColor("#b7bbc2"), 1))
        painter.drawRect(chart)

    @classmethod
    def _draw_price_labels(
        cls,
        painter: QPainter,
        chart: QRectF,
        minimum: float,
        maximum: float,
        series: ChartSeries,
    ) -> None:
        metrics = painter.fontMetrics()
        height = max(18, metrics.height() + 2)
        if series.period == "five_day" and series.previous_close is not None:
            previous_close = series.previous_close
            percent_range = (maximum / previous_close - 1) * 100
            for index in range(5):
                percent = percent_range * (1 - index / 2)
                price = previous_close * (1 + percent / 100)
                y = chart.top() + chart.height() * index / 4
                color = (
                    QColor("#e53935")
                    if percent > 0
                    else QColor("#269a49") if percent < 0 else QColor("#555555")
                )
                painter.setPen(color)
                painter.drawText(
                    QRectF(chart.left() + 4, y - height / 2,
                           max(70, metrics.horizontalAdvance(f"{price:.3f}") + 2), height),
                    Qt.AlignmentFlag.AlignLeft,
                    f"{price:.3f}",
                )
                painter.drawText(
                    QRectF(chart.right() - 6 - metrics.horizontalAdvance(f"{percent:+.2f}%"),
                           y - height / 2, metrics.horizontalAdvance(f"{percent:+.2f}%") + 2, height),
                    Qt.AlignmentFlag.AlignRight,
                    "0.00%" if abs(percent) < 0.0001 else f"{percent:+.2f}%",
                )
            return
        if series.period == "intraday" and series.previous_close is not None:
            previous_close = series.previous_close
            percent_range = (maximum / previous_close - 1) * 100
            for index in range(5):
                percent = percent_range * (1 - index / 2)
                price = previous_close * (1 + percent / 100)
                y = chart.top() + chart.height() * index / 4
                color = (
                    QColor("#e53935")
                    if percent > 0
                    else QColor("#269a49") if percent < 0 else QColor("#555555")
                )
                painter.setPen(color)
                painter.drawText(
                    QRectF(4, y - height / 2, chart.left() - 8, height),
                    Qt.AlignmentFlag.AlignRight,
                    f"{price:.3f}",
                )
                painter.drawText(
                    QRectF(chart.right() + 4, y - height / 2,
                           metrics.horizontalAdvance(f"{percent:+.2f}%") + 2, height),
                    Qt.AlignmentFlag.AlignLeft,
                    "0.00%" if abs(percent) < 0.0001 else f"{percent:+.2f}%",
                )
            return
        painter.setPen(QColor("#555555"))
        painter.drawText(
            QRectF(4, chart.top() - height / 2, chart.left() - 8, height),
            Qt.AlignmentFlag.AlignRight,
            f"{maximum:.3f}",
        )
        painter.drawText(
            QRectF(4, chart.bottom() - height / 2, chart.left() - 8, height),
            Qt.AlignmentFlag.AlignRight,
            f"{minimum:.3f}",
        )

    @staticmethod
    def _draw_time_labels(
        painter: QPainter,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        period: str,
        x_positions: tuple[float, ...],
    ) -> None:
        if not bars:
            return
        painter.setPen(QColor("#666666"))
        if period == "intraday":
            has_auction = any(bar.timestamp.time() < clock_time(9, 30) for bar in bars)
            normal_left = chart.left() + chart.width() * (
                IntradayChartPanel._AUCTION_WIDTH_RATIO if has_auction else 0
            )
            if has_auction:
                painter.drawText(
                    QRectF(chart.left(), chart.bottom() - 18, 45, 18),
                    Qt.AlignmentFlag.AlignLeft,
                    "09:15",
                )
            painter.drawText(
                QRectF(normal_left - 22, chart.bottom() - 18, 45, 18),
                Qt.AlignmentFlag.AlignCenter,
                "09:30",
            )
            center_x = normal_left + (chart.right() - normal_left) / 2
            painter.drawText(
                QRectF(center_x - 45, chart.bottom() - 18, 90, 18),
                Qt.AlignmentFlag.AlignCenter,
                "11:30/13:00",
            )
            painter.drawText(
                QRectF(chart.right() - 45, chart.bottom() - 18, 45, 18),
                Qt.AlignmentFlag.AlignRight,
                "15:00",
            )
            return
        if period == "five_day":
            date_indices: list[int] = []
            previous_date = None
            for index, bar in enumerate(bars):
                current_date = bar.timestamp.date()
                if current_date != previous_date:
                    date_indices.append(index)
                    previous_date = current_date
            for index in date_indices:
                painter.drawText(
                    QRectF(x_positions[index], chart.bottom() - 18, 80, 18),
                    Qt.AlignmentFlag.AlignLeft,
                    bars[index].timestamp.strftime("%m-%d"),
                )
            return
        indices = tuple(dict.fromkeys((0, len(bars) // 2, len(bars) - 1)))
        alignments = {
            1: (Qt.AlignmentFlag.AlignCenter,),
            2: (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight),
            3: (
                Qt.AlignmentFlag.AlignLeft,
                Qt.AlignmentFlag.AlignCenter,
                Qt.AlignmentFlag.AlignRight,
            ),
        }[len(indices)]
        years = {bar.timestamp.year for bar in bars}
        date_format = "%Y-%m" if len(years) > 1 else "%m-%d"
        for index, alignment in zip(indices, alignments):
            timestamp = bars[index].timestamp
            label = (
                timestamp.strftime("%H:%M")
                if len({bar.timestamp.date() for bar in bars}) == 1
                else timestamp.strftime(date_format)
            )
            x = x_positions[index]
            painter.drawText(QRectF(x - 40, chart.bottom() - 18, 80, 18), alignment, label)

    @classmethod
    def _price_range(
        cls,
        bars: tuple[MarketBar, ...],
        series: ChartSeries,
        all_bars: tuple[MarketBar, ...] | None = None,
        visible_start: int = 0,
        moving_averages: dict[int, tuple[float | None, ...]] | None = None,
    ) -> tuple[float, float]:
        if (
            series.period in {"intraday", "five_day"}
            and series.previous_close is not None
            and series.previous_close > 0
        ):
            previous_close = series.previous_close
            maximum_deviation = max(
                max(
                    abs(bar.high - previous_close),
                    abs(bar.low - previous_close),
                )
                / previous_close
                * 100
                for bar in bars
            )
            percent_range = maximum_deviation
            return (
                previous_close * (1 - percent_range / 100),
                previous_close * (1 + percent_range / 100),
            )
        minimum = min(bar.low for bar in bars)
        maximum = max(bar.high for bar in bars)
        if series.period in {"day", "week", "month"} and all_bars:
            closes = tuple(bar.close for bar in all_bars) if moving_averages is None else ()
            # 长周期均线可能仍在更早的价格区间。让离当前可视 K 线过远的
            # 均线被裁在绘图区外，避免它把蜡烛压缩成底部的一小段。
            base_minimum = minimum
            base_maximum = maximum
            ma_margin = max(
                (base_maximum - base_minimum) * 0.2,
                abs(base_maximum) * 0.01,
            )
            for period in (5, 10, 20, 60):
                values = (
                    moving_averages[period][visible_start : visible_start + len(bars)]
                    if moving_averages is not None
                    else cls._visible_moving_average_values(closes, period, visible_start, len(bars))
                )
                visible_values = tuple(value for value in values if value is not None)
                if visible_values:
                    nearby_values = tuple(
                        value
                        for value in visible_values
                        if base_minimum - ma_margin <= value <= base_maximum + ma_margin
                    )
                    if nearby_values:
                        minimum = min(minimum, *nearby_values)
                        maximum = max(maximum, *nearby_values)
        # 日/周/月的 previous_close 来自最新行情。拖到历史窗口后，不能把
        # 当前昨收混进旧日期的价格范围，否则会把历史 K 线压缩到图框的一角。
        # 只有可视窗口触及最新一根柱时，昨收才是当前图表的有效参考线。
        is_latest_window = (
            all_bars is None or visible_start + len(bars) >= len(all_bars)
        )
        if series.previous_close is not None and is_latest_window:
            minimum = min(minimum, series.previous_close)
            maximum = max(maximum, series.previous_close)
        padding = max((maximum - minimum) * 0.08, maximum * 0.001)
        return minimum - padding, maximum + padding

    @classmethod
    def _bar_x_positions(
        cls,
        chart: QRectF,
        bars: tuple[MarketBar, ...],
        period: str,
    ) -> tuple[float, ...]:
        if not bars:
            return ()
        if period != "intraday":
            slot = cls._bar_slot_width(chart.width(), len(bars))
            first = chart.right() - slot * (len(bars) - 0.5)
            return tuple(first + index * slot for index in range(len(bars)))
        has_auction = any(bar.timestamp.time() < clock_time(9, 30) for bar in bars)
        auction_width = cls._AUCTION_WIDTH_RATIO if has_auction else 0.0
        return tuple(
            chart.left()
            + chart.width() * intraday_time_ratio(bar.timestamp, auction_width)
            for bar in bars
        )

    @classmethod
    def _bar_slot_width(cls, chart_width: float, bar_count: int) -> float:
        if chart_width <= 0 or bar_count <= 0:
            return 0.0
        # 始终让可视柱铺满绘图区。旧逻辑把槽宽封顶为 18px 并右对齐，
        # 缩放到 20 根柱时左半边会留下大片空白，看起来像有一半 K 线丢失。
        # 数据量很大时自然槽宽仍会自动变小，不会把首尾柱推到图框外。
        return chart_width / bar_count

    @classmethod
    def _bar_body_width(
        cls,
        chart: QRectF, x_positions: tuple[float, ...], bar_count: int
    ) -> float:
        if len(x_positions) > 1:
            gaps = [
                right - left
                for left, right in zip(x_positions, x_positions[1:])
                if right > left
            ]
            slot = min(gaps) if gaps else cls._bar_slot_width(chart.width(), bar_count)
        else:
            slot = cls._bar_slot_width(chart.width(), bar_count)
        return max(min(slot * cls._BAR_BODY_RATIO, cls._BAR_BODY_MAX), 1)

    @staticmethod
    def _draw_series(
        painter: QPainter,
        values: tuple[float | None, ...] | tuple[float, ...] | list[float | None],
        x_positions: tuple[float, ...],
        chart: QRectF,
        minimum: float,
        maximum: float,
    ) -> None:
        painter.save()
        # 折线是开放路径，不能继承工具栏等控件留下的实心画刷；否则 Qt
        # 会自动闭合路径并形成斜三角填充，还可能覆盖其他折线。
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(
            IntradayChartPanel._series_path(
                values, chart, minimum, maximum, x_positions
            )
        )
        valid_points = [
            QPointF(x, IntradayChartPanel._value_y(value, chart, minimum, maximum))
            for x, value in zip(x_positions, values)
            if value is not None
        ]
        if len(valid_points) == 1:
            painter.drawEllipse(valid_points[0], 2.5, 2.5)
        painter.restore()

    @staticmethod
    def _series_path(
        values: tuple[float | None, ...] | tuple[float, ...] | list[float | None],
        chart: QRectF,
        minimum: float,
        maximum: float,
        x_positions: tuple[float, ...] | None = None,
    ) -> QPainterPath:
        path = QPainterPath()
        denominator = max(len(values) - 1, 1)
        drawing = False
        for index, value in enumerate(values):
            if value is None:
                drawing = False
                continue
            x = (
                x_positions[index]
                if x_positions is not None
                else chart.left() + chart.width() * index / denominator
            )
            point = QPointF(
                x,
                IntradayChartPanel._value_y(value, chart, minimum, maximum),
            )
            if drawing:
                path.lineTo(point)
            else:
                path.moveTo(point)
                drawing = True
        return path

    @staticmethod
    def _value_y(value: float, chart: QRectF, minimum: float, maximum: float) -> float:
        if maximum == minimum:
            return chart.center().y()
        return chart.bottom() - (value - minimum) / (maximum - minimum) * chart.height()

    @staticmethod
    def _visible_bars(
        series: ChartSeries,
        show_call_auction: bool = True,
        live_auction_bars: tuple[MarketBar, ...] = (),
        visible_limit: int | None = None,
    ) -> tuple[MarketBar, ...]:
        if series.period in {"intraday", "five_day"}:
            auction_bars = live_auction_bars or series.auction_bars
            if series.period == "intraday" and show_call_auction and auction_bars:
                if not series.bars:
                    return auction_bars
                auction_date = auction_bars[-1].timestamp.date()
                regular_date = series.bars[-1].timestamp.date()
                if auction_date > regular_date:
                    return auction_bars
                if auction_date == regular_date:
                    return (*auction_bars, *series.bars)
            return series.bars
        limit = 180 if visible_limit is None else visible_limit
        return series.bars[-limit:]

    def _visible_range(self, period: str, total_bars: int) -> tuple[int, int]:
        stored = self._zoom_ranges.get(period)
        if stored is None or stored[1] <= stored[0]:
            start = max(0, total_bars - min(total_bars, 180))
            # Keep the initial range in sync with the loaded page.  This is
            # needed when an instrument has fewer than the default visible
            # bars and an older page is loaded later.
            self._zoom_ranges[period] = (start, total_bars, total_bars)
            return start, total_bars
        start, end, stored_total = stored
        count = min(end - start, total_bars)
        if end >= stored_total:
            end = total_bars
            start = max(0, end - count)
        else:
            start = min(start, max(total_bars - count, 0))
            end = min(start + count, total_bars)
        self._zoom_ranges[period] = (start, end, total_bars)
        return start, end

    def _apply_zoom_step(
        self,
        period: str,
        total_bars: int,
        zoom_in: bool,
        anchor_ratio: float = 1.0,
    ) -> int:
        start, end = self._visible_range(period, total_bars)
        current = end - start
        if zoom_in:
            updated = max(20, round(current * 0.8))
        else:
            updated = min(total_bars, max(current + 1, round(current * 1.25)))
        updated = min(updated, total_bars)
        ratio = max(0.0, min(anchor_ratio, 1.0))
        anchor_index = start + ratio * max(current - 1, 0)
        new_start = round(anchor_index - ratio * max(updated - 1, 0))
        new_start = max(0, min(new_start, total_bars - updated))
        self._zoom_ranges[period] = (
            new_start,
            new_start + updated,
            total_bars,
        )
        return updated

    def _apply_pan_delta(
        self,
        period: str,
        total_bars: int,
        start: int,
        end: int,
        delta_pixels: float,
        chart_width: float,
    ) -> tuple[int, int]:
        count = end - start
        if count <= 0 or chart_width <= 0:
            return start, end
        if count >= total_bars:
            # A short first page can still have older history on the server.
            # Keep the range pinned at the left edge so mouseMoveEvent can
            # issue the same lazy-load request as it does for a partial page.
            if period in {"day", "week", "month"} and delta_pixels > 0:
                self._zoom_ranges[period] = (0, total_bars, total_bars)
                return 0, total_bars
            return start, end
        bar_width = self._bar_slot_width(chart_width, count)
        bar_shift = round(-delta_pixels / bar_width)
        new_start = max(0, min(start + bar_shift, total_bars - count))
        new_end = new_start + count
        self._zoom_ranges[period] = (new_start, new_end, total_bars)
        return new_start, new_end

    def _draw_hover(
        self,
        painter: QPainter,
        main_chart: QRectF,
        indicator_chart: QRectF,
        bars: tuple[MarketBar, ...],
        all_bars: tuple[MarketBar, ...],
        visible_start: int,
        series: ChartSeries,
        x_positions: tuple[float, ...],
        minimum: float,
        maximum: float,
    ) -> None:
        if self._mouse_position is None or not main_chart.contains(self._mouse_position):
            return
        showing_spread = self._price_spread_rect.contains(self._mouse_position)
        if showing_spread:
            lines = self._price_spread_lines
        else:
            index = min(
                range(len(x_positions)),
                key=lambda item: abs(x_positions[item] - self._mouse_position.x()),
            )
            bar = bars[index]
            x = x_positions[index]
            y = self._value_y(bar.close, main_chart, minimum, maximum)
            painter.setPen(QPen(QColor("#70757a"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x, main_chart.top()), QPointF(x, indicator_chart.bottom()))
            painter.drawLine(QPointF(main_chart.left(), y), QPointF(main_chart.right(), y))
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QPen(QColor("#4b7b98"), 1.5))
            painter.drawEllipse(QPointF(x, y), 3.5, 3.5)

            lines = self._hover_text_lines(
                series,
                bars,
                index,
                current_rsi=self._data.rsi if self._data is not None else None,
                all_bars=all_bars,
                full_index=visible_start + index,
                rsi_values=self._calculations_for(all_bars).rsi,
                nine_turn_counts=(
                    self._calculations_for(all_bars).nine_turn(series.period)
                    if series.period != "year" else None
                ),
            )
        metrics = painter.fontMetrics()
        line_height = metrics.height() + 1
        tooltip_width = max(metrics.horizontalAdvance(line) for line in lines) + 12.0
        tooltip_height = 8.0 + len(lines) * metrics.height() + len(lines) - 1
        if showing_spread:
            tooltip_x = main_chart.right() - tooltip_width - 6
            tooltip_y = max(self._price_spread_rect.bottom(), self._latest_comparison_rect.bottom()) + 6
        else:
            tooltip_x = x + 12
            if tooltip_x + tooltip_width > main_chart.right():
                tooltip_x = x - tooltip_width - 12
            tooltip_x = max(main_chart.left() + 6, tooltip_x)
            tooltip_y = max(
                main_chart.top() + 6,
                min(y - tooltip_height / 2, main_chart.bottom() - tooltip_height - 6),
            )
            tooltip_rect = QRectF(tooltip_x, tooltip_y, tooltip_width, tooltip_height)
            if any(tooltip_rect.intersects(rect) for rect in (self._price_spread_rect, self._latest_comparison_rect)):
                tooltip_y = max(self._price_spread_rect.bottom(), self._latest_comparison_rect.bottom()) + 6
        tooltip = QRectF(tooltip_x, tooltip_y, tooltip_width, tooltip_height)
        painter.save()
        painter.setPen(QPen(QColor(202, 210, 220, 160), 1))
        painter.setBrush(QColor(255, 253, 245, 195))
        painter.drawRoundedRect(tooltip, 4, 4)
        painter.setPen(QColor("#202124"))
        for line_index, line in enumerate(lines):
            painter.drawText(
                tooltip.left() + 6,
                tooltip.top() + 4 + metrics.ascent() + line_index * line_height,
                line,
            )
        painter.restore()

    @staticmethod
    def _hover_reference_price(
        series: ChartSeries,
        bars: tuple[MarketBar, ...],
        index: int,
        all_bars: tuple[MarketBar, ...] | None = None,
        full_index: int | None = None,
    ) -> float | None:
        if series.period in {"intraday", "five_day"}:
            return series.previous_close
        if all_bars is not None and full_index is not None and full_index > 0:
            return all_bars[full_index - 1].close
        if index > 0:
            return bars[index - 1].close
        return series.previous_close

    @classmethod
    def _hover_text_lines(
        cls,
        series: ChartSeries,
        bars: tuple[MarketBar, ...],
        index: int,
        current_rsi: float | None = None,
        all_bars: tuple[MarketBar, ...] | None = None,
        full_index: int | None = None,
        rsi_values: tuple[float | None, ...] | None = None,
        nine_turn_counts: tuple[int | None, ...] | None = None,
    ) -> tuple[str, ...]:
        bar = bars[index]
        calculation_bars = all_bars or bars
        calculation_index = index if full_index is None else full_index
        reference_price = cls._hover_reference_price(
            series,
            bars,
            index,
            all_bars=calculation_bars,
            full_index=calculation_index,
        )
        change_percent = (
            None
            if reference_price is None or reference_price <= 0
            else (bar.close - reference_price) / reference_price * 100
        )
        if rsi_values is None:
            rsi_values = calculate_rsi_series(tuple(item.close for item in calculation_bars), 6)
        rsi = rsi_values[calculation_index]
        if rsi is None and calculation_index == len(calculation_bars) - 1:
            rsi = current_rsi
        time_format = (
            "%Y-%m-%d %H:%M:%S"
            if series.period
            in {
                "intraday",
                "five_day",
                "1min",
                "5min",
                "15min",
                "30min",
                "60min",
                "120min",
            }
            else "%Y-%m-%d"
        )
        change_text = "--" if change_percent is None else f"{change_percent:+.2f}%"
        rsi_text = "--" if rsi is None else f"{rsi:.2f}"
        amount = bar.amount
        if amount is None and series.adjustment != "hfq":
            amount = bar.close * bar.volume * 100
        lines = (
            f"时间：{bar.timestamp.strftime(time_format)}",
            f"点位：{bar.close:.3f}",
            f"涨跌：{change_text}",
            f"RSI(6)：{rsi_text}",
            f"成交额：{cls._amount(amount)}",
        )
        if series.period != "year":
            if nine_turn_counts is None:
                nine_turn_counts = calculate_chart_nine_turn_series(calculation_bars, series.period)
            count = nine_turn_counts[calculation_index]
            if count is not None:
                direction = "上涨" if count > 0 else "下跌"
                status = "（形成中）" if calculation_index == len(calculation_bars) - 1 else ""
                lines += (f"九转：{direction} {abs(count)}/9{status}",)
        return lines

    def wheelEvent(self, event: QWheelEvent) -> None:
        if (
            self._data is None
            or self._data.series is None
            or self._data.period in {"intraday", "five_day"}
            or not self._data.series.bars
        ):
            super().wheelEvent(event)
            return
        main_chart, _, _ = self._chart_rectangles()
        anchor_ratio = (
            (event.position().x() - main_chart.left()) / main_chart.width()
            if main_chart.contains(event.position())
            else 1.0
        )
        self._apply_zoom_step(
            self._data.period,
            len(self._data.series.bars),
            zoom_in=event.angleDelta().y() > 0,
            anchor_ratio=anchor_ratio,
        )
        self._mouse_position = None
        self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._close_rect.contains(event.position()):
            self.hide()
            event.accept()
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if event.button() in {
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.RightButton,
        }:
            self._click_press_position = event.position()
            self._click_press_region = self._click_region(event.position())
            self._click_press_button = event.button()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._data is not None
            and self._data.series is not None
            and self._data.period not in {"intraday", "five_day"}
            and self._chart_rectangles()[0].contains(event.position())
        ):
            total_bars = len(self._data.series.bars)
            start, end = self._visible_range(self._data.period, total_bars)
            if (
                end - start < total_bars
                or self._data.period in {"day", "week", "month"}
            ):
                self._pan_start_position = event.position()
                self._pan_start_range = (start, end, total_bars)
                self._is_panning = False
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._pan_start_position is not None
            and self._pan_start_range is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            previous_x = (
                self._pan_last_position.x()
                if self._is_panning and self._pan_last_position is not None
                else self._pan_start_position.x()
            )
            delta_pixels = event.position().x() - self._pan_start_position.x()
            if abs(delta_pixels) >= 3:
                self._is_panning = True
            if self._is_panning:
                self._pan_last_position = QPointF(event.position())
                start, end, total_bars = self._pan_start_range
                new_start, new_end = self._apply_pan_delta(
                    self._data.period,
                    total_bars,
                    start,
                    end,
                    delta_pixels,
                    self._chart_rectangles()[0].width(),
                )
                self._prefetch_chart_history(
                    self._data.period,
                    new_start,
                    new_end,
                    moving_earlier=event.position().x() > previous_x,
                )
                self._mouse_position = None
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
                event.accept()
                return
        self._mouse_position = event.position()
        self.update()
        super().mouseMoveEvent(event)

    def _prefetch_chart_history(
        self, period: str, start: int, end: int, *, moving_earlier: bool
    ) -> None:
        # Fetch before reaching the edge, while the loaded half-screen remains
        # available for dragging. A finished request alone never starts another.
        threshold = min(60, max(1, (end - start) // 2))
        if (
            period in {"day", "week", "month"}
            and moving_earlier
            and start <= threshold
            and self._history_request_period != period
            and period not in self._history_exhausted_periods
        ):
            self._history_request_period = period
            self.history_requested.emit(period)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._pan_start_position is not None:
            was_panning = self._is_panning
            self._pan_start_position = None
            self._pan_start_range = None
            self._is_panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_panning:
                self._clear_click_press()
                event.accept()
                return
        if (
            event.button() == self._click_press_button
            and self._click_press_position is not None
            and self._click_press_region is not None
            and self._click_press_region == self._click_region(event.position())
            and (event.position() - self._click_press_position).manhattanLength() <= 6
        ):
            region = self._click_press_region
            step = 1 if event.button() == Qt.MouseButton.RightButton else -1
            self._clear_click_press()
            if region.startswith("period-tab:"):
                self.period_selected.emit(region.partition(":")[2])
                event.accept()
                return
            if region.startswith("indicator-tab:"):
                self.set_indicator(region.partition(":")[2])
                event.accept()
                return
            if region == "refresh":
                self.refresh_requested.emit()
                event.accept()
                return
            if region == "period":
                self._step_click_period(step)
                event.accept()
                return
            if region == "indicator":
                self._step_indicator(step)
                event.accept()
                return
        self._clear_click_press()
        super().mouseReleaseEvent(event)

    def _click_region(self, position: QPointF) -> str | None:
        if self._refresh_rect.contains(position):
            return "refresh"
        for period, rect in self._period_tab_rects.items():
            if rect.contains(position):
                return f"period-tab:{period}"
        for indicator, rect in self._indicator_button_rects.items():
            if rect.contains(position):
                return f"indicator-tab:{indicator}"
        main_chart, volume_chart, indicator_chart = self._chart_rectangles()
        if main_chart.contains(position):
            return "period"
        if volume_chart.contains(position) or indicator_chart.contains(position):
            return "indicator"
        return None

    def _clear_click_press(self) -> None:
        self._click_press_position = None
        self._click_press_region = None
        self._click_press_button = Qt.MouseButton.NoButton

    def _step_click_period(self, step: int) -> None:
        if self._data is None or step == 0:
            return
        current = self._data.period
        if current in self._CLICK_PERIODS:
            index = self._CLICK_PERIODS.index(current)
            updated_index = max(0, min(index + step, len(self._CLICK_PERIODS) - 1))
            period = self._CLICK_PERIODS[updated_index]
        else:
            period = "day" if step > 0 else "intraday"
        if period != current:
            self.period_selected.emit(period)

    def _step_indicator(self, step: int) -> None:
        if step == 0:
            return
        index = self._INDICATORS.index(self.indicator)
        updated_index = max(0, min(index + step, len(self._INDICATORS) - 1))
        if updated_index != index:
            self._indicator_selector.setCurrentIndex(updated_index)

    def leaveEvent(self, event: QEvent) -> None:
        self._mouse_position = None
        self.update()
        super().leaveEvent(event)

    def event(self, event: QEvent) -> bool:
        if (
            isinstance(event, QHelpEvent)
            and event.type() == QEvent.Type.ToolTip
            and self._sector_info is not None
            and self._sector_info_rect.contains(event.pos())
        ):
            info = self._sector_info
            tooltip = info.tooltip or f"行业：{info.industry or '—'}\n联动：{info.linkage or '暂无明显'}"
            QToolTip.showText(event.globalPos(), tooltip, self, self._sector_info_rect.toAlignedRect())
            return True
        if (
            event.type() is QEvent.Type.WindowDeactivate
            and self._auto_hide_on_focus_loss
            and self.isVisible()
        ):
            self._focus_loss_timer.start()
        return super().event(event)

    def eventFilter(self, watched, event: QEvent) -> bool:
        if self.isVisible():
            # 点击 Windows 桌面或其它应用时没有 Qt 鼠标释放事件，只能依赖应用失活通知。
            if (
                self._auto_hide_on_focus_loss
                and event.type() is QEvent.Type.ApplicationDeactivate
                and QApplication.activePopupWidget() is None
            ):
                self._schedule_hide_after_outside_click()
            if self._auto_hide_on_focus_loss and (
                isinstance(event, QMouseEvent)
                and event.type() == QEvent.Type.MouseButtonRelease
            ):
                self._hide_if_clicked_outside(watched, event)
            if isinstance(event, QKeyEvent):
                if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_PageUp:
                    self.period_step_requested.emit(-1)
                    event.accept()
                    return True
                if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_PageDown:
                    self.period_step_requested.emit(1)
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def _hide_if_clicked_outside(self, watched, event: QMouseEvent) -> None:
        if QApplication.activePopupWidget() is not None:
            self.cancel_pending_outside_click_hide()
            return
        if self._is_popup_widget(watched):
            self.cancel_pending_outside_click_hide()
            return
        global_position = event.globalPosition().toPoint()
        if self.frameGeometry().contains(global_position):
            local_position = self.mapFromGlobal(global_position)
            if self._is_chart_plot_position(local_position):
                self.cancel_pending_outside_click_hide()
                return
        self._schedule_hide_after_outside_click()

    def _is_popup_widget(self, watched) -> bool:
        if not isinstance(watched, QWidget):
            return False
        current = watched
        while current is not None:
            if current.windowType() == Qt.WindowType.Popup:
                return True
            current = current.parentWidget()
        return False

    def _is_chart_plot_position(self, position: QPointF) -> bool:
        """保留图表绘图区和图表控件的交互，其余详情区域用于关闭图表。"""
        point = QPointF(position).toPoint()
        position_f = QPointF(position)
        main_chart, volume_chart, indicator_chart = self._chart_rectangles()
        if any(
            chart.contains(position_f)
            for chart in (main_chart, volume_chart, indicator_chart)
        ):
            return True
        if self._click_region(position_f) is not None:
            return True
        return any(
            widget.isVisible() and widget.geometry().contains(point)
            for widget in (
                self._indicator_selector,
                self._period_selector,
                self._adjustment_selector,
                self._quote_panel_toggle,
            )
        )

    def cancel_pending_outside_click_hide(self) -> None:
        """取消由悬浮条换股动作触发的延迟关闭。"""
        self._outside_click_hide_pending = False

    def _schedule_hide_after_outside_click(self) -> None:
        if self._outside_click_hide_pending:
            return
        self._outside_click_hide_pending = True
        QTimer.singleShot(0, self._hide_after_outside_click)

    def _hide_after_outside_click(self) -> None:
        if not self._outside_click_hide_pending:
            return
        self._outside_click_hide_pending = False
        if self._auto_hide_on_focus_loss and self.isVisible():
            self.hide()

    def _hide_if_inactive(self) -> None:
        if not self._auto_hide_on_focus_loss:
            return
        if QApplication.activePopupWidget() is not None:
            return
        if QApplication.activeWindow() is not self:
            self.hide()

    def _emit_indicator_changed(self) -> None:
        self.indicator_changed.emit(self.indicator)
        self.update()

    def _emit_period_selected(self) -> None:
        self.period_selected.emit(str(self._period_selector.currentData()))

    def _emit_adjustment_selected(self) -> None:
        adjustment = str(self._adjustment_selector.currentData())
        self.set_adjustment(adjustment)
        self.adjustment_selected.emit(adjustment)

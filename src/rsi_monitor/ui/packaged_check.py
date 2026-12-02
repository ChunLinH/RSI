"""Opt-in checks of chart loading and rendering inside the packaged application."""

from collections import deque
from datetime import datetime
import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QRectF, QTimer

from rsi_monitor.market_data.chart_periods import CHART_PERIODS


class PackagedChartCheck(QObject):
    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window = window
        self.directory = directory
        self.symbol = symbol
        self.results = []
        self.cases = deque((mode, period) for mode in ("qfq", "hfq") for period in ("day", "week", "month"))
        self.current = None
        self.history_count = None
        self.nine_turn_markers = ()
        draw_nine_turn = window._intraday_chart._draw_nine_turn

        def capture_nine_turn(*args, **kwargs):
            self.nine_turn_markers = draw_nine_turn(*args, **kwargs)
            return self.nine_turn_markers

        window._intraday_chart._draw_nine_turn = capture_nine_turn
        self.started_at = monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if not any(session.symbol == self.symbol for session in self.window._sessions):
            self.finish(f"验收股票 {self.symbol} 不在现有自选中，未修改清单")
            return
        # All verification state is in memory; user preferences are never saved.
        self.window._preference_saver = None
        self.window._session_saver = None
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.window._intraday_chart.set_auto_hide_on_focus_loss(False)
        self.window._chart_symbol = self.symbol
        self.timer.start()

    def poll(self) -> None:
        try:
            if self.current is None:
                if not self.cases:
                    self.finish()
                    return
                self.current = self.cases.popleft()
                mode, period = self.current
                self.history_count = None
                self.started_at = monotonic()
                self.window._chart_period_index = CHART_PERIODS.index(period)
                self.window._select_chart_adjustment(mode)
                self.window._update_intraday_chart()
                self.window._request_current_chart_series()
                self.window._position_intraday_chart()
                self.window._intraday_chart.show()
                return
            if monotonic() - self.started_at > 60:
                raise RuntimeError(f"图表加载超时：{self.current}")
            mode, period = self.current
            if (self.symbol, period) in self.window._active_chart_requests:
                return
            session = next(session for session in self.window._sessions if session.symbol == self.symbol)
            if session.chart_errors.get(period):
                raise RuntimeError(session.chart_errors[period])
            series = session.chart_series.get(period)
            if series is None or not series.bars:
                raise RuntimeError(f"没有K线：{self.current}")
            if series.adjustment != mode:
                raise RuntimeError(f"复权口径错误：{self.current}")
            if period in {"day", "week"} and self.history_count is None:
                self.history_count = len(series.bars)
                self.window._request_chart_history(period)
                return
            panel = self.window._intraday_chart
            count = len(series.bars)
            panel._zoom_ranges[period] = (0, count if period == "month" else min(count, 80), count)
            self.nine_turn_markers = ()
            panel.repaint()
            filename = f"{self.symbol}-{period}-{mode}.png"
            if not panel.isVisible() or not panel.grab().save(str(self.directory / filename)):
                raise RuntimeError(f"正式程序图表截图失败：{filename}")
            if panel._price_spread_rect.isEmpty():
                raise RuntimeError(f"区间统计未绘制：{filename}")
            self.results.append({
                "symbol": self.symbol, "period": period, "adjustment": mode,
                "bars": count, "history_added": count - self.history_count if self.history_count is not None else None,
                "minimum": min(bar.low for bar in series.bars),
                "maximum": max(bar.high for bar in series.bars),
                "statistics": panel._price_spread_lines,
                "adjusted_latest_price": series.adjusted_latest_price,
                "nine_turn_markers": [
                    {"bar_index": index, "count": value,
                     "bounds": [rect.x(), rect.y(), rect.width(), rect.height()]}
                    for index, value, rect in self.nine_turn_markers
                ],
                "image": filename,
            })
            self.current = None
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        report = {"finished_at": datetime.now().astimezone().isoformat(),
                  "passed": error is None, "error": error, "charts": self.results}
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_chart_check(window, directory: str, symbol: str) -> None:
    check = PackagedChartCheck(window, Path(directory), symbol)
    window._packaged_chart_check = check
    QTimer.singleShot(0, check.start)


class _AxisPainter:
    def __init__(self, painter, labels) -> None:
        self.painter, self.labels = painter, labels

    def __getattr__(self, name):
        return getattr(self.painter, name)

    def drawText(self, rect, flags, text) -> None:
        bounds = self.painter.boundingRect(rect, flags, text)
        self.labels.append({
            "text": text, "font": self.painter.font().toString(),
            "text_width": self.painter.fontMetrics().horizontalAdvance(text),
            "rect": [rect.x(), rect.y(), rect.width(), rect.height()],
            "bounds": [bounds.x(), bounds.y(), bounds.width(), bounds.height()],
        })
        self.painter.drawText(rect, flags, text)


class PackagedAxisCheck(QObject):
    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window, self.directory, self.symbol = window, directory, symbol
        self.panel = window._intraday_chart
        self.before = self.definitions()
        self.periods = deque(("intraday", "day", "week", "month"))
        self.period = None
        self.results, self.labels = [], []
        self.finished = False
        self.started_at = monotonic()
        self.draw_price_labels = self.panel._draw_price_labels
        self.panel._draw_price_labels = self.capture_price_labels
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold)
                for s in self.window._sessions]

    def capture_price_labels(self, painter, *args) -> None:
        self.draw_price_labels(_AxisPainter(painter, self.labels), *args)

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = self.window._session_saver = None
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.panel.set_auto_hide_on_focus_loss(False)
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window._select_chart_adjustment("qfq")
        self.window._open_speed_stock_chart(self.symbol)
        self.timer.start()

    def capture_states(self, series) -> None:
        for collapsed in (False, True):
            self.panel.set_quote_panel_collapsed(collapsed)
            self.panel._mouse_position = None
            self.labels.clear()
            image = self.panel.grab()
            charts = self.panel._chart_rectangles()
            if len({rect.left() for rect in charts}) != 1:
                raise RuntimeError("价格、成交量和指标图未左侧对齐")
            if not self.labels:
                raise RuntimeError("正式图表未绘制价格刻度")
            viewport = QRectF(self.panel.rect())
            for label in self.labels:
                rect, bounds = QRectF(*label["rect"]), QRectF(*label["bounds"])
                if not viewport.contains(rect) or not viewport.contains(bounds):
                    raise RuntimeError(f"刻度超出窗口：{label['text']}")
                if max(rect.right(), bounds.right()) > self.panel._MAIN_CARD_WIDTH:
                    raise RuntimeError(f"刻度超出主图卡片：{label['text']}")
                if label["text_width"] > rect.width() + .5 or not rect.adjusted(-.5, -.5, .5, .5).contains(bounds):
                    raise RuntimeError(f"刻度文本框不足以完整显示：{label['text']}")
            state = "collapsed" if collapsed else "expanded"
            filename = f"{self.symbol}-{self.period}-{state}-axis.png"
            if not self.panel.isVisible() or not image.save(str(self.directory / filename)):
                raise RuntimeError("正式程序轴刻度截图失败")
            self.results.append({
                "period": self.period, "adjustment": series.adjustment,
                "collapsed": collapsed, "bars": len(series.bars),
                "chart_left": charts[0].left(), "labels": list(self.labels), "image": filename,
            })

    def poll(self) -> None:
        try:
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if self.period is None:
                if not self.periods:
                    self.finish()
                    return
                self.period = self.periods.popleft()
                self.started_at = monotonic()
                self.window._chart_period_index = CHART_PERIODS.index(self.period)
                self.window._update_intraday_chart()
                self.window._request_current_chart_series()
                self.window._position_intraday_chart()
                self.panel.show()
                return
            if monotonic() - self.started_at > 60:
                raise RuntimeError(f"轴刻度验收超时：{self.period}")
            if (self.symbol, self.period) in self.window._active_chart_requests:
                return
            session = self.window._chart_session_for_symbol(self.symbol)
            if session is None or session.chart_errors.get(self.period):
                raise RuntimeError("图表会话丢失或行情请求失败")
            series = session.chart_series.get(self.period)
            if series is None or not series.bars or series.is_stale or series.adjustment != "qfq":
                raise RuntimeError(f"未加载真实前复权图表：{self.period}")
            data = self.panel._data
            if data is None or data.symbol != self.symbol or data.period != self.period or data.series is None or data.series.bars is not series.bars:
                raise RuntimeError("正式图表未显示当前验收周期")
            self.capture_states(series)
            self.period = None
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        self.panel._draw_price_labels = self.draw_price_labels
        unchanged = self.definitions() == self.before
        report = {"finished_at": datetime.now().astimezone().isoformat(),
                  "passed": error is None and unchanged and len(self.results) == 8,
                  "error": error, "symbol": self.symbol,
                  "watchlist_unchanged": unchanged, "watchlist_count": len(self.before),
                  "charts": self.results}
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_axis_check(window, directory: str, symbol: str = "000001") -> None:
    check = PackagedAxisCheck(window, Path(directory), symbol)
    window._packaged_axis_check = check
    QTimer.singleShot(0, check.start)


class PackagedZoomLayoutCheck(QObject):
    """Verify the deep K-line zoom layout in the packaged application."""

    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window, self.directory, self.symbol = window, directory, symbol
        self.panel = window._intraday_chart
        self.before = [
            (s.symbol, s.period, s.buy_threshold, s.sell_threshold)
            for s in window._sessions
        ]
        self.periods = deque(("day", "week", "month"))
        self.period = None
        self.results = []
        self.finished = False
        self.started_at = monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.poll)

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = None
        self.window._session_saver = None
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.panel.set_auto_hide_on_focus_loss(False)
        self.window._select_chart_adjustment("qfq")
        self.window._open_speed_stock_chart(self.symbol)
        self.timer.start()

    def poll(self) -> None:
        try:
            definitions = [
                (s.symbol, s.period, s.buy_threshold, s.sell_threshold)
                for s in self.window._sessions
            ]
            if definitions != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if self.period is None:
                if not self.periods:
                    self.finish()
                    return
                self.period = self.periods.popleft()
                self.started_at = monotonic()
                self.window._chart_period_index = CHART_PERIODS.index(self.period)
                self.window._update_intraday_chart()
                self.window._request_current_chart_series()
                self.window._position_intraday_chart()
                self.panel.show()
                return
            if monotonic() - self.started_at > 60:
                raise RuntimeError(f"深度缩放验收超时：{self.period}")
            if (self.symbol, self.period) in self.window._active_chart_requests:
                return
            session = self.window._chart_session_for_symbol(self.symbol)
            series = None if session is None else session.chart_series.get(self.period)
            if session is None or session.chart_errors.get(self.period):
                raise RuntimeError(f"图表请求失败：{self.period}")
            if series is None or len(series.bars) < 20 or series.is_stale or series.adjustment != "qfq":
                raise RuntimeError(f"没有足够的真实前复权K线：{self.period}")
            if self.panel._data is None or self.panel._data.series is None:
                raise RuntimeError(f"正式图表没有显示：{self.period}")
            self.panel._zoom_ranges.pop(self.period, None)
            normal = self.panel._chart_rectangles()
            normal_image = self.panel.grab()
            deep_start = len(series.bars) - 20
            self.panel._zoom_ranges[self.period] = (deep_start, len(series.bars), len(series.bars))
            deep = self.panel._chart_rectangles()
            start, end = self.panel._visible_range(self.period, len(series.bars))
            bars = series.bars[start:end]
            positions = self.panel._bar_x_positions(deep[0], bars, self.period)
            body_width = self.panel._bar_body_width(deep[0], positions, len(bars))
            filename = f"{self.symbol}-{self.period}-20-bars.png"
            if not self.panel.isVisible() or not self.panel.grab().save(str(self.directory / filename)):
                raise RuntimeError(f"深度缩放截图失败：{self.period}")
            if len(bars) != 20 or deep[0].height() <= normal[0].height() * 1.1:
                raise RuntimeError(f"价格主图没有纵向放大：{self.period}")
            if body_width > 10.5 or deep[1].height() <= 0 or deep[2].height() <= 0:
                raise RuntimeError(f"深度缩放布局比例异常：{self.period}")
            self.results.append({
                "symbol": self.symbol,
                "period": self.period,
                "bars": len(bars),
                "normal_price_height": normal[0].height(),
                "deep_price_height": deep[0].height(),
                "body_width": body_width,
                "volume_height": deep[1].height(),
                "indicator_height": deep[2].height(),
                "image": filename,
            })
            self.period = None
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        unchanged = [
            (s.symbol, s.period, s.buy_threshold, s.sell_threshold)
            for s in self.window._sessions
        ] == self.before
        report = {
            "finished_at": datetime.now().astimezone().isoformat(),
            "passed": error is None and unchanged and len(self.results) == 3,
            "error": error,
            "watchlist_unchanged": unchanged,
            "watchlist_count": len(self.before),
            "charts": self.results,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.window.quit_application()


def start_packaged_zoom_layout_check(window, directory: str, symbol: str = "300604") -> None:
    check = PackagedZoomLayoutCheck(window, Path(directory), symbol)
    window._packaged_zoom_layout_check = check
    QTimer.singleShot(0, check.start)

"""Opt-in checks of historical turnover in the real packaged chart UI."""

from collections import deque
from datetime import date, datetime
import json
from math import isclose, isfinite
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from rsi_monitor.market_data.chart_periods import CHART_PERIODS


class PackagedTurnoverCheck(QObject):
    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window = window
        self.panel = window._intraday_chart
        self.directory = directory
        self.symbol = symbol
        self.before = self.definitions()
        self.cases = deque(
            (mode, period)
            for mode in ("qfq", "hfq")
            for period in ("day", "week", "month")
        )
        self.current = None
        self.results = []
        self.default_adjustment = window._chart_adjustment
        self.controls = None
        self.drawn_rows = []
        self.finished = False
        self.started_at = monotonic()
        self.draw_overview_row = self.panel._draw_overview_row
        self.panel._draw_overview_row = self.capture_overview_row
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [
            (session.symbol, session.period, session.buy_threshold, session.sell_threshold)
            for session in self.window._sessions
        ]

    def capture_overview_row(self, painter, panel, row_y, *values):
        self.drawn_rows.append(values)
        self.draw_overview_row(painter, panel, row_y, *values)

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        # Verification changes only in-memory display state, never user data.
        self.window._preference_saver = None
        self.window._session_saver = None
        if self.default_adjustment != "qfq" or self.panel.adjustment != "qfq":
            self.finish("正式程序未默认使用前复权")
            return
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.panel.set_auto_hide_on_focus_loss(False)
        self.panel.set_quote_panel_collapsed(False)
        if not self.window.isVisible() or not self.window.grab().save(
            str(self.directory / "main-window.png")
        ):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window._open_speed_stock_chart(self.symbol)
        self.timer.start()

    def select_historical_bar(self, series, quote):
        candidates = [
            index for index, bar in enumerate(series.bars[:-1])
            if bar.turnover_rate is not None
            and isfinite(bar.turnover_rate)
            and bar.turnover_rate >= 0
        ]
        if not candidates:
            raise RuntimeError(f"历史换手率为空：{self.current}")
        if series.period == "day":
            preferred = next(
                (index for index in candidates
                 if series.bars[index].timestamp.date() == date(2026, 10, 27)),
                None,
            )
            if preferred is not None:
                return preferred
        live_turnover = quote.turnover_rate if quote is not None else None
        return next(
            (index for index in reversed(candidates)
             if live_turnover is None
             or not isclose(series.bars[index].turnover_rate, live_turnover, abs_tol=.005)),
            candidates[-1],
        )

    def hover_and_capture(self, series, quote) -> None:
        mode, period = self.current
        index = self.select_historical_bar(series, quote)
        bar = series.bars[index]
        count = len(series.bars)
        visible = min(90, count)
        start = min(max(0, index - visible // 2), count - visible)
        end = start + visible
        self.panel._zoom_ranges[period] = (start, end, count)
        chart = self.panel._chart_rectangles()[0]
        positions = self.panel._bar_x_positions(chart, series.bars[start:end], period)
        pointer = QPointF(positions[index - start], chart.center().y())
        event = QMouseEvent(
            QEvent.Type.MouseMove,
            pointer,
            QPointF(self.panel.mapToGlobal(pointer.toPoint())),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(self.panel, event)
        selection = self.panel._overview_bar_selection(self.panel._data, chart)
        if selection is None or selection[0].timestamp != bar.timestamp:
            raise RuntimeError("鼠标未选中预期的历史K线")
        self.drawn_rows.clear()
        pixmap = self.panel.grab()
        turnover_row = next(
            (row for row in self.drawn_rows if row[0] == "换手率"), None
        )
        if turnover_row is None:
            raise RuntimeError("正式程序没有绘制历史换手率行")
        text = turnover_row[1]
        try:
            displayed = float(text.removesuffix("%"))
        except ValueError as error:
            raise RuntimeError(f"历史换手率显示无效：{text}") from error
        if not text.endswith("%") or not isclose(displayed, bar.turnover_rate, abs_tol=.0051):
            raise RuntimeError(f"历史换手率显示与所选K线不一致：{text} / {bar.turnover_rate}")
        filename = f"{self.symbol}-{period}-{mode}-turnover.png"
        if not self.panel.isVisible() or not pixmap.save(str(self.directory / filename)):
            raise RuntimeError(f"正式程序图表截图失败：{filename}")
        self.results.append({
            "symbol": self.symbol,
            "period": period,
            "adjustment": mode,
            "bars": count,
            "selected_timestamp": bar.timestamp.isoformat(),
            "selected_index": index,
            "historical_turnover_rate": bar.turnover_rate,
            "displayed_turnover": text,
            "latest_quote_turnover_rate": quote.turnover_rate if quote is not None else None,
            "turnover_row": turnover_row,
            "is_stale": series.is_stale,
            "image": filename,
        })

    def check_controls(self) -> None:
        button = self.panel._quote_panel_toggle
        expanded_key = button.icon().cacheKey()
        if button.icon().isNull():
            raise RuntimeError("详情栏展开/收起图标为空")
        states = []
        for collapsed, width, tooltip, filename in (
            (True, 720, "展开右侧行情详情", "controls-collapsed.png"),
            (False, 960, "收起右侧行情详情", "controls-expanded.png"),
        ):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            if self.panel.quote_panel_collapsed != collapsed or self.panel.width() != width:
                raise RuntimeError("点击详情栏图标后宽度或展开状态错误")
            if button.toolTip() != tooltip:
                raise RuntimeError("详情栏图标提示没有随展开状态变化")
            if button.icon().isNull():
                raise RuntimeError("切换后详情栏图标为空")
            icon_key = button.icon().cacheKey()
            if collapsed and icon_key == expanded_key or not collapsed and icon_key != expanded_key:
                raise RuntimeError("详情栏图标没有随展开状态变化")
            if not self.panel.isVisible() or not self.panel.grab().save(str(self.directory / filename)):
                raise RuntimeError("切换详情栏后图表不可见或截图失败")
            states.append({"collapsed": collapsed, "width": self.panel.width(),
                           "tooltip": button.toolTip(), "icon_key": icon_key,
                           "chart_visible": self.panel.isVisible(), "image": filename})
        self.controls = states

    def poll(self) -> None:
        try:
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if self.current is None:
                if not self.cases:
                    self.finish()
                    return
                self.current = self.cases.popleft()
                mode, period = self.current
                self.started_at = monotonic()
                self.window._chart_period_index = CHART_PERIODS.index(period)
                self.window._select_chart_adjustment(mode)
                self.window._update_intraday_chart()
                self.window._request_current_chart_series()
                self.window._position_intraday_chart()
                self.panel.show()
                return
            if monotonic() - self.started_at > 60:
                raise RuntimeError(f"历史换手率验收超时：{self.current}")
            mode, period = self.current
            if (self.symbol, period) in self.window._active_chart_requests:
                return
            session = self.window._chart_session_for_symbol(self.symbol)
            if session is None:
                raise RuntimeError("验收图表会话丢失")
            if session.chart_errors.get(period):
                raise RuntimeError(session.chart_errors[period])
            series = session.chart_series.get(period)
            if series is None or not series.bars:
                raise RuntimeError(f"没有真实K线数据：{self.current}")
            if series.is_stale:
                raise RuntimeError(f"行情源失败，实际使用了缓存：{self.current}")
            if series.adjustment != mode:
                raise RuntimeError(f"复权口径错误：{self.current}")
            data = self.panel._data
            if (
                data is None or data.symbol != self.symbol or data.period != period
                or data.series is None or data.series.bars is not series.bars
                or data.series.adjustment != mode
            ):
                raise RuntimeError("正式图表没有显示当前请求的K线")
            self.hover_and_capture(series, session.quote)
            if self.controls is None:
                self.check_controls()
            self.current = None
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        self.panel._draw_overview_row = self.draw_overview_row
        unchanged = self.definitions() == self.before
        report = {
            "finished_at": datetime.now().astimezone().isoformat(),
            "passed": error is None and unchanged and len(self.results) == 6 and self.controls is not None,
            "error": error,
            "default_adjustment": self.default_adjustment,
            "controls": self.controls,
            "watchlist_unchanged": unchanged,
            "watchlist_count": len(self.before),
            "charts": self.results,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.window.quit_application()


def start_packaged_turnover_check(window, directory: str, symbol: str = "159558") -> None:
    check = PackagedTurnoverCheck(window, Path(directory), symbol)
    window._packaged_turnover_check = check
    QTimer.singleShot(0, check.start)

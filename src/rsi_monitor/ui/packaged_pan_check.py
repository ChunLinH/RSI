"""Opt-in checks of real history loading during a held chart drag."""

from collections import deque
from datetime import datetime
import json
from math import ceil
from pathlib import Path
from statistics import median
from time import monotonic, perf_counter

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication


class PackagedPanCheck(QObject):
    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window = window
        self.panel = window._intraday_chart
        self.directory = directory
        self.symbol = symbol
        self.periods = deque(("day", "week", "month"))
        self.period = None
        self.state = "next"
        self.finished = False
        self.before = self.definitions()
        self.results = []
        self.pointer = None
        self.frames = []
        self.capture = None
        self.requested = False
        self.pending_moves = 0
        self.followup_moves = 0
        self.case_started = monotonic()
        self.prepend_history = self.panel.prepend_history
        self.panel.prepend_history = self.capture_prepend
        self.panel.history_requested.connect(self.history_requested)
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold)
                for s in self.window._sessions]

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = None
        self.window._session_saver = None
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.panel.set_auto_hide_on_focus_loss(False)
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        # A temporary preview session does not add a stock to the watchlist.
        self.window._open_speed_stock_chart(self.symbol)
        self.timer.start()

    def current_series(self):
        session = self.window._chart_session_for_symbol(self.symbol)
        if session is None:
            raise RuntimeError("验收图表会话丢失")
        if session.chart_errors.get(self.period):
            raise RuntimeError(session.chart_errors[self.period])
        return session.chart_series.get(self.period)

    @staticmethod
    def visible_dates(series, bounds):
        start, end, _ = bounds
        bars = series.bars[start:end]
        if not bars:
            raise RuntimeError("拖动后可视K线为空")
        return (bars[0].timestamp.isoformat(), bars[-1].timestamp.isoformat())

    def history_requested(self, period: str) -> None:
        if period == self.period and self.state in {"drag", "waiting-history"}:
            self.requested = True
            self.requested_at = monotonic()

    def capture_prepend(self, period: str, added_count: int, exhausted: bool = False) -> None:
        if period != self.period or not self.requested:
            self.prepend_history(period, added_count, exhausted)
            return
        old_series = self.panel._data.series
        old_bounds = self.panel._zoom_ranges[period]
        old_dates = self.visible_dates(old_series, old_bounds)
        was_panning = self.panel._is_panning
        filename = f"{self.symbol}-{period}-before-history.png"
        self.panel.grab().save(str(self.directory / filename))
        self.prepend_history(period, added_count, exhausted)
        new_series = self.current_series()
        new_bounds = self.panel._zoom_ranges[period]
        self.capture = {
            "before_bars": len(old_series.bars),
            "after_bars": len(new_series.bars),
            "history_added": added_count,
            "before_range": old_bounds,
            "after_range": new_bounds,
            "before_dates": old_dates,
            "after_dates": self.visible_dates(new_series, new_bounds),
            "drag_active_before": was_panning,
            "drag_active_after": self.panel._is_panning and self.panel._pan_start_range is not None,
            "request_elapsed_ms": round((monotonic() - self.requested_at) * 1000, 3),
            "before_image": filename,
        }

    def mouse_event(self, event_type, position):
        released = event_type == QEvent.Type.MouseButtonRelease
        button = Qt.MouseButton.NoButton if event_type == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
        event = QMouseEvent(
            event_type, position, QPointF(self.panel.mapToGlobal(position.toPoint())),
            button, Qt.MouseButton.NoButton if released else Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(self.panel, event)

    def move(self, pixels: float) -> None:
        self.pointer = QPointF(self.pointer.x() + pixels, self.pointer.y())
        started = perf_counter()
        self.mouse_event(QEvent.Type.MouseMove, self.pointer)
        self.panel.grab()
        self.frames.append((perf_counter() - started) * 1000)

    def poll(self) -> None:
        try:
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if monotonic() - self.case_started > 120:
                raise RuntimeError(f"拖动历史验收超时：{self.period} / {self.state}")
            if self.state == "next":
                if not self.periods:
                    self.finish()
                    return
                self.period = self.periods.popleft()
                self.frames = []
                self.capture = None
                self.requested = False
                self.pending_moves = self.followup_moves = 0
                self.case_started = monotonic()
                self.window._select_chart_period(self.period)
                self.panel.show()
                self.state = "loading"
                return
            if self.state == "loading":
                if (self.symbol, self.period) in self.window._active_chart_requests:
                    return
                series = self.current_series()
                if series is None or not series.bars:
                    raise RuntimeError(f"{self.period} 没有实际图表数据")
                count = len(series.bars)
                visible = min(80, count)
                start = min(70, count - visible)
                self.panel._zoom_ranges[self.period] = (start, start + visible, count)
                chart = self.panel._chart_rectangles()[0]
                self.pointer = QPointF(chart.left() + 40, chart.center().y())
                self.panel.repaint()
                self.mouse_event(QEvent.Type.MouseButtonPress, self.pointer)
                self.state = "drag"
                return
            if self.state == "drag":
                chart = self.panel._chart_rectangles()[0]
                if self.pointer.x() > chart.right() - 15:
                    raise RuntimeError("拖动到左侧历史区域未触发后台加载")
                self.move(6)
                if self.requested:
                    self.state = "waiting-history"
                return
            if self.state == "waiting-history":
                if self.capture is None:
                    if (self.symbol, self.period) not in self.window._active_chart_requests:
                        raise RuntimeError("历史请求结束但没有补入K线")
                    # Continue sending held-button movement while the network
                    # worker runs, without exhausting the remaining viewport.
                    self.move(0.25)
                    self.pending_moves += 1
                    return
                if self.capture["history_added"] <= 0:
                    raise RuntimeError(f"{self.period} 未取得更早的真实K线")
                if self.capture["before_dates"] != self.capture["after_dates"]:
                    raise RuntimeError("补入旧K线改变了当前可见日期")
                if not (self.capture["drag_active_before"] and self.capture["drag_active_after"]):
                    raise RuntimeError("历史返回中断了尚未松手的拖动")
                self.state = "continue-drag"
                self.after_start = self.panel._zoom_ranges[self.period][0]
                return
            if self.state == "continue-drag":
                self.move(8)
                self.followup_moves += 1
                if self.followup_moves < 8:
                    return
                if self.panel._zoom_ranges[self.period][0] >= self.after_start:
                    raise RuntimeError("历史返回后继续拖动没有移动K线")
                self.mouse_event(QEvent.Type.MouseButtonRelease, self.pointer)
                if self.panel._is_panning:
                    raise RuntimeError("松手后拖动状态未结束")
                filename = f"{self.symbol}-{self.period}-after-history.png"
                if not self.panel.isVisible() or not self.panel.grab().save(str(self.directory / filename)):
                    raise RuntimeError("正式程序图表截图失败")
                ordered = sorted(self.frames)
                self.results.append({
                    "symbol": self.symbol, "period": self.period,
                    "adjustment": self.panel.adjustment,
                    **self.capture,
                    "pending_drag_frames": self.pending_moves,
                    "continued_drag_frames": self.followup_moves,
                    "render_frames": len(self.frames),
                    "render_median_ms": round(median(self.frames), 3),
                    "render_p95_ms": round(ordered[max(0, ceil(len(ordered) * .95) - 1)], 3),
                    "render_max_ms": round(max(self.frames), 3),
                    "after_image": filename,
                })
                self.state = "next"
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        if self.pointer is not None and self.panel._pan_start_position is not None:
            self.mouse_event(QEvent.Type.MouseButtonRelease, self.pointer)
        self.panel.prepend_history = self.prepend_history
        self.panel.history_requested.disconnect(self.history_requested)
        unchanged = self.definitions() == self.before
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


def start_packaged_pan_check(window, directory: str, symbol: str = "600000") -> None:
    check = PackagedPanCheck(window, Path(directory), symbol)
    window._packaged_pan_check = check
    QTimer.singleShot(0, check.start)

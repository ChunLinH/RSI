"""Opt-in verification of live ranking clicks in the packaged application."""

from datetime import datetime
import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtTest import QTest


class PackagedSpeedRankingCheck(QObject):
    def __init__(self, window, directory: Path, extra_symbol: str | None = None) -> None:
        super().__init__(window)
        self.window = window
        self.directory = directory
        self.extra_symbol = extra_symbol
        self.started_at = monotonic()
        self.state = "ranking"
        self.clicked_symbol = None
        self.results = []
        self.nine_turn_markers = ()
        draw_nine_turn = window._intraday_chart._draw_nine_turn

        def capture_nine_turn(*args, **kwargs):
            self.nine_turn_markers = draw_nine_turn(*args, **kwargs)
            return self.nine_turn_markers

        window._intraday_chart._draw_nine_turn = capture_nine_turn
        self.before = self.definitions()
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in self.window._sessions]

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = None
        self.window._session_saver = None
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.window._intraday_chart.set_auto_hide_on_focus_loss(False)
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window._show_mini_overlay()
        self.window._queue_speed_ranking_update()
        self.timer.start()

    def click_company(self, exclude=None) -> str:
        buttons = self.window._mini_overlay._speed_buttons
        watchlist = {row[0] for row in self.before}
        candidates = [b for b in buttons if b.property("speedSymbol") and b.property("speedSymbol") != exclude]
        if not candidates:
            raise RuntimeError("涨速榜没有可点击的公司")
        button = next((b for b in candidates if b.property("speedSymbol") not in watchlist), candidates[0])
        symbol = button.property("speedSymbol")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        if self.window._chart_symbol != symbol or self.window._current_chart_period != "intraday":
            raise RuntimeError("点击公司名称未打开对应分时图")
        return symbol

    def loaded_series(self, period):
        symbol = self.clicked_symbol
        if (symbol, period) in self.window._active_chart_requests:
            return None
        session = self.window._chart_session_for_symbol(symbol)
        if session is None:
            raise RuntimeError("点选公司的图表会话丢失")
        if session.chart_errors.get(period):
            raise RuntimeError(session.chart_errors[period])
        series = session.chart_series.get(period)
        if series is None or not series.bars:
            raise RuntimeError(f"{symbol} {period} 没有实际图表数据")
        panel = self.window._intraday_chart
        if not panel.isVisible() or panel._data is None or panel._data.symbol != symbol:
            raise RuntimeError("图表窗口未显示正确股票")
        return series

    def save_chart(self, series, suffix):
        panel = self.window._intraday_chart
        self.nine_turn_markers = ()
        panel.repaint()
        filename = f"{self.clicked_symbol}-{suffix}.png"
        if not panel.grab().save(str(self.directory / filename)):
            raise RuntimeError("正式程序图表截图失败")
        self.results.append({"symbol": self.clicked_symbol, "period": series.period,
                             "bars": len(series.bars), "image": filename,
                             "nine_turn_markers": [
                                 {"bar_index": index, "count": count}
                                 for index, count, _ in self.nine_turn_markers
                             ],
                             "temporary": self.clicked_symbol not in {row[0] for row in self.before}})

    def poll(self) -> None:
        try:
            if monotonic() - self.started_at > 90:
                raise RuntimeError(f"涨速点击验收超时：{self.state}")
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if self.state == "ranking":
                snapshot = self.window._speed_ranking
                if snapshot is None or len(snapshot.entries) < 2:
                    return
                if any(not entry.symbol.startswith(("00", "30", "60")) for entry in snapshot.entries):
                    raise RuntimeError("涨速榜混入主板/创业板以外的股票")
                overlay = self.window._mini_overlay
                if overlay._speed_line.height() != 22:
                    raise RuntimeError("涨速行不是22px紧凑布局")
                if not overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
                    raise RuntimeError("悬浮窗未启用透明背景")
                if not overlay.grab().save(str(self.directory / "overlay.png")):
                    raise RuntimeError("悬浮窗截图失败")
                self.clicked_symbol = self.click_company()
                self.state = "first-intraday"
            elif self.state == "first-intraday":
                series = self.loaded_series("intraday")
                if series is None:
                    return
                self.save_chart(series, "first-intraday")
                self.window._select_chart_period("day")
                self.state = "day"
            elif self.state == "day":
                series = self.loaded_series("day")
                if series is None:
                    return
                self.save_chart(series, "day")
                self.clicked_symbol = self.click_company(exclude=self.clicked_symbol)
                self.state = "second-intraday"
            elif self.state == "second-intraday":
                series = self.loaded_series("intraday")
                if series is None:
                    return
                self.save_chart(series, "second-intraday")
                if self.extra_symbol:
                    self.clicked_symbol = self.extra_symbol
                    self.window._open_speed_stock_chart(self.extra_symbol)
                    self.state = "extra-intraday"
                else:
                    self.finish()
            elif self.state == "extra-intraday":
                series = self.loaded_series("intraday")
                if series is None:
                    return
                self.save_chart(series, "extra-intraday")
                self.window._select_chart_period("five_day")
                self.state = "extra-five-day"
            elif self.state == "extra-five-day":
                series = self.loaded_series("five_day")
                if series is None:
                    return
                self.save_chart(series, "extra-five-day")
                self.window._select_chart_period("5min")
                self.state = "extra-five-minute"
            elif self.state == "extra-five-minute":
                series = self.loaded_series("5min")
                if series is None:
                    return
                self.save_chart(series, "extra-five-minute")
                self.finish()
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        snapshot = self.window._speed_ranking
        unchanged = self.definitions() == self.before
        report = {
            "finished_at": datetime.now().astimezone().isoformat(),
            "passed": error is None and unchanged, "error": error,
            "watchlist_unchanged": unchanged, "watchlist_count": len(self.before),
            "ranking_scope": "沪深主板和创业板",
            "charts": self.results,
            "ranking": [{"symbol": e.symbol, "name": e.name, "speed_percent": e.speed_percent,
                         "quote_time": e.quote_time.isoformat() if e.quote_time else None}
                        for e in snapshot.entries] if snapshot else [],
        }
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_speed_check(window, directory: str, extra_symbol: str | None = None) -> None:
    check = PackagedSpeedRankingCheck(window, Path(directory), extra_symbol)
    window._packaged_speed_check = check
    QTimer.singleShot(0, check.start)

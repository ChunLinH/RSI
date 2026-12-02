"""Opt-in checks of auction controls and real intraday charts in the EXE."""

from collections import deque
from datetime import datetime, timedelta
import json
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from PySide6.QtCore import QObject, QTimer


class PackagedAuctionCheck(QObject):
    def __init__(self, window, directory: Path, symbol: str) -> None:
        super().__init__(window)
        self.window = window
        self.panel = window._intraday_chart
        self.directory = directory
        self.symbol = symbol
        self.before = self.definitions()
        self.auction_action = window._show_call_auction_action
        self.original_checked = self.auction_action.isChecked()
        day = datetime.now(ZoneInfo("Asia/Shanghai")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self.cases = deque((
            (day.replace(hour=8, minute=59, second=59), False),
            (day.replace(hour=9), True),
            (day.replace(hour=9, minute=29, second=59), True),
            (day.replace(hour=9, minute=30), False),
            (day.replace(hour=14), False),
            ((day + timedelta(days=1)).replace(hour=9), True),
        ))
        self.current = None
        self.results = []
        self.finished = False
        self.started_at = monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [
            (s.symbol, s.period, s.buy_threshold, s.sell_threshold)
            for s in self.window._sessions
        ]

    def set_checked(self, checked: bool) -> None:
        blocked = self.auction_action.blockSignals(True)
        self.auction_action.setChecked(checked)
        self.auction_action.blockSignals(blocked)

    def start(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            # Simulated times affect this window only, never the system clock.
            self.window._preference_saver = None
            self.window._session_saver = None
            self.window.stop_monitoring()
            self.window._chart_refresh_timer.stop()
            self.window._call_auction_timer.stop()
            self.panel.set_auto_hide_on_focus_loss(False)
            if not self.window.isVisible():
                raise RuntimeError("正式程序主窗口未正常打开")
            self.set_checked(True)
            self.window._open_speed_stock_chart(self.symbol)
            self.timer.start()
        except Exception as error:
            self.finish(str(error))

    def poll(self) -> None:
        try:
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            if monotonic() - self.started_at > 60:
                raise RuntimeError("竞价时段与分时图验收超时")
            if (self.symbol, "intraday") in self.window._active_chart_requests:
                return
            session = self.window._chart_session_for_symbol(self.symbol)
            series = None if session is None else session.chart_series.get("intraday")
            if session is None or session.chart_errors.get("intraday"):
                raise RuntimeError("真实分时行情请求失败")
            if series is None or not series.bars or series.is_stale:
                raise RuntimeError("正式图表没有有效的真实分时行情")
            if self.current is None:
                if not self.cases:
                    self.finish()
                    return
                self.current = self.cases.popleft()
                now, _ = self.current
                self.window._update_call_auction_visibility(now)
                self.window._update_intraday_chart()
                return
            now, expected = self.current
            action_visible = self.auction_action.isVisible()
            data = self.panel._data
            if (action_visible != expected
                    or self.window._call_auction_time_active != expected
                    or data is None or data.show_call_auction != expected):
                raise RuntimeError(f"模拟时间 {now.isoformat()} 的竞价显隐不正确")
            if not self.auction_action.isChecked() or not self.panel.isVisible():
                raise RuntimeError("竞价偏好或分时图显示状态异常")
            prefix = now.strftime("%Y%m%d-%H%M%S")
            images = []
            if now.hour == 9 and now.minute in {0, 30}:
                for suffix, widget in (("main", self.window), ("intraday", self.panel)):
                    filename = f"{prefix}-{suffix}.png"
                    if not widget.grab().save(str(self.directory / filename)):
                        raise RuntimeError(f"正式程序截图失败：{filename}")
                    images.append(filename)
            self.results.append({
                "simulated_beijing_time": now.isoformat(),
                "expected_visible": expected,
                "menu_action_visible": action_visible,
                "chart_show_call_auction": data.show_call_auction,
                "symbol": self.symbol,
                "regular_bars": len(series.bars),
                "last_bar_time": series.bars[-1].timestamp.isoformat(),
                "images": images,
            })
            self.current = None
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        self.set_checked(self.original_checked)
        unchanged = self.definitions() == self.before
        report = {
            "finished_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            "passed": error is None and unchanged and len(self.results) == 6,
            "error": error,
            "time_verification": "模拟北京时间边界；系统时钟未修改；分时行情为实际获取",
            "watchlist_unchanged": unchanged,
            "watchlist_count": len(self.before),
            "auction_preference_unchanged": self.auction_action.isChecked() == self.original_checked,
            "cases": self.results,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.window.quit_application()


def start_packaged_auction_check(window, directory: str, symbol: str = "300604") -> None:
    check = PackagedAuctionCheck(window, Path(directory), symbol)
    window._packaged_auction_check = check
    QTimer.singleShot(0, check.start)

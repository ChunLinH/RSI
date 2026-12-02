"""Opt-in verification of the T+0 RSI row and its intraday chart links."""

from dataclasses import replace
from datetime import datetime, time
import json
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from PySide6.QtCore import QObject, QPoint, Qt, QTimer
from PySide6.QtTest import QTest

from rsi_monitor.market_data.convertible_rsi import (
    MIN_T0_AMPLITUDE,
    MIN_T0_MARKET_CAP,
    ConvertibleRsiEntry,
    ConvertibleRsiSnapshot,
)


_CASES = (("513310", "中韩半导体ETF", 6.32), ("159567", "港股创新药ETF", 7.84))
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _snapshot_report(snapshot: ConvertibleRsiSnapshot | None) -> dict | None:
    if snapshot is None:
        return None
    entry = snapshot.entry
    return {
        "status": snapshot.status,
        "timestamp": snapshot.timestamp.isoformat() if snapshot.timestamp else None,
        "scanned_count": snapshot.scanned_count,
        "total_count": snapshot.total_count,
        "entry": None if entry is None else {
            "symbol": entry.symbol,
            "name": entry.name,
            "rsi": entry.rsi,
            "timestamp": entry.timestamp.isoformat(),
            "market_cap": entry.market_cap,
            "amplitude": entry.amplitude,
        },
    }


class PackagedConvertibleRsiCheck(QObject):
    def __init__(self, window, directory: Path) -> None:
        super().__init__(window)
        self.window = window
        self.directory = directory
        self.before = self.definitions()
        self.started_at = monotonic()
        self.rows = []
        self.charts = []
        self.initial_display = None
        self.live_snapshot = None
        now = datetime.now(_SHANGHAI)
        self.require_live = now.weekday() < 5 and (
            time(9, 30) <= now.time() < time(11, 30) or time(13) <= now.time() < time(15)
        )
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)

    def definitions(self) -> list[tuple]:
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in self.window._sessions]

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = self.window._session_saver = None
        self.window.stop_monitoring()
        self.window._chart_refresh_timer.stop()
        self.window._intraday_chart.set_auto_hide_on_focus_loss(False)
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window._show_mini_overlay()
        self.timer.start()

    def verify_row_and_click(self, symbol: str, display_name: str, rsi: float) -> None:
        overlay = self.window._mini_overlay
        line = overlay._convertible_rsi_line
        label = overlay._convertible_rsi_label
        name = overlay._convertible_rsi_name
        value = overlay._convertible_rsi_value
        if not line.isVisible():
            raise RuntimeError("正式程序未自动显示 T+0 RSI 行")
        if self.initial_display is None:
            self.initial_display = name.text()
        now = datetime.now(_SHANGHAI)
        status_cases = (
            ("loading", True, "载入中"),
            ("ready", True, "暂无"),
            ("stale", True, "延迟"),
            ("closed", False, "休市"),
        )
        for status, market_open, expected in status_cases:
            overlay.set_convertible_rsi(
                ConvertibleRsiSnapshot(entry=None, status=status, timestamp=now),
                market_open=market_open,
            )
            if name.text() != expected or name.isEnabled():
                raise RuntimeError(f"T+0 状态显示错误：{status}，实际：{name.text()}")

        entry = ConvertibleRsiEntry(symbol, display_name, rsi, now, 3e9, 5.6)
        for excluded, reason in (
            (replace(entry, rsi=10.0), "RSI 等于 10"),
            (replace(entry, market_cap=MIN_T0_MARKET_CAP), "市值等于 20 亿元"),
            (replace(entry, amplitude=MIN_T0_AMPLITUDE), "日内振幅等于 5%"),
        ):
            overlay.set_convertible_rsi(ConvertibleRsiSnapshot(excluded, "ready", now, 1, 1))
            if name.text() != "暂无" or name.isEnabled() or value.text():
                raise RuntimeError(f"{symbol} {reason}后仍在显示")
        fixture = ConvertibleRsiSnapshot(
            entry=entry, status="ready", timestamp=now, scanned_count=1, total_count=1,
        )
        overlay.set_convertible_rsi(fixture)
        if name.text() != entry.name or not name.isEnabled() or value.text() != f"{rsi:.2f}":
            raise RuntimeError(f"{symbol} 受控示例未显示名称及 RSI")
        if label.text() != "T+0 RSI<10":
            raise RuntimeError("T+0 行缺少 RSI 阈值标签")
        tooltip = name.toolTip()
        if not all(text in tooltip for text in (
            f"场内基金 · {display_name} {symbol}", "1分钟", "RSI(6)", "分时", "市值 > 20亿元",
            "30.00亿元", "日内振幅 > 5%", "日内振幅：5.60%",
        )):
            raise RuntimeError(f"{symbol} 名称提示缺少类型、代码、监控周期或点击行为")
        if not line.isVisible() or not overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            raise RuntimeError("T+0 行未在透明悬浮窗中显示")
        top = line.mapTo(overlay, QPoint()).y()
        speed_top = overlay._speed_line.mapTo(overlay, QPoint()).y()
        divider_top = overlay._header_divider.mapTo(overlay, QPoint()).y()
        if not 0 < line.height() <= 24 or top < speed_top + overlay._speed_line.height() or top + line.height() > divider_top:
            raise RuntimeError("T+0 行未按紧凑布局显示在涨速与自选分隔线之间")
        row_image = f"t0-rsi-{symbol}.png"
        if not overlay.grab().save(str(self.directory / row_image)):
            raise RuntimeError("T+0 悬浮窗截图失败")

        live_snapshot = self.window._convertible_rsi_snapshot
        self.window._convertible_rsi_snapshot = fixture
        try:
            QTest.mouseClick(name, Qt.MouseButton.LeftButton)
        finally:
            self.window._convertible_rsi_snapshot = live_snapshot
        if self.window._chart_symbol != symbol or self.window._current_chart_period != "intraday":
            raise RuntimeError(f"点击 {symbol} 名称未打开对应分时图")
        self.rows.append({
            "controlled_example": _snapshot_report(fixture),
            "states": [expected for _, _, expected in status_cases],
            "threshold_10_hidden": True,
            "threshold_2_billion_yuan_hidden": True,
            "threshold_amplitude_5_hidden": True,
            "height_px": line.height(),
            "image": row_image,
        })

    def capture_live(self) -> bool:
        snapshot = self.window._convertible_rsi_snapshot
        if snapshot is None or snapshot.status != "ready":
            return False
        if not 0 <= snapshot.scanned_count <= snapshot.total_count:
            raise RuntimeError("实时 T+0 扫描覆盖数量无效")
        if snapshot.timestamp is None or not -5 <= (datetime.now(_SHANGHAI) - snapshot.timestamp).total_seconds() <= 30:
            return False
        overlay = self.window._mini_overlay
        entry = snapshot.entry
        if entry is not None:
            if (
                not 0 <= entry.rsi < 10 or entry.market_cap <= MIN_T0_MARKET_CAP
                or entry.amplitude <= MIN_T0_AMPLITUDE or overlay._convertible_rsi_name.text() != entry.name
            ):
                raise RuntimeError("实时 T+0 标的与筛选结果不符")
            if overlay._convertible_rsi_value.text() != f"{min(entry.rsi, 9.99):.2f}":
                raise RuntimeError("实时 T+0 行显示的 RSI 数值不符")
        elif overlay._convertible_rsi_name.text() != "暂无" or overlay._convertible_rsi_name.isEnabled():
            raise RuntimeError("实时 T+0 空结果的名称或交互状态不符")
        self.live_snapshot = _snapshot_report(snapshot)
        if not overlay.grab().save(str(self.directory / "t0-rsi-live.png")):
            raise RuntimeError("实时 T+0 悬浮窗截图失败")
        return True

    def poll(self) -> None:
        try:
            elapsed = monotonic() - self.started_at
            if elapsed > (240 if self.require_live else 60):
                raise RuntimeError("T+0 行或实际分时图验收超时")
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            case = _CASES[len(self.charts)]
            symbol = case[0]
            if len(self.rows) == len(self.charts):
                if not self.rows:
                    if self.require_live and not self.capture_live():
                        return
                    if not self.window._mini_overlay._convertible_rsi_line.isVisible() and elapsed < 8:
                        return
                self.verify_row_and_click(*case)
                return
            if (symbol, "intraday") in self.window._active_chart_requests:
                return
            session = self.window._chart_session_for_symbol(symbol)
            if session is None:
                raise RuntimeError("分时图会话丢失")
            if session.chart_errors.get("intraday"):
                raise RuntimeError(session.chart_errors["intraday"])
            series = session.chart_series.get("intraday")
            panel = self.window._intraday_chart
            data = panel._data
            if (
                series is None or series.symbol != symbol or not series.bars or series.is_stale
                or not panel.isVisible() or data is None or data.symbol != symbol
                or data.period != "intraday" or data.series is None or data.series.bars is not series.bars
            ):
                raise RuntimeError(f"正式程序未显示 {symbol} 的实际分时数据")
            filename = f"{symbol}-intraday.png"
            if not panel.grab().save(str(self.directory / filename)):
                raise RuntimeError("实际分时图截图失败")
            self.charts.append({
                "symbol": series.symbol,
                "name": series.name,
                "period": series.period,
                "bars": len(series.bars),
                "last_bar": series.bars[-1].timestamp.isoformat(),
                "image": filename,
            })
            if len(self.charts) == len(_CASES):
                self.finish()
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        unchanged = self.definitions() == self.before
        report = {
            "finished_at": datetime.now(_SHANGHAI).isoformat(),
            "passed": error is None and unchanged and len(self.rows) == len(self.charts) == len(_CASES),
            "error": error,
            "watchlist_unchanged": unchanged,
            "watchlist_count": len(self.before),
            "live_required": self.require_live,
            "live_snapshot": self.live_snapshot,
            "last_scanner_state": _snapshot_report(self.window._convertible_rsi_snapshot),
            "initial_display": self.initial_display,
            "rows": self.rows,
            "charts": self.charts,
        }
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_convertible_rsi_check(window, directory: str) -> None:
    check = PackagedConvertibleRsiCheck(window, Path(directory))
    window._packaged_convertible_rsi_check = check
    QTimer.singleShot(0, check.start)

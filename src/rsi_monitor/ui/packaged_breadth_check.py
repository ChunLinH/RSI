"""Opt-in verification of the live market footer in the packaged application."""

from datetime import datetime, time
import json
from math import isfinite
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QLabel

from rsi_monitor.ui.mini_overlay import MiniOverlay, MiniOverlayFooter


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAX_FAST_INTERVAL_SECONDS = 12
_REQUIRED_FAST_INTERVALS = 2


class PackagedBreadthCheck(QObject):
    def __init__(self, window, directory: Path) -> None:
        super().__init__(window)
        self.window = window
        self.directory = directory
        self.before = self.definitions()
        self.started_at = monotonic()
        self.last_quote = None
        self.last_sample_at = None
        self.fast_intervals = []
        self.snapshots = []
        self.render_cases = []
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in self.window._sessions]

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = None
        self.window._session_saver = None
        try:
            if not 0 < self.window._market_breadth_refresh_interval_seconds < _MAX_FAST_INTERVAL_SECONDS:
                raise RuntimeError("底栏行情未启用快速刷新")
            self.check_average_rendering()
        except Exception as error:
            self.finish(str(error))
            return
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("正式程序主窗口未正常打开")
            return
        self.window._show_mini_overlay()
        self.timer.start()

    def check_average_rendering(self) -> None:
        # Check missing/negative/zero values without changing the live footer.
        for value, expected in (
            (2.54, "均涨+2.54%"), (-1.23, "均跌-1.23%"),
            (0.0, "均平0.00%"), (0.0049, "均平0.00%"),
            (-0.0049, "均平0.00%"), (None, "均涨--"),
        ):
            label = QLabel()
            MiniOverlay._set_footer_details(label, MiniOverlayFooter(
                "沪深京全A", 3000, 2000, 100, 91.23,
                average_change_percent=value,
            ))
            if expected not in label.text() or "+91.23%" in label.text():
                raise RuntimeError(f"均涨渲染错误或错误回退到指数涨幅：{expected}")
            self.render_cases.append({"average_change_percent": value, "expected": expected,
                                      "footer_text": label.text()})

    def poll(self) -> None:
        try:
            if self.definitions() != self.before:
                raise RuntimeError("验收期间自选或阈值发生改变")
            now = datetime.now(_SHANGHAI)
            if now.weekday() >= 5 or not (
                time(9, 30) <= now.time() < time(11, 30)
                or time(13) <= now.time() < time(15)
            ):
                raise RuntimeError("盘中刷新验收需要在沪深交易时段运行")
            breadth = self.window._market_breadth
            sampled_at = monotonic()
            if sampled_at - self.started_at > 90:
                raise RuntimeError(
                    f"90秒内仅观察到{len(self.fast_intervals)}次12秒以内的底栏更新，最近行情：{breadth}"
                )
            if breadth is None or breadth.quote_error:
                return
            ahead = 60 if breadth.quote_source.startswith("财联社") else 3
            if any(
                timestamp is None or not -max_ahead <= (now - timestamp).total_seconds() <= 15
                for timestamp, max_ahead in ((breadth.timestamp, ahead), (breadth.turnover_timestamp, 3))
            ):
                return
            counts = (breadth.up_count, breadth.down_count, breadth.flat_count)
            if any(value is None or value < 0 for value in counts) or not sum(counts):
                return
            turnover, previous = breadth.turnover_amount, breadth.previous_same_time_amount
            if any(value is None or not isfinite(value) or value <= 0 for value in (turnover, previous)):
                return
            difference = turnover - previous
            amount_text = MiniOverlay._format_amount(turnover)
            difference_text = MiniOverlay._format_amount_difference(difference)
            if self.last_quote is not None:
                last = self.last_quote
                if (
                    (breadth.quote_source == last.quote_source and breadth.timestamp < last.timestamp)
                    or breadth.turnover_timestamp <= last.turnover_timestamp
                    or counts == (last.up_count, last.down_count, last.flat_count)
                    or amount_text == MiniOverlay._format_amount(last.turnover_amount)
                    or difference_text == MiniOverlay._format_amount_difference(
                        last.turnover_amount - last.previous_same_time_amount
                    )
                ):
                    return
            overlay = self.window._mini_overlay
            labels = overlay._row_labels[-1]
            details = labels[-1]
            if not overlay.isVisible() or not overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
                raise RuntimeError("正式悬浮窗未显示或不透明")
            if len(overlay._row_labels) != len(self.before) + 1:
                raise RuntimeError("底栏新增了额外行")
            if labels[1].text() != f"涨{breadth.up_count}" or labels[2].text() != f"跌{breadth.down_count}":
                raise RuntimeError("底栏涨跌家数与实时行情不一致")
            for expected in (
                f"平{breadth.flat_count}",
                f"额{amount_text}",
                f"较上日{difference_text}",
            ):
                if expected not in details.text():
                    raise RuntimeError(f"底栏未显示实时行情字段：{expected}")
            if "涨停" not in details.text() or "跌停" not in details.text():
                raise RuntimeError("底栏未显示涨跌停家数")
            average = breadth.average_change_percent
            if average is not None and not isfinite(average):
                raise RuntimeError("全A平均涨跌幅不是有效数值")
            if average is not None:
                expected = (
                    "均平0.00%" if round(average, 2) == 0
                    else f"均涨{average:+.2f}%" if average > 0
                    else f"均跌{average:.2f}%"
                )
                if expected not in details.text():
                    raise RuntimeError(f"底栏未显示实际全A平均涨跌幅：{expected}")
                if breadth.average_stock_count is None or breadth.average_stock_count <= 0:
                    raise RuntimeError("全A平均涨跌幅没有有效股票样本")
            tooltip = details.toolTip()
            if "算术平均" not in tooltip or "东方财富" not in tooltip:
                raise RuntimeError("均涨提示缺少统计方式或来源说明")
            if average is not None and f"有效报价{breadth.average_stock_count}只" not in tooltip:
                raise RuntimeError("均涨提示缺少有效股票样本数")
            if len({label.geometry().center().y() for label in labels}) != 1:
                raise RuntimeError("市场家数未在同一行")
            if details.width() < details.sizeHint().width():
                raise RuntimeError("底栏文字被截断")
            interval = None if self.last_sample_at is None else sampled_at - self.last_sample_at
            if interval is not None and 0 < interval <= _MAX_FAST_INTERVAL_SECONDS:
                self.fast_intervals.append(round(interval, 3))
            self.snapshots.append({
                "captured_at": now.isoformat(),
                "interval_seconds": None if interval is None else round(interval, 3),
                "quote_source": breadth.quote_source,
                "up_count": breadth.up_count, "down_count": breadth.down_count, "flat_count": breadth.flat_count,
                "breadth_timestamp": breadth.timestamp.isoformat(),
                "turnover_timestamp": breadth.turnover_timestamp.isoformat(),
                "turnover_amount": turnover,
                "previous_same_time_amount": previous,
                "turnover_difference": difference,
                "average_change_percent": average,
                "average_stock_count": breadth.average_stock_count,
                "average_timestamp": breadth.average_timestamp.isoformat() if breadth.average_timestamp else None,
                "average_error": breadth.average_error,
                "index_change_percent": breadth.change_percent,
                "limit_up_count": breadth.limit_up_count, "limit_down_count": breadth.limit_down_count,
                "limit_timestamp": breadth.limit_timestamp.isoformat() if breadth.limit_timestamp else None,
                "limit_error": breadth.limit_error,
                "footer_text": [label.text() for label in labels],
                "footer_tooltip": details.toolTip(),
                "overlay_size": [overlay.width(), overlay.height()],
            })
            self.last_quote = breadth
            self.last_sample_at = sampled_at
            rect = labels[0].geometry().united(labels[-1].geometry()).adjusted(-4, -3, 4, 3)
            if len(self.snapshots) == 1:
                if not overlay.grab(rect).save(str(self.directory / "footer-first.png")):
                    raise RuntimeError("正式程序首次行情截图失败")
            if len(self.fast_intervals) < _REQUIRED_FAST_INTERVALS:
                return
            if not overlay.grab().save(str(self.directory / "overlay.png")):
                raise RuntimeError("正式程序悬浮窗截图失败")
            if not overlay.grab(rect).save(str(self.directory / "footer.png")):
                raise RuntimeError("正式程序最后一次行情截图失败")
            self.finish()
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        report = {
            "finished_at": datetime.now(_SHANGHAI).isoformat(),
            "passed": error is None, "error": error,
            "watchlist_count": len(self.before), "watchlist_unchanged": self.definitions() == self.before,
            "refresh_seconds": self.window._market_breadth_refresh_interval_seconds,
            "fast_intervals_seconds": self.fast_intervals,
            "snapshots": self.snapshots,
            "average_render_cases": self.render_cases,
        }
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_breadth_check(window, directory: str) -> None:
    check = PackagedBreadthCheck(window, Path(directory))
    window._packaged_breadth_check = check
    QTimer.singleShot(0, check.start)

"""Verify the chart's industry and concepts using packaged live data."""

import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QTimer


class PackagedSectorCheck(QObject):
    def __init__(self, window, directory: Path) -> None:
        super().__init__(window)
        self.window = window
        self.panel = window._intraday_chart
        self.directory = directory
        self.before = self.definitions()
        self.symbols = ("600198", "002202", "300604")
        self.results = []
        self.phase = "intraday"
        self.started_at = monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in self.window._sessions]

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = self.window._session_saver = None
        self.window.stop_monitoring()
        self.panel.set_auto_hide_on_focus_loss(False)
        self.panel.set_quote_panel_collapsed(False)
        if not self.window.isVisible() or not self.window.grab().save(str(self.directory / "main-window.png")):
            self.finish("主窗口未打开")
            return
        self.window._open_ranking_chart(self.symbols[0])
        self.timer.start()

    def poll(self) -> None:
        try:
            if monotonic() - self.started_at > 150:
                raise RuntimeError("板块行情验收超时")
            if self.definitions() != self.before:
                raise RuntimeError("自选或阈值发生变化")
            symbol = self.symbols[len(self.results)]
            if self.window._sector_active_symbol is not None:
                return
            data, info = self.panel._data, self.panel._sector_info
            if data is None or data.symbol != symbol or info is None or info.loading:
                return
            if not info.industry:
                raise RuntimeError(f"{symbol} 未获取所属行业：{info.tooltip}")
            if not 1 <= len(info.concepts) <= 5 or len(set(info.concepts)) != len(info.concepts):
                raise RuntimeError(f"{symbol} 的概念应显示 1–5 项且不重复：{info.concepts}")
            if not data.series or not data.series.bars or data.loading:
                return
            if data.period != self.phase or not self.panel.isVisible():
                raise RuntimeError("图表未显示对应周期")
            filename = f"{symbol}-{self.phase}.png"
            if not self.panel.grab().save(str(self.directory / filename)):
                raise RuntimeError("图表截图失败")
            self.verify_sector_header()
            if self.phase == "intraday":
                if symbol == self.symbols[0]:
                    self.panel.set_quote_panel_collapsed(True)
                    try:
                        filename = f"{symbol}-intraday-collapsed.png"
                        if not self.panel.grab().save(str(self.directory / filename)):
                            raise RuntimeError("收起行情概览后的图表截图失败")
                        self.verify_sector_header()
                    finally:
                        self.panel.set_quote_panel_collapsed(False)
                self.phase = "day"
                self.window._select_chart_period("day")
                return
            self.results.append({
                "symbol": symbol, "industry": info.industry, "concepts": info.concepts,
                "tooltip": info.tooltip,
                "daily_bars": len(data.series.bars),
            })
            if len(self.results) == len(self.symbols):
                self.finish()
            else:
                self.phase = "intraday"
                self.window._open_ranking_chart(self.symbols[len(self.results)])
        except Exception as error:
            self.finish(str(error))

    def verify_sector_header(self) -> None:
        panel = self.panel
        rect = panel._sector_info_rect
        intraday_tab = panel._period_tab_rects.get("intraday")
        if (
            rect.isEmpty()
            or panel._header_quote_rect.isEmpty()
            or rect.left() >= panel._header_quote_rect.left()
            or rect.top() < panel._header_quote_rect.bottom()
            or rect.intersects(panel._header_quote_rect)
            or panel._header_time_rect.isEmpty()
            or rect.top() <= panel._header_time_rect.bottom()
            or intraday_tab is None
            or rect.bottom() >= intraday_tab.top()
        ):
            raise RuntimeError("板块信息未显示在名称和现价下方、周期标签上方")

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        unchanged = self.before == self.definitions()
        result = {
            "passed": error is None and unchanged and len(self.results) == len(self.symbols),
            "error": error, "watchlist_unchanged": unchanged,
            "watchlist_count": len(self.before), "results": self.results,
        }
        (self.directory / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_sector_check(window, directory: str) -> None:
    check = PackagedSectorCheck(window, Path(directory))
    window._packaged_sector_check = check
    QTimer.singleShot(0, check.start)

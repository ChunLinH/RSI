"""Opt-in smoke check of the packaged watchlist sparklines."""

from datetime import datetime
import json
from math import isclose
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtTest import QTest

from rsi_monitor.market_data.speed_ranking import is_china_market_open
from rsi_monitor.market_data.watchlist_intraday import live_watchlist_quote_date, watchlist_minute_end
from rsi_monitor.ui.chart_calculations import intraday_time_ratio
from rsi_monitor.ui.preferences import DEFAULT_OVERLAY_HIDDEN_FIELDS, OVERLAY_FIELDS


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _kind(symbol: str) -> str:
    if symbol.startswith(("15", "16", "50", "51", "52", "56", "58")):
        return "fund"
    if symbol.startswith(("00", "30", "60", "68", "83", "87", "92")):
        return "stock"
    return "other"


class PackagedWatchlistIntradayCheck(QObject):
    def __init__(
        self, window, directory: Path, preferences_roundtrip: bool = False,
        roundtrip_symbol: str | None = None,
    ) -> None:
        super().__init__(window)
        self.window = window
        self.overlay = window._mini_overlay
        self.chart = window._intraday_chart
        self.directory = directory
        self.roundtrip_path = directory / "settings-roundtrip.json" if preferences_roundtrip else None
        self.preference_saver = window._preference_saver
        self.session_saver = window._session_saver
        self.roundtrip_symbol = roundtrip_symbol
        self.watchlist_roundtrip = None
        self.startup_settings = {}
        self.compact_layout_verified = False
        self.settings_roundtrip = None
        self.before = self.definitions()
        self.targets = {
            kind for symbol, *_ in self.before
            if (kind := _kind(symbol)) != "other"
        } or {"other"}
        self.started_at = monotonic()
        self.market_open = is_china_market_open()
        self.rows = {}
        self.chart_rows = {}
        self.waiting_symbol = None
        self.last_quotes = {}
        self.live_tick = None
        self.chart_checks_finished_at = None
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.poll)

    def definitions(self):
        return [(s.symbol, s.period, s.buy_threshold, s.sell_threshold) for s in self.window._sessions]

    def verify_watchlist_roundtrip(self, pending: dict, *, restoring: bool) -> None:
        symbol = self.roundtrip_symbol
        if symbol is None:
            return
        window = self.window
        if window._session_load_error or self.session_saver is None:
            raise RuntimeError("自选不可保存，已停止修改")
        window._session_saver = self.session_saver
        try:
            if restoring:
                original = [tuple(item) for item in pending["watchlist_original"]]
                expected = [tuple(item) for item in pending["watchlist_expected"]]
                if self.before != expected or expected[:-1] != original or expected[-1][0] != symbol:
                    raise RuntimeError("重启后的自选或阈值与已保存内容不同，已保留当前清单")
                window._table.cellWidget(len(expected) - 1, 2).click()
                if window._session_save_failed or self.definitions() != original:
                    raise RuntimeError("未能保存恢复后的自选清单")
                self.watchlist_roundtrip = {"stage": "restored", "count": len(original), "symbol": symbol}
            else:
                if any(item[0] == symbol for item in self.before):
                    raise RuntimeError("验收用股票已在自选中，已保留原清单")
                pending["watchlist_original"] = self.before
                pending["watchlist_expected"] = [*self.before, (
                    symbol, window._default_monitoring_period,
                    window._default_buy_rsi_threshold, window._default_sell_rsi_threshold,
                )]
                self.roundtrip_path.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
                window._symbol_input.setText(symbol)
                window._add_button.click()
                if window._session_save_failed or self.definitions() != pending["watchlist_expected"]:
                    raise RuntimeError("验收用股票未能正确新增或保存")
                self.watchlist_roundtrip = {"stage": "saved", "count": len(self.before) + 1, "symbol": symbol}
        finally:
            window._session_saver = None

    def start(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window._preference_saver = self.window._session_saver = None
        self.chart.set_auto_hide_on_focus_loss(False)
        try:
            if not self.before or self.window._session_load_error:
                raise RuntimeError("自选读取失败或为空")
            self.startup_settings = self.capture_settings()
            self.verify_compact_layout()
            self.timer.start()
        except Exception as error:
            self.finish(str(error))

    def capture_settings(self) -> dict:
        return {
            "rsi_alerts_enabled": self.window._rsi_alerts_enabled,
            "rsi_alert_checkbox_checked": self.window.rsi_alert_checkbox.isChecked(),
            "overlay_hidden_fields": sorted(self.overlay.hidden_fields()),
            "overlay_checkbox_hidden_fields": sorted(
                field for field, check in self.overlay._display_checks.items() if not check.isChecked()
            ),
        }

    def verify_compact_layout(self) -> None:
        window, overlay = self.window, self.overlay
        checkbox = window.rsi_alert_checkbox
        table = window._table
        if (
            not window.isVisible() or not checkbox.isVisible()
            or checkbox.text() != "自选 RSI(6) 提醒"
            or not window._symbol_input.isVisible() or not window._add_button.isVisible()
            or table.columnCount() != 3 or table.rowCount() != len(self.before)
            or any(table.cellWidget(index, 2) is None for index in range(table.rowCount()))
            or checkbox.isChecked() != self.startup_settings["rsi_alerts_enabled"]
            or self.startup_settings["overlay_hidden_fields"] != self.startup_settings["overlay_checkbox_hidden_fields"]
        ):
            raise RuntimeError("自选管理界面或设置恢复不正确")
        if not window.grab().save(str(self.directory / "main-window.png")):
            raise RuntimeError("正式程序主窗口截图失败")

        settings = window._settings_button
        minimize = window._minimize_button
        if (
            not settings.isVisible() or settings.geometry().left() <= checkbox.geometry().right()
            or not minimize.isVisible() or minimize.text() != "− 切换浮窗"
            or minimize.geometry().top() <= table.geometry().bottom()
        ):
            raise RuntimeError("设置入口或底部浮窗提示位置不正确")
        menu = settings.menu()
        actions = [action for action in menu.actions() if not action.isSeparator()]
        if [action.text() for action in actions] != ["浮窗设置", "图表选项", "运行记录", "测试通知", "退出程序"]:
            raise RuntimeError("主窗口设置菜单项目不正确")
        if actions[1].menu().actions() != [window._auto_hide_chart_action, window._show_call_auction_action]:
            raise RuntimeError("图表选项菜单项目不正确")
        menu.popup(settings.mapToGlobal(settings.rect().bottomLeft()))
        try:
            if not menu.isVisible() or not menu.grab().save(str(self.directory / "main-settings.png")):
                raise RuntimeError("主窗口设置菜单未正常打开")
        finally:
            menu.hide()
        actions[0].trigger()
        try:
            if not overlay._display_menu.isVisible() or overlay.isVisible():
                raise RuntimeError("主窗口打开浮窗设置失败")
        finally:
            overlay._display_menu.hide()
        actions[2].trigger()
        if not window._events.isVisible():
            raise RuntimeError("主窗口未打开运行记录")
        window._events.close()

        tray = window._tray_icon
        if tray is not None:
            tray_menu = tray.contextMenu()
            tray_actions = tray_menu.actions()
            if [action.text() for action in tray_actions] != ["显示主窗口", "显示浮窗"]:
                raise RuntimeError("托盘菜单项目不正确")
            tray_menu.popup(settings.mapToGlobal(settings.rect().bottomLeft()))
            try:
                if not tray_menu.grab().save(str(self.directory / "tray-menu.png")):
                    raise RuntimeError("托盘菜单截图失败")
            finally:
                tray_menu.hide()
            tray_actions[1].trigger()
            if not overlay.isVisible() or window.isVisible():
                raise RuntimeError("托盘未能切换到浮窗")
            tray_actions[0].trigger()
            if overlay.isVisible() or not window.isVisible():
                raise RuntimeError("托盘未能恢复主窗口")

        overlay.set_hidden_fields(DEFAULT_OVERLAY_HIDDEN_FIELDS)
        minimize.click()
        QTest.qWait(250)
        if not overlay.isVisible() or window.isVisible():
            raise RuntimeError("主窗口最小化未切换到浮窗")
        overlay._display_button.click()
        menu = overlay._display_menu
        try:
            if not menu.isVisible() or not menu.grab().save(str(self.directory / "display-settings.png")):
                raise RuntimeError("浮窗设置菜单未正常打开")
            overlay._display_checks["rsi"].click()
            if "rsi" not in overlay.hidden_fields() or any(
                not labels[1].isHidden() for labels in overlay._row_labels[:-1]
            ):
                raise RuntimeError("隐藏 RSI 数值未应用于整列自选")
        finally:
            menu.hide()

        expanded_height = overlay.height()
        overlay.set_hidden_fields(OVERLAY_FIELDS)
        if overlay._row_labels or not overlay._display_button.isVisible() or overlay.height() >= expanded_height:
            raise RuntimeError("隐藏浮窗内容后布局未收起或设置入口丢失")
        overlay.set_hidden_fields(DEFAULT_OVERLAY_HIDDEN_FIELDS)
        self.compact_layout_verified = True

    def apply_preferences(self, settings: dict) -> None:
        if self.preference_saver is None:
            raise RuntimeError("未找到实时设置保存入口")
        checkbox = self.window.rsi_alert_checkbox
        if checkbox.isChecked() != settings["rsi_alerts_enabled"]:
            checkbox.click()
        self.overlay.set_hidden_fields(settings["overlay_hidden_fields"], emit=True)
        self.window._preference_saver = self.preference_saver
        try:
            self.window._save_ui_preferences()
        finally:
            self.window._preference_saver = None

    def verify_preference_roundtrip(self, error: str | None) -> None:
        path = self.roundtrip_path
        if path is None:
            return
        if path.exists():
            pending = json.loads(path.read_text(encoding="utf-8"))
            self.apply_preferences(pending["original"])
            self.settings_roundtrip = {
                "stage": "restored",
                "expected": pending["expected"],
                "restored": self.capture_settings(),
            }
            self.verify_watchlist_roundtrip(pending, restoring=True)
            path.unlink()
            if any(self.startup_settings.get(field) != value for field, value in pending["expected"].items()):
                raise RuntimeError("重新启动后，正式程序未恢复已保存的浮窗设置或提醒开关")
        elif error is None:
            original = {
                field: self.startup_settings[field] for field in ("rsi_alerts_enabled", "overlay_hidden_fields")
            }
            test_fields = DEFAULT_OVERLAY_HIDDEN_FIELDS | {"rsi", "speed", "turnover"}
            if sorted(test_fields) == original["overlay_hidden_fields"]:
                test_fields = DEFAULT_OVERLAY_HIDDEN_FIELDS | {"tzero", "advancers"}
            expected = {
                "rsi_alerts_enabled": not original["rsi_alerts_enabled"],
                "overlay_hidden_fields": sorted(test_fields),
            }
            pending = {"original": original, "expected": expected}
            path.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
            self.apply_preferences(expected)
            self.settings_roundtrip = {"stage": "saved", **pending}
            self.verify_watchlist_roundtrip(pending, restoring=False)

    def observe_quote_updates(self) -> None:
        if not self.market_open or self.live_tick is not None:
            return
        today = datetime.now(_SHANGHAI).date()
        quotes = {session.symbol: session.quote for session in self.window._sessions}
        for row, sparkline in zip(self.overlay._rows, self.overlay._sparklines, strict=True):
            series, quote = row.intraday, quotes.get(row.symbol)
            if (
                not series or not series.bars or series.is_stale
                or not quote or live_watchlist_quote_date(quote) != today
                or sparkline._series is not series or not sparkline._points
            ):
                continue
            latest = series.bars[-1]
            if latest.timestamp != watchlist_minute_end(quote.timestamp) or not isclose(latest.close, quote.price):
                continue
            point = sparkline._points[-1]
            if point != (intraday_time_ratio(latest.timestamp), latest.close):
                continue
            previous = self.last_quotes.get(row.symbol)
            self.last_quotes[row.symbol] = (quote.timestamp, latest.timestamp, point)
            if previous is not None:
                previous_quote_time, previous_bar_time, previous_point = previous
                if quote.timestamp <= previous_quote_time or point == previous_point:
                    continue
                self.live_tick = {
                    "symbol": row.symbol,
                    "before_time": previous_quote_time.isoformat(),
                    "before_last_bar": previous_bar_time.isoformat(),
                    "before_close": previous_point[1],
                    "quote_time": quote.timestamp.isoformat(),
                    "last_bar": latest.timestamp.isoformat(),
                    "close": latest.close,
                }
                return

    def begin_chart_check(self) -> None:
        for index, row in enumerate(self.overlay._rows):
            kind = _kind(row.symbol)
            series = row.intraday
            if (
                kind not in self.targets.difference(self.rows)
                or not series or not series.bars or series.is_stale
                or row.price is None or row.name == row.symbol
            ):
                continue
            if series.period != "intraday" or series.symbol != row.symbol:
                raise RuntimeError(f"{row.symbol} 的迷你图数据不匹配")
            row_report = self.verify_sparkline(index)
            row_report.update({
                "symbol": row.symbol, "name": row.name, "bars": len(series.bars),
                "last_bar": series.bars[-1].timestamp.isoformat(), "last_close": series.bars[-1].close,
            })
            self.rows[kind] = row_report
            self.waiting_symbol = row.symbol
            self.chart.hide()
            if self.window._current_chart_period != "intraday":
                self.window._select_chart_period("intraday")
            name_position = self.overlay._row_labels[index][0].geometry().center()
            QTest.mouseClick(self.overlay._drag_surface, Qt.MouseButton.LeftButton, pos=name_position)
            if self.window._chart_symbol != row.symbol:
                raise RuntimeError(f"{row.symbol} 名称点击未打开对应分时图")
            return

    def verify_sparkline(self, index: int) -> dict:
        if not self.overlay.isVisible() or not self.overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            raise RuntimeError("Transparent watchlist overlay is unavailable")
        name, rsi, *_ = self.overlay._row_labels[index]
        sparkline = self.overlay._sparklines[index]
        name_rect, trend_rect = name.geometry(), sparkline.geometry()
        if (
            not sparkline.isVisible() or not trend_rect.isValid()
            or not name_rect.right() < trend_rect.left() <= trend_rect.right() < rsi.geometry().left()
            or not name_rect.top() <= trend_rect.center().y() <= name_rect.bottom()
        ):
            raise RuntimeError("The sparkline does not fit between the name and RSI")
        if sparkline._series is not self.overlay._rows[index].intraday or len(sparkline._points) < 2:
            raise RuntimeError("The sparkline has not received the row's minute data")
        pixmap = self.overlay.grab()
        ratio = pixmap.devicePixelRatio()
        region = QRectF(
            trend_rect.x() * ratio, trend_rect.y() * ratio,
            trend_rect.width() * ratio, trend_rect.height() * ratio,
        ).toAlignedRect()
        pixels = pixmap.toImage().copy(region)
        trace_columns = sum(
            any(
                pixels.pixelColor(x, y).alpha() > 150
                for y in range(pixels.height())
            )
            for x in range(pixels.width())
        )
        if trace_columns < 2:
            raise RuntimeError(f"{self.overlay._rows[index].symbol} 的迷你分时线未绘制")
        filename = f"watchlist-{_kind(self.overlay._rows[index].symbol)}.png"
        if not pixmap.save(str(self.directory / filename)):
            raise RuntimeError("Watchlist overlay screenshot could not be saved")
        return {
            "sparkline_width": trend_rect.width(), "sparkline_height": trend_rect.height(),
            "trace_pixel_columns": trace_columns, "image": filename,
        }

    def poll(self) -> None:
        try:
            if monotonic() - self.started_at > 90:
                raise RuntimeError("迷你分时线或大图验收超时")
            if self.definitions() != self.before:
                raise RuntimeError("自选或阈值发生变化")
            self.observe_quote_updates()
            if self.waiting_symbol is not None:
                symbol = self.waiting_symbol
                if (symbol, "intraday") in self.window._active_chart_requests:
                    return
                data = self.chart._data
                if (
                    not self.chart.isVisible() or not data or data.symbol != symbol or data.period != "intraday"
                    or not data.series or not data.series.bars or data.series.is_stale
                ):
                    raise RuntimeError(f"{symbol} 未显示有效的实际分时大图")
                filename = f"{symbol}-intraday.png"
                if not self.chart.grab().save(str(self.directory / filename)):
                    raise RuntimeError("分时大图截图失败")
                self.chart_rows[symbol] = {"bars": len(data.series.bars), "image": filename}
                self.waiting_symbol = None
            if self.targets.difference(self.rows):
                self.begin_chart_check()
                return
            now = monotonic()
            if self.chart_checks_finished_at is None:
                self.chart_checks_finished_at = now
            if not self.market_open or self.live_tick is not None or now - self.chart_checks_finished_at >= 20:
                self.finish()
        except Exception as error:
            self.finish(str(error))

    def finish(self, error: str | None = None) -> None:
        self.timer.stop()
        unchanged = self.definitions() == self.before
        try:
            self.verify_preference_roundtrip(error)
        except Exception as settings_error:
            error = f"{error}；{settings_error}" if error else str(settings_error)
        report = {
            "finished_at": datetime.now(_SHANGHAI).isoformat(),
            "passed": error is None and unchanged and self.targets == self.rows.keys(),
            "error": error,
            "watchlist_count": len(self.before),
            "watchlist_unchanged": unchanged,
            "compact_layout_verified": self.compact_layout_verified,
            **self.startup_settings,
            "settings_roundtrip": self.settings_roundtrip,
            "watchlist_roundtrip": self.watchlist_roundtrip,
            "market_open": self.market_open,
            "live_tick_observed": self.live_tick,
            "sparklines": self.rows,
            "charts": self.chart_rows,
        }
        (self.directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.window.quit_application()


def start_packaged_watchlist_intraday_check(
    window, directory: str, preferences_roundtrip: bool = False, roundtrip_symbol: str | None = None,
) -> None:
    check = PackagedWatchlistIntradayCheck(window, Path(directory), preferences_roundtrip, roundtrip_symbol)
    window._packaged_watchlist_intraday_check = check
    QTimer.singleShot(0, check.start)

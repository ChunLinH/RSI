from dataclasses import dataclass, field, replace
from datetime import datetime
import logging
import re
from collections.abc import Callable
from time import monotonic
from zoneinfo import ZoneInfo

from PySide6.QtCore import QEvent, QObject, QRunnable, QThreadPool, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QInputDialog,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QStyle,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from rsi_monitor.market_data.base import (
    ChartSeries,
    MarketBar,
    MarketDataError,
    MarketQuote,
)
from rsi_monitor.market_data.breadth import MarketBreadth
from rsi_monitor.market_data.convertible_rsi import ConvertibleRsiSnapshot
from rsi_monitor.market_data.chart_periods import CHART_PERIODS
from rsi_monitor.market_data.live_series import apply_live_quote
from rsi_monitor.market_data.security_search import SecuritySearchResult
from rsi_monitor.market_data.sector_linkage import SectorOverview
from rsi_monitor.market_data.speed_ranking import SpeedRankingSnapshot, is_china_market_open
from rsi_monitor.market_data.watchlist_intraday import (
    live_watchlist_quote_date,
    merge_watchlist_intraday,
    update_watchlist_intraday,
)
from rsi_monitor.monitoring.engine import MonitorEngine, MonitorSnapshot
from rsi_monitor.monitoring.session_store import MonitorDefinition
from rsi_monitor.monitoring.watch_settings import WatchSettings, WeChatSettings
from rsi_monitor.notifications.base import NotificationResult
from rsi_monitor.ui.mini_overlay import (
    SORT_MODE_CHANGE,
    SORT_MODE_RSI,
    MiniOverlay,
    MiniOverlayFooter,
    MiniOverlayRow,
)
from rsi_monitor.ui.intraday_chart import IntradayChartPanel, MarketChartData
from rsi_monitor.ui.monitor_rules import MonitorRulesDialog
from rsi_monitor.ui.preferences import DEFAULT_OVERLAY_HIDDEN_FIELDS, UiPreferences
from rsi_monitor.ui.wechat_notifications import WeChatNotificationDialog, show_wechat_binding_help


@dataclass
class MonitorSession:
    engine: MonitorEngine
    symbol: str
    period: str
    buy_threshold: float
    sell_threshold: float
    name: str = ""
    rsi: float | None = None
    price: float | None = None
    change_percent: float | None = None
    timestamp: datetime | None = None
    price_history: tuple[float, ...] = ()
    opening_auction_bars: tuple[MarketBar, ...] = ()
    quote: MarketQuote | None = None
    chart_series: dict[str, ChartSeries] = field(default_factory=dict)
    chart_errors: dict[str, str] = field(default_factory=dict)
    watchlist_intraday: ChartSeries | None = None
    watchlist_intraday_refresh_at: float = 0.0


class MonitorUpdateSignals(QObject):
    finished = Signal(object, object, object)


class MonitorUpdateWorker(QRunnable):
    def __init__(self, session: MonitorSession, alerts_enabled: Callable[[], bool]) -> None:
        super().__init__()
        self._session = session
        self._alerts_enabled = alerts_enabled
        self.signals = MonitorUpdateSignals()

    @Slot()
    def run(self) -> None:
        try:
            snapshot = self._session.engine.tick(alerts_enabled=self._alerts_enabled)
            error = None
        except Exception as caught_error:
            snapshot = None
            error = caught_error
        self.signals.finished.emit(self._session, snapshot, error)


class ChartUpdateSignals(QObject):
    finished = Signal(int, str, str, object, object, object, object)


class ChartUpdateWorker(QRunnable):
    def __init__(
        self,
        request_id: int,
        session: MonitorSession,
        period: str,
        limit: int,
        history_before: datetime | None = None,
        adjustment: str = "qfq",
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._session = session
        self._period = period
        self._limit = limit
        self._history_before = history_before
        self._adjustment = adjustment
        self.signals = ChartUpdateSignals()

    @Slot()
    def run(self) -> None:
        if self._history_before is not None:
            quote = None
            quote_error = None
        else:
            try:
                quote = self._session.engine.fetch_display_quote()
                quote_error = None
            except Exception as caught_error:
                quote = None
                quote_error = caught_error
        try:
            adjustment_options = (
                {"adjustment": self._adjustment}
                if self._adjustment != "qfq" and self._period in {"day", "week", "month", "year"}
                else {}
            )
            if self._history_before is None:
                series = self._session.engine.fetch_chart_series(
                    self._period, self._limit, **adjustment_options
                )
            else:
                series = self._session.engine.fetch_chart_series_before(
                    self._period, self._history_before, self._limit, **adjustment_options
                )
            chart_error = None
        except Exception as caught_error:
            series = None
            chart_error = caught_error
        self.signals.finished.emit(
            self._request_id,
            self._session.symbol,
            self._period,
            series,
            quote,
            chart_error,
            quote_error,
        )


class WatchlistIntradayWorker(QRunnable):
    def __init__(self, session: MonitorSession, fetcher: Callable[[str], ChartSeries]) -> None:
        super().__init__()
        self.session = session
        self.fetcher = fetcher
        self.signals = MonitorUpdateSignals()

    @Slot()
    def run(self) -> None:
        try:
            series, error = self.fetcher(self.session.symbol), None
        except Exception as caught_error:
            series, error = None, caught_error
        self.signals.finished.emit(self.session, series, error)


class MarketBreadthUpdateSignals(QObject):
    finished = Signal(object, object)


class MarketBreadthUpdateWorker(QRunnable):
    def __init__(self, fetcher: Callable[[], MarketBreadth]) -> None:
        super().__init__()
        self._fetcher = fetcher
        self.signals = MarketBreadthUpdateSignals()

    @Slot()
    def run(self) -> None:
        try:
            breadth = self._fetcher()
            error = None
        except Exception as caught_error:
            breadth = None
            error = caught_error
        self.signals.finished.emit(breadth, error)


class RankingUpdateWorker(QRunnable):
    def __init__(self, fetcher: Callable[[], SpeedRankingSnapshot | ConvertibleRsiSnapshot | SectorOverview]) -> None:
        super().__init__()
        self._fetcher = fetcher
        self.signals = MarketBreadthUpdateSignals()

    @Slot()
    def run(self) -> None:
        try:
            snapshot, error = self._fetcher(), None
        except Exception as caught_error:
            snapshot, error = None, caught_error
        self.signals.finished.emit(snapshot, error)


class MainWindow(QMainWindow):
    def __init__(
        self,
        engine_factory: Callable[[str, str, float, float], MonitorEngine],
        initial_symbol: str,
        monitoring_periods: tuple[str, ...],
        default_monitoring_period: str,
        default_buy_rsi_threshold: float,
        default_sell_rsi_threshold: float,
        test_notification_sender: Callable[[str, str], NotificationResult],
        rsi_periods: tuple[int, ...] = (6,),
        signal_rsi_period: int = 6,
        refresh_interval_seconds: float = 1.0,
        saved_monitors: list[MonitorDefinition] | None = None,
        session_saver: Callable[[list[MonitorDefinition]], None] | None = None,
        system_tray_available: Callable[[], bool] | None = None,
        chart_data_limit: int = 240,
        initial_chart_auto_hide: bool = True,
        initial_chart_indicator: str = "rsi",
        initial_show_call_auction: bool = True,
        initial_quote_panel_collapsed: bool = False,
        initial_overlay_sort_mode: str = SORT_MODE_RSI,
        preference_saver: Callable[[UiPreferences], None] | None = None,
        chart_refresh_interval_seconds: float = 15,
        market_breadth_fetcher: Callable[[], MarketBreadth] | None = None,
        market_breadth_refresh_interval_seconds: float = 2,
        security_searcher: Callable[[str], list[SecuritySearchResult]] | None = None,
        session_load_error: str | None = None,
        session_load_notice: str | None = None,
        session_recoverer: Callable[[list[MonitorDefinition]], None] | None = None,
        initial_chart_adjustment: str = "qfq",
        speed_ranking_fetcher: Callable[[], SpeedRankingSnapshot] | None = None,
        convertible_rsi_fetcher: Callable[[], ConvertibleRsiSnapshot] | None = None,
        sector_info_fetcher: Callable[[str], SectorOverview] | None = None,
        watchlist_intraday_fetcher: Callable[[str], ChartSeries] | None = None,
        initial_rsi_alerts_enabled: bool = True,
        initial_overlay_hidden_fields: frozenset[str] = DEFAULT_OVERLAY_HIDDEN_FIELDS,
        watch_settings: WatchSettings = WatchSettings(),
        watch_settings_saver: Callable[[WatchSettings], None] | None = None,
        watch_settings_error: str | None = None,
        default_wechat_settings: WeChatSettings = WeChatSettings(),
        wechat_test_sender: Callable[[str], NotificationResult] | None = None,
    ) -> None:
        super().__init__()
        self._engine_factory = engine_factory
        self._sessions: list[MonitorSession] = []
        self._timer = QTimer(self)
        self._timer.setInterval(round(refresh_interval_seconds * 1_000))
        self._timer.timeout.connect(self._poll_due_monitors)
        self._thread_pool = QThreadPool(self)
        self._thread_pool.setMaxThreadCount(4)
        self._chart_thread_pool = QThreadPool(self)
        self._chart_thread_pool.setMaxThreadCount(2)
        self._watchlist_intraday_pool = QThreadPool(self)
        self._watchlist_intraday_pool.setMaxThreadCount(2)
        self._watchlist_intraday_fetcher = watchlist_intraday_fetcher
        self._active_watchlist_intraday: set[str] = set()
        self._sector_thread_pool = QThreadPool(self)
        self._sector_thread_pool.setMaxThreadCount(1)
        self._sector_info_fetcher = sector_info_fetcher
        self._sector_active_symbol: str | None = None
        self._sector_display_symbol: str | None = None
        self._sector_refresh_at = 0.0
        self._speed_thread_pool = QThreadPool(self)
        self._speed_thread_pool.setMaxThreadCount(1)
        self._convertible_rsi_thread_pool = QThreadPool(self)
        self._convertible_rsi_thread_pool.setMaxThreadCount(1)
        self._convertible_rsi_fetcher = convertible_rsi_fetcher
        self._convertible_rsi_snapshot: ConvertibleRsiSnapshot | None = None
        self._convertible_rsi_update_active = False
        self._market_breadth_thread_pool = QThreadPool(self)
        self._market_breadth_thread_pool.setMaxThreadCount(1)
        self._speed_ranking_fetcher = speed_ranking_fetcher
        self._speed_ranking: SpeedRankingSnapshot | None = None
        self._speed_ranking_error: Exception | None = None
        self._speed_ranking_update_active = False
        self._next_speed_ranking_update_at = 0.0
        self._speed_chart_session: MonitorSession | None = None
        self._active_updates: set[int] = set()
        self._initial_symbol = initial_symbol
        self._default_monitoring_period = (
            default_monitoring_period
            if default_monitoring_period in monitoring_periods or not monitoring_periods
            else monitoring_periods[0]
        )
        self._default_buy_rsi_threshold = default_buy_rsi_threshold
        self._default_sell_rsi_threshold = default_sell_rsi_threshold
        if signal_rsi_period not in rsi_periods:
            raise ValueError("信号 RSI 周期必须在显示 RSI 周期中")
        self._test_notification_sender = test_notification_sender
        self._session_saver = session_saver
        self._session_load_error = session_load_error
        self._session_load_notice = session_load_notice
        self._session_recoverer = session_recoverer
        self._session_save_failed = False
        self._preference_saver = preference_saver
        self._rsi_alerts_enabled = initial_rsi_alerts_enabled
        self._watch_settings = watch_settings
        self._watch_settings_saver = watch_settings_saver
        self._watch_settings_error = watch_settings_error
        self._default_wechat_settings = default_wechat_settings
        self._wechat_test_sender = wechat_test_sender
        self._chart_data_limit = chart_data_limit
        self._chart_request_id = 0
        self._active_chart_requests: dict[tuple[str, str], int] = {}
        self._chart_request_history_before: dict[int, datetime | None] = {}
        self._chart_request_sessions: dict[int, MonitorSession] = {}
        self._chart_request_generations: dict[int, int] = {}
        self._pending_chart_history_requests: set[tuple[str, str]] = set()
        self._chart_adjustment = initial_chart_adjustment if initial_chart_adjustment in {"qfq", "hfq"} else "qfq"
        self._chart_adjustment_generation = 0
        self._chart_period_index = 0
        self._initial_chart_auto_hide = initial_chart_auto_hide
        self._initial_chart_indicator = initial_chart_indicator
        self._initial_show_call_auction = initial_show_call_auction
        self._call_auction_time_active: bool | None = None
        self._initial_quote_panel_collapsed = initial_quote_panel_collapsed
        self._overlay_sort_mode = (
            initial_overlay_sort_mode
            if initial_overlay_sort_mode in {SORT_MODE_RSI, SORT_MODE_CHANGE}
            else SORT_MODE_RSI
        )
        self._system_tray_available = system_tray_available or QSystemTrayIcon.isSystemTrayAvailable
        self._market_breadth_fetcher = market_breadth_fetcher
        self._market_breadth_refresh_interval_seconds = market_breadth_refresh_interval_seconds
        self._security_searcher = security_searcher
        self._market_breadth: MarketBreadth | None = None
        self._market_breadth_update_active = False
        self._last_market_breadth_update_at: float | None = None
        self._tray_icon: QSystemTrayIcon | None = None
        self._allow_quit = False
        self._logger = logging.getLogger(__name__)

        self.setWindowTitle("RSIWatch · 自选管理")
        self.resize(400, 430)
        self._build_ui()
        self.rsi_alert_checkbox.setChecked(self._rsi_alerts_enabled)
        self.rsi_alert_checkbox.toggled.connect(self._set_rsi_alerts_enabled)
        self._mini_overlay = MiniOverlay(
            self._restore_from_mini_overlay,
            self._hide_mini_overlay,
            self.quit_application,
            self._toggle_intraday_chart,
            sort_mode=self._overlay_sort_mode,
            hidden_fields=initial_overlay_hidden_fields,
        )
        self._mini_overlay.sort_mode_changed.connect(self._set_overlay_sort_mode)
        self._mini_overlay.hidden_fields_changed.connect(self._save_ui_preferences)
        self._mini_overlay.speed_stock_clicked.connect(self._open_speed_stock_chart)
        self._mini_overlay.convertible_rsi_clicked.connect(self._open_convertible_rsi_chart)
        self._create_settings_menu()
        self._intraday_chart = IntradayChartPanel(
            initial_chart_indicator,
            quote_panel_collapsed=initial_quote_panel_collapsed,
        )
        self._intraday_chart.set_auto_hide_on_focus_loss(initial_chart_auto_hide)
        self._intraday_chart.set_adjustment(self._chart_adjustment)
        self._intraday_chart.adjustment_selected.connect(self._select_chart_adjustment)
        self._intraday_chart.period_step_requested.connect(self._change_chart_period)
        self._intraday_chart.period_selected.connect(self._select_chart_period)
        self._intraday_chart.history_requested.connect(self._request_chart_history)
        self._intraday_chart.refresh_requested.connect(
            self._request_current_chart_series
        )
        self._intraday_chart.indicator_changed.connect(self._save_ui_preferences)
        self._intraday_chart.quote_panel_collapsed_changed.connect(
            self._quote_panel_collapsed_changed
        )
        self._auto_hide_chart_action.toggled.connect(self._set_chart_auto_hide)
        self._show_call_auction_action.toggled.connect(self._set_show_call_auction)
        self._mini_overlay.geometry_changed.connect(
            self._position_intraday_chart_if_visible
        )
        self._chart_symbol: str | None = None
        self._call_auction_timer = QTimer(self)
        self._call_auction_timer.setInterval(1_000)
        self._call_auction_timer.timeout.connect(self._update_call_auction_visibility)
        self._update_call_auction_visibility()
        self._call_auction_timer.start()
        self._chart_refresh_timer = QTimer(self)
        self._chart_refresh_timer.setInterval(round(chart_refresh_interval_seconds * 1_000))
        self._chart_refresh_timer.timeout.connect(self._refresh_visible_chart)
        self._chart_refresh_timer.start()
        self._speed_ranking_timer = QTimer(self)
        self._speed_ranking_timer.setInterval(3_000)
        self._speed_ranking_timer.timeout.connect(self._queue_speed_ranking_update)
        self._speed_ranking_timer.timeout.connect(self._queue_convertible_rsi_update)
        if speed_ranking_fetcher is not None or convertible_rsi_fetcher is not None:
            self._speed_ranking_timer.start()
        if speed_ranking_fetcher is not None:
            QTimer.singleShot(0, self._queue_speed_ranking_update)
        if convertible_rsi_fetcher is not None:
            QTimer.singleShot(0, self._queue_convertible_rsi_update)
        self._market_breadth_timer = QTimer(self)
        self._market_breadth_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._market_breadth_timer.setInterval(round(market_breadth_refresh_interval_seconds * 1_000))
        self._market_breadth_timer.timeout.connect(self._queue_market_breadth_update)
        if market_breadth_fetcher is not None:
            self._market_breadth_timer.start()
            QTimer.singleShot(0, self._queue_market_breadth_update)
        self._mini_overlay_positioned = False
        self._create_system_tray_icon()
        self._restore_saved_monitors(saved_monitors or [])
        self._update_session_persistence_status()
        if session_load_error:
            self._append_event(f"自选读取失败，已保护原数据：{session_load_error}")
        elif session_load_notice:
            self._append_event(session_load_notice)

    def _build_ui(self) -> None:
        initial_symbol = self._initial_symbol if re.fullmatch(r"[0-9]{6}", self._initial_symbol) else ""
        self._symbol_input = QLineEdit(initial_symbol)
        self._symbol_input.setPlaceholderText("输入代码或名称")
        self._symbol_input.setAccessibleName("股票或 ETF 代码或名称")
        self._symbol_input.returnPressed.connect(self.add_monitor)
        self._add_button = QPushButton("添加")
        self._add_button.clicked.connect(self.add_monitor)
        add_row = QHBoxLayout()
        add_row.addWidget(self._symbol_input, 1)
        add_row.addWidget(self._add_button)

        self.rsi_alert_checkbox = QCheckBox("盯盘提醒")
        self.rsi_alert_checkbox.setObjectName("watchAlertsEnabled")
        self.rsi_alert_checkbox.setToolTip("启停全部自选的盯盘提醒")
        rules_button = QPushButton("盯盘规则")
        rules_button.setObjectName("watchRulesButton")
        rules_button.clicked.connect(self._show_monitor_rules)
        self._settings_button = QToolButton()
        self._settings_button.setText("设置")
        self._settings_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._watchlist_count = QLabel("0 只")
        list_options = QHBoxLayout()
        list_options.addWidget(self.rsi_alert_checkbox)
        list_options.addStretch(1)
        list_options.addWidget(rules_button)
        list_options.addWidget(self._settings_button)

        self._minimize_button = QToolButton()
        self._minimize_button.setText("− 切换浮窗")
        self._minimize_button.setAutoRaise(True)
        footer_font = self._minimize_button.font()
        footer_font.setPointSizeF(max(8, footer_font.pointSizeF() - 1))
        self._minimize_button.setFont(footer_font)
        self._minimize_button.clicked.connect(self.showMinimized)
        self._watchlist_count.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self._watchlist_count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        footer = QHBoxLayout()
        footer.addWidget(self._minimize_button)
        footer.addStretch(1)
        footer.addWidget(self._watchlist_count)

        self._watchlist_feedback = QLabel()
        self._watchlist_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self._watchlist_feedback.setWordWrap(True)
        self._watchlist_feedback.hide()

        self._auto_hide_chart_action = QAction("点击K线图外区域后自动关闭", self, checkable=True)
        self._auto_hide_chart_action.setChecked(self._initial_chart_auto_hide)
        self._show_call_auction_action = QAction("显示集合竞价", self, checkable=True)
        self._show_call_auction_action.setChecked(self._initial_show_call_auction)
        self._events = QTextEdit(self)
        self._events.setWindowFlag(Qt.WindowType.Window)
        self._events.setWindowTitle("RSIWatch · 运行记录")
        self._events.resize(520, 300)
        self._events.setReadOnly(True)
        self._events.document().setMaximumBlockCount(500)

        self._table = QTableWidget(0, 3)
        self._table.setAccessibleName("自选清单")
        self._table.setHorizontalHeaderLabels(("代码", "名称", "移除"))
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(True)
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.verticalHeader().hide()
        self._table.verticalHeader().setDefaultSectionSize(34)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(2, 42)

        layout = QVBoxLayout()
        self._session_persistence_label = QLabel()
        self._session_persistence_label.setTextFormat(Qt.TextFormat.PlainText)
        self._session_persistence_label.setWordWrap(True)
        self._session_recover_button = QPushButton("恢复自选…")
        self._session_recover_button.clicked.connect(self._recover_monitors)
        self._session_persistence_banner = QWidget()
        persistence_layout = QHBoxLayout(self._session_persistence_banner)
        persistence_layout.setContentsMargins(0, 0, 0, 0)
        persistence_layout.addWidget(self._session_persistence_label, 1)
        persistence_layout.addWidget(self._session_recover_button)
        layout.addWidget(self._session_persistence_banner)
        layout.addLayout(add_row)
        layout.addWidget(self._watchlist_feedback)
        layout.addLayout(list_options)
        layout.addWidget(self._table, 1)
        layout.addLayout(footer)
        container = QWidget()
        container.setLayout(layout)
        self.setCentralWidget(container)

    def _create_settings_menu(self) -> None:
        menu = QMenu(self._settings_button)
        menu.addAction("浮窗设置", self._show_overlay_display_settings)
        chart_menu = menu.addMenu("图表选项")
        chart_menu.addAction(self._auto_hide_chart_action)
        chart_menu.addAction(self._show_call_auction_action)
        menu.addAction("运行记录", self._events.show)
        if self._wechat_test_sender is not None:
            menu.addAction("微信通知", self._show_wechat_notifications)
            menu.addAction("绑定帮助", lambda: show_wechat_binding_help(self))
        menu.addAction("测试通知", self.test_notification)
        menu.addSeparator()
        menu.addAction("退出程序", self.quit_application)
        self._settings_button.setMenu(menu)

    def _show_overlay_display_settings(self) -> None:
        position = self._settings_button.mapToGlobal(self._settings_button.rect().bottomLeft())
        self._mini_overlay.show_display_settings(position=position)

    def _show_monitor_rules(self) -> None:
        if self._watch_settings_error:
            QMessageBox.warning(self, "盯盘设置", self._watch_settings_error)
            return
        dialog = MonitorRulesDialog(
            self._watch_settings.rules, self, legacy_rsi_enabled=self._watch_settings.legacy_rsi_enabled,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = replace(
            self._watch_settings, rules=dialog.rules, legacy_rsi_enabled=dialog.legacy_rsi_enabled,
        )
        if self._save_watch_settings(settings):
            for session in self._sessions:
                self._configure_monitor_rules(session.engine)

    def _show_wechat_notifications(self) -> None:
        if self._wechat_test_sender is None:
            return
        if self._watch_settings_error:
            QMessageBox.warning(self, "微信通知", self._watch_settings_error)
            return
        dialog = WeChatNotificationDialog(
            self._watch_settings.wechat or self._default_wechat_settings, self._wechat_test_sender, self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_watch_settings(replace(self._watch_settings, wechat=dialog.settings))

    def _save_watch_settings(self, settings: WatchSettings) -> bool:
        if settings == self._watch_settings:
            return True
        try:
            if self._watch_settings_saver is not None:
                self._watch_settings_saver(settings)
        except (OSError, TypeError, ValueError, KeyError):
            self._logger.warning("盯盘设置保存失败", exc_info=False)
            QMessageBox.warning(self, "保存失败", "无法保存盯盘设置，请检查数据目录和原设置文件。")
            return False
        self._watch_settings = settings
        return True

    def _configure_monitor_rules(self, engine: MonitorEngine) -> None:
        engine.configure_rules(
            self._watch_settings.rules, legacy_rsi_enabled=self._watch_settings.legacy_rsi_enabled,
        )

    def _create_system_tray_icon(self) -> None:
        if not self._system_tray_available():
            self._logger.warning("系统托盘不可用，关闭窗口将直接退出程序")
            return
        tray_icon = QSystemTrayIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon), self
        )
        tray_icon.setToolTip(self.windowTitle())
        tray_menu = QMenu(self)
        tray_menu.addAction("显示主窗口", self.restore_from_tray)
        tray_menu.addAction("显示浮窗", self._show_mini_overlay)
        tray_icon.setContextMenu(tray_menu)
        tray_icon.activated.connect(self._handle_tray_activation)
        tray_icon.show()
        self._tray_icon = tray_icon

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_quit or self._tray_icon is None:
            self._speed_ranking_timer.stop()
            self._market_breadth_timer.stop()
            self._speed_thread_pool.clear()
            self._convertible_rsi_thread_pool.clear()
            self._market_breadth_thread_pool.clear()
            self._mini_overlay.hide()
            self._intraday_chart.hide()
            self._chart_thread_pool.clear()
            self._watchlist_intraday_pool.clear()
            self._sector_thread_pool.clear()
            self._active_chart_requests.clear()
            self._chart_request_history_before.clear()
            self._chart_request_sessions.clear()
            self._chart_request_generations.clear()
            self._pending_chart_history_requests.clear()
            if self._tray_icon is not None:
                self._tray_icon.hide()
            event.accept()
            return
        self._mini_overlay.hide()
        self._intraday_chart.hide()
        self.hide()
        event.ignore()
        self._tray_icon.showMessage(
            "股票 RSI 实时盯盘助手",
            "程序已缩小到系统托盘，监控和通知仍在运行。",
            QSystemTrayIcon.MessageIcon.Information,
            2_000,
        )

    def restore_from_tray(self) -> None:
        self._mini_overlay.hide()
        self._intraday_chart.hide()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        self._allow_quit = True
        self._timer.stop()
        self._call_auction_timer.stop()
        self._chart_refresh_timer.stop()
        self._thread_pool.clear()
        self._chart_thread_pool.clear()
        self._active_chart_requests.clear()
        self._chart_request_history_before.clear()
        self._chart_request_sessions.clear()
        self._chart_request_generations.clear()
        self._pending_chart_history_requests.clear()
        self._mini_overlay.hide()
        self._intraday_chart.hide()
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.close()
        QApplication.quit()

    def _handle_tray_activation(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason is QSystemTrayIcon.ActivationReason.DoubleClick:
            self.restore_from_tray()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() is QEvent.Type.WindowStateChange and self.isMinimized():
            QTimer.singleShot(150, self._show_mini_overlay_after_minimize)

    @property
    def has_system_tray(self) -> bool:
        return self._tray_icon is not None

    def add_monitor(self) -> None:
        if self._session_load_error:
            return
        self._watchlist_feedback.hide()
        query = self._symbol_input.text().strip()
        symbol = self._resolve_symbol(query)
        if symbol is None:
            return
        if any(session.symbol == symbol for session in self._sessions):
            self._show_watchlist_feedback(f"{symbol} 已在自选清单中")
            return
        buy_threshold = self._default_buy_rsi_threshold
        sell_threshold = self._default_sell_rsi_threshold
        period = self._default_monitoring_period
        try:
            engine = self._engine_factory(symbol, period, buy_threshold, sell_threshold)
            if self._watch_settings_saver is not None or self._watch_settings.rules:
                self._configure_monitor_rules(engine)
        except (TypeError, ValueError) as error:
            self._logger.exception("无法创建 %s 监控引擎", symbol)
            self._show_watchlist_feedback(f"添加失败：{error}")
            return
        self._sessions.append(MonitorSession(engine, symbol, period, buy_threshold, sell_threshold))
        self._render_table()
        self._table.selectRow(len(self._sessions) - 1)
        self._save_monitors()
        self._symbol_input.clear()
        self._append_event(f"已添加 {symbol}（{period}）")
        if self._timer.isActive():
            self._poll_due_monitors()
        else:
            self.start_monitoring()

    def _show_watchlist_feedback(self, message: str) -> None:
        self._watchlist_feedback.setText(message)
        self._watchlist_feedback.show()
        self._append_event(message)

    def _resolve_symbol(self, query: str) -> str | None:
        if not query:
            self._show_watchlist_feedback("请输入六位证券代码或股票、ETF 名称")
            return None
        if re.fullmatch(r"\d{6}", query):
            return query
        if self._security_searcher is None:
            self._show_watchlist_feedback("名称搜索不可用，请输入六位代码")
            return None

        try:
            results = self._security_searcher(query)
        except Exception as error:
            self._logger.exception("搜索证券名称失败：%s", query)
            self._show_watchlist_feedback(f"搜索失败：{error}")
            return None
        if not results:
            self._show_watchlist_feedback(f"未找到“{query}”对应的股票或 ETF")
            return None

        if len(results) == 1:
            selected = results[0]
        else:
            options = [f"{result.name}（{result.symbol}）" for result in results]
            selected_text, accepted = QInputDialog.getItem(
                self,
                "选择监控标的",
                f"“{query}”找到多个结果，请选择：",
                options,
                0,
                False,
            )
            if not accepted:
                return None
            selected = results[options.index(selected_text)]
        return selected.symbol

    def _remove_monitor(self, session: MonitorSession) -> None:
        if self._session_load_error:
            return
        row = next((row for row, current in enumerate(self._sessions) if current is session), None)
        if row is None:
            return
        self._sessions.pop(row)
        self._render_table()
        self._save_monitors()
        self._append_event(f"已移除 {session.symbol}")
        if not self._sessions:
            self.stop_monitoring()

    def start_monitoring(self) -> None:
        if not self._sessions:
            self._append_event("请先添加至少一个监控项")
            return
        self._timer.start()
        self._poll_due_monitors()

    def stop_monitoring(self) -> None:
        self._timer.stop()

    def test_notification(self) -> None:
        session = self._selected_session()
        symbol = session.symbol if session else self._symbol_input.text().strip().upper()
        period = session.period if session else self._default_monitoring_period
        self._events.show()
        if not symbol:
            self._append_event("测试通知失败：请输入股票/ETF 代码")
            return
        try:
            result = self._test_notification_sender(symbol, period)
        except Exception as error:
            self._logger.exception("测试通知失败")
            self._append_event(f"测试通知失败：{error}")
            return
        prefix = "测试通知成功" if result.sent else "测试通知未发送"
        self._append_event(f"{prefix}：{result.status}")

    def _set_rsi_alerts_enabled(self, enabled: bool) -> None:
        self._rsi_alerts_enabled = enabled
        self._save_ui_preferences()

    def _poll_due_monitors(self) -> None:
        for session in self._sessions:
            session_id = id(session)
            if session_id in self._active_updates:
                continue
            worker = MonitorUpdateWorker(session, lambda: self._rsi_alerts_enabled)
            worker.signals.finished.connect(self._finish_session_update)
            self._active_updates.add(session_id)
            self._thread_pool.start(worker)

    def _queue_market_breadth_update(self) -> None:
        if (not self._market_breadth_timer.isActive() or self._market_breadth_fetcher is None
                or self._market_breadth_update_active):
            return
        now = monotonic()
        last_update = self._last_market_breadth_update_at
        if not is_china_market_open() and last_update is not None and now - last_update < 15:
            return
        worker = MarketBreadthUpdateWorker(self._market_breadth_fetcher)
        worker.signals.finished.connect(self._finish_market_breadth_update)
        self._market_breadth_update_active = True
        self._last_market_breadth_update_at = now
        self._market_breadth_thread_pool.start(worker)

    @Slot(object, object)
    def _finish_market_breadth_update(
        self, breadth: MarketBreadth | None, error: Exception | None
    ) -> None:
        self._market_breadth_update_active = False
        if error is not None:
            self._logger.warning("全 A 涨跌家数获取失败：%s", error)
            if self._market_breadth is not None:
                self._market_breadth = replace(self._market_breadth, quote_error=str(error))
                self._update_mini_overlay()
            return
        if breadth is None or breadth == self._market_breadth:
            return
        self._market_breadth = breadth
        self._update_mini_overlay()

    def _queue_speed_ranking_update(self) -> None:
        if self._speed_ranking_fetcher is None:
            return
        market_open = is_china_market_open()
        self._mini_overlay.set_speed_ranking(
            self._speed_ranking, self._speed_ranking_error, market_open=market_open
        )
        now = monotonic()
        if self._speed_ranking_update_active or now < self._next_speed_ranking_update_at:
            return
        worker = RankingUpdateWorker(self._speed_ranking_fetcher)
        worker.signals.finished.connect(self._finish_speed_ranking_update)
        self._speed_ranking_update_active = True
        self._next_speed_ranking_update_at = now + (3 if market_open else 60)
        self._speed_thread_pool.start(worker)

    @Slot(object, object)
    def _finish_speed_ranking_update(
        self, snapshot: SpeedRankingSnapshot | None, error: Exception | None
    ) -> None:
        self._speed_ranking_update_active = False
        self._speed_ranking_error = error
        if error is not None:
            self._logger.warning("主板/创业板涨速榜获取失败：%s", error)
        elif snapshot is not None:
            self._speed_ranking = snapshot
        self._mini_overlay.set_speed_ranking(
            self._speed_ranking, self._speed_ranking_error,
            market_open=is_china_market_open(),
        )

    def _queue_convertible_rsi_update(self) -> None:
        if self._convertible_rsi_fetcher is None or not self._speed_ranking_timer.isActive():
            return
        if not is_china_market_open():
            self._convertible_rsi_snapshot = None
            self._mini_overlay.set_convertible_rsi(None, market_open=False)
            return
        if self._convertible_rsi_update_active:
            return
        if self._convertible_rsi_snapshot is None:
            self._mini_overlay.set_convertible_rsi(None)
        worker = RankingUpdateWorker(self._convertible_rsi_fetcher)
        worker.signals.finished.connect(self._finish_convertible_rsi_update)
        self._convertible_rsi_update_active = True
        self._convertible_rsi_thread_pool.start(worker)

    @Slot(object, object)
    def _finish_convertible_rsi_update(
        self, snapshot: ConvertibleRsiSnapshot | None, error: Exception | None,
    ) -> None:
        self._convertible_rsi_update_active = False
        if error is not None:
            self._logger.warning("T+0 RSI 更新失败：%s", error)
        self._convertible_rsi_snapshot = snapshot
        self._mini_overlay.set_convertible_rsi(snapshot, market_open=is_china_market_open(), error=error)

    @Slot(object, object, object)
    def _finish_session_update(
        self,
        session: MonitorSession,
        snapshot: MonitorSnapshot | None,
        error: Exception | None,
    ) -> None:
        self._active_updates.discard(id(session))
        row = next(
            (index for index, current in enumerate(self._sessions) if current is session),
            None,
        )
        if row is None:
            return
        if isinstance(error, MarketDataError):
            self._logger.warning("%s 行情获取失败：%s", session.symbol, error)
            self._append_event(f"{session.symbol} 行情获取失败：{error}")
            return
        if error is not None:
            self._logger.error("%s 监控更新失败：%s", session.symbol, error)
            self._append_event(f"{session.symbol} 监控异常：{error}")
            return
        if snapshot is None:
            return
        self._render_snapshot(row, session, snapshot)

    def _render_snapshot(
        self, row: int, session: MonitorSession, snapshot: MonitorSnapshot
    ) -> None:
        quote = snapshot.quote
        previous_quote = session.quote
        name_item = self._table.item(row, 1)
        if name_item is not None and name_item.text() != (quote.name or ""):
            name_item.setText(quote.name or "")
        session.name = quote.name or session.symbol
        session.rsi = snapshot.rsi
        session.price = quote.price
        session.change_percent = quote.change_percent
        session.timestamp = quote.timestamp
        session.price_history = snapshot.price_history
        session.opening_auction_bars = snapshot.opening_auction_bars
        session.quote = quote
        watchlist_series = session.watchlist_intraday
        if watchlist_series is not None:
            trading_date = live_watchlist_quote_date(quote)
            if trading_date is not None and trading_date > watchlist_series.bars[-1].timestamp.date():
                session.watchlist_intraday = None
                session.watchlist_intraday_refresh_at = 0.0
                self._queue_watchlist_intraday()
            else:
                session.watchlist_intraday = update_watchlist_intraday(watchlist_series, quote, previous_quote)
        session.chart_series = {
            period: apply_live_quote(series, quote, previous_quote)
            for period, series in session.chart_series.items()
        }
        self._update_mini_overlay()
        self._update_intraday_chart()
        if snapshot.notification_status not in {"等待信号", "提醒已暂停"}:
            description = snapshot.rule_notification or f"{quote.symbol} {snapshot.signal.value}信号"
            self._append_event(f"{description}，通知{snapshot.notification_status}")

    def _render_table(self) -> None:
        self._table.setRowCount(0)
        self._table.setRowCount(len(self._sessions))
        self._watchlist_count.setText(f"{len(self._sessions)} 只")
        remove_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_TrashIcon)
        for row, session in enumerate(self._sessions):
            self._table.setItem(row, 0, QTableWidgetItem(session.symbol))
            self._table.setItem(row, 1, QTableWidgetItem(session.name))
            remove = QToolButton(self._table)
            remove.setAutoRaise(True)
            remove.setIcon(remove_icon)
            remove.setToolTip(f"移除 {session.symbol}")
            remove.setAccessibleName(remove.toolTip())
            remove.setEnabled(not self._session_load_error)
            remove.clicked.connect(lambda _checked=False, item=session: self._remove_monitor(item))
            self._table.setCellWidget(row, 2, remove)
        self._update_mini_overlay()
        self._update_intraday_chart()

    def _show_mini_overlay(self) -> None:
        self._queue_speed_ranking_update()
        self._update_mini_overlay()
        if not self._mini_overlay_positioned:
            screen = self.screen() or QGuiApplication.primaryScreen()
            if screen is not None:
                available = screen.availableGeometry()
                self._mini_overlay.move(
                    available.right() - self._mini_overlay.width() - 20,
                    available.top() + 60,
                )
                self._mini_overlay_positioned = True
        self._mini_overlay.show()
        self._queue_watchlist_intraday()
        self._mini_overlay.raise_()
        self.hide()

    def _show_mini_overlay_after_minimize(self) -> None:
        if self.isVisible() and self.isMinimized() and not self._allow_quit:
            self._show_mini_overlay()

    def _restore_from_mini_overlay(self) -> None:
        self._intraday_chart.hide()
        self.restore_from_tray()

    def _hide_mini_overlay(self) -> None:
        self._mini_overlay.hide()
        self._intraday_chart.hide()
        self.hide()

    def _update_mini_overlay(self) -> None:
        sort_field = (
            "change_percent"
            if self._overlay_sort_mode == SORT_MODE_CHANGE
            else "rsi"
        )
        sessions = sorted(
            self._sessions,
            key=lambda session: (
                getattr(session, sort_field)
                if getattr(session, sort_field) is not None
                else float("-inf")
            ),
            reverse=True,
        )
        breadth = self._market_breadth or MarketBreadth(
            name="沪深京全A",
            up_count=None,
            down_count=None,
            flat_count=None,
            change_percent=None,
        )
        footer = MiniOverlayFooter(
            name=breadth.name,
            up_count=breadth.up_count,
            down_count=breadth.down_count,
            flat_count=breadth.flat_count,
            change_percent=breadth.change_percent,
            average_change_percent=breadth.average_change_percent,
            average_stock_count=breadth.average_stock_count,
            average_timestamp=breadth.average_timestamp,
            average_error=breadth.average_error,
            turnover_amount=breadth.turnover_amount,
            previous_same_time_amount=breadth.previous_same_time_amount,
            limit_up_count=breadth.limit_up_count,
            limit_down_count=breadth.limit_down_count,
            limit_timestamp=breadth.limit_timestamp,
            limit_error=breadth.limit_error,
            timestamp=breadth.timestamp,
            turnover_timestamp=breadth.turnover_timestamp,
            quote_error=breadth.quote_error,
            quote_source=breadth.quote_source,
        )
        self._mini_overlay.set_rows(
            [
                MiniOverlayRow(
                    symbol=session.symbol,
                    name=session.name or session.symbol,
                    rsi=session.rsi,
                    price=session.price,
                    change_percent=session.change_percent,
                    intraday=session.watchlist_intraday,
                )
                for session in sessions
            ],
            footer,
        )

    def _set_overlay_sort_mode(self, mode: str) -> None:
        if mode not in {SORT_MODE_RSI, SORT_MODE_CHANGE}:
            return
        self._overlay_sort_mode = mode
        self._update_mini_overlay()
        self._save_ui_preferences()

    def _toggle_intraday_chart(self, symbol: str) -> None:
        self._intraday_chart.cancel_pending_outside_click_hide()
        if self._intraday_chart.isVisible() and self._chart_symbol == symbol:
            self._intraday_chart.hide()
            return
        self._chart_symbol = symbol
        self._update_intraday_chart()
        self._position_intraday_chart()
        self._intraday_chart.show()
        # 悬浮条的鼠标释放事件结束后，Windows 可能会把焦点还给原窗口。
        # 延迟到下一轮事件循环再激活图表，确保 PgUp/PgDn 直接交给图表。
        QTimer.singleShot(0, self._activate_intraday_chart)
        self._request_current_chart_series()

    def _chart_session_for_symbol(self, symbol: str) -> MonitorSession | None:
        session = next((item for item in self._sessions if item.symbol == symbol), None)
        if session is not None:
            return session
        if self._speed_chart_session is not None and self._speed_chart_session.symbol == symbol:
            return self._speed_chart_session
        return None

    @Slot(str)
    def _open_speed_stock_chart(self, symbol: str) -> None:
        entry = next(
            (item for item in self._speed_ranking.entries if item.symbol == symbol), None
        ) if self._speed_ranking is not None else None
        self._open_ranking_chart(
            symbol,
            name=entry.name if entry is not None else None,
            price=entry.price if entry is not None else None,
            change_percent=entry.change_percent if entry is not None else None,
            timestamp=entry.quote_time if entry is not None else None,
        )

    @Slot(str)
    def _open_convertible_rsi_chart(self, symbol: str) -> None:
        entry = self._convertible_rsi_snapshot.entry if self._convertible_rsi_snapshot is not None else None
        self._open_ranking_chart(symbol, name=entry.name if entry is not None and entry.symbol == symbol else None)

    def _open_ranking_chart(
        self, symbol: str, *, name: str | None = None, price: float | None = None,
        change_percent: float | None = None, timestamp: datetime | None = None,
    ) -> None:
        session = self._chart_session_for_symbol(symbol)
        if session is None:
            # A ranking click only previews a company; it never edits the watchlist.
            try:
                engine = self._engine_factory(
                    symbol, self._default_monitoring_period,
                    self._default_buy_rsi_threshold, self._default_sell_rsi_threshold,
                )
            except Exception as error:
                self._logger.warning("%s 分时图初始化失败：%s", symbol, error)
                return
            session = MonitorSession(
                engine=engine, symbol=symbol, period=self._default_monitoring_period,
                buy_threshold=self._default_buy_rsi_threshold,
                sell_threshold=self._default_sell_rsi_threshold,
                name=name or symbol,
                price=price,
                change_percent=change_percent,
                timestamp=timestamp,
            )
            self._speed_chart_session = session
        self._pending_chart_history_requests.clear()
        self._chart_period_index = CHART_PERIODS.index("intraday")
        self._chart_symbol = symbol
        self._intraday_chart.cancel_pending_outside_click_hide()
        self._update_intraday_chart()
        self._position_intraday_chart()
        self._intraday_chart.show()
        QTimer.singleShot(0, self._activate_intraday_chart)
        self._request_current_chart_series()

    def _activate_intraday_chart(self) -> None:
        if not self._intraday_chart.isVisible():
            return
        self._intraday_chart.raise_()
        self._intraday_chart.activateWindow()
        self._intraday_chart.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _update_intraday_chart(self) -> None:
        if self._chart_symbol is None:
            return
        session = self._chart_session_for_symbol(self._chart_symbol)
        if session is None:
            self._intraday_chart.hide()
            self._chart_symbol = None
            return
        period = self._current_chart_period
        series = session.chart_series.get(period)
        if (
            series is not None
            and series.previous_close is None
            and session.quote is not None
            and session.quote.previous_close is not None
            and series.adjustment != "hfq"
        ):
            series = replace(series, previous_close=session.quote.previous_close)
        if period == "intraday" and series is None and session.opening_auction_bars:
            previous_close = None
            if (
                session.price is not None
                and session.change_percent is not None
                and session.change_percent > -100
            ):
                previous_close = session.price / (1 + session.change_percent / 100)
            series = ChartSeries(
                symbol=session.symbol,
                name=session.name or session.symbol,
                period="intraday",
                bars=(),
                previous_close=previous_close,
                auction_bars=session.opening_auction_bars,
            )
        self._intraday_chart.set_data(
            MarketChartData(
                symbol=session.symbol,
                name=session.name or session.symbol,
                price=session.price,
                rsi=session.rsi,
                change_percent=session.change_percent,
                timestamp=session.timestamp,
                period=period,
                series=series,
                quote=session.quote,
                opening_auction_bars=session.opening_auction_bars,
                loading=(session.symbol, period) in self._active_chart_requests,
                error=session.chart_errors.get(period, ""),
                show_call_auction=(
                    self._call_auction_time_active
                    and self._show_call_auction_action.isChecked()
                ),
            )
        )

    @property
    def _current_chart_period(self) -> str:
        return CHART_PERIODS[self._chart_period_index]

    @Slot(int)
    def _change_chart_period(self, step: int) -> None:
        self._pending_chart_history_requests.clear()
        self._chart_period_index = (self._chart_period_index + step) % len(CHART_PERIODS)
        self._update_intraday_chart()
        self._request_current_chart_series()
        self._intraday_chart.setFocus(Qt.FocusReason.ShortcutFocusReason)

    @Slot(str)
    def _select_chart_period(self, period: str) -> None:
        self._pending_chart_history_requests.clear()
        try:
            self._chart_period_index = CHART_PERIODS.index(period)
        except ValueError:
            return
        self._update_intraday_chart()
        self._request_current_chart_series()
        self._intraday_chart.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _refresh_visible_chart(self) -> None:
        self._queue_watchlist_intraday()
        if self._intraday_chart.isVisible():
            self._request_current_chart_series()

    def _queue_watchlist_intraday(self) -> None:
        fetcher = self._watchlist_intraday_fetcher
        if fetcher is None or not self._mini_overlay.isVisible() or self._allow_quit:
            return
        now = monotonic()
        for session in sorted(self._sessions, key=lambda item: item.watchlist_intraday_refresh_at):
            if len(self._active_watchlist_intraday) >= self._watchlist_intraday_pool.maxThreadCount():
                break
            if session.symbol in self._active_watchlist_intraday or session.watchlist_intraday_refresh_at > now:
                continue
            worker = WatchlistIntradayWorker(session, fetcher)
            worker.signals.finished.connect(self._finish_watchlist_intraday)
            self._active_watchlist_intraday.add(session.symbol)
            self._watchlist_intraday_pool.start(worker)

    @Slot(object, object, object)
    def _finish_watchlist_intraday(
        self, session: MonitorSession, series: ChartSeries | None, error: Exception | None,
    ) -> None:
        self._active_watchlist_intraday.discard(session.symbol)
        if not self._allow_quit and any(item is session for item in self._sessions):
            session.watchlist_intraday_refresh_at = monotonic() + 30
            trading_date = live_watchlist_quote_date(session.quote) if session.quote is not None else None
            if (
                series is not None and series.symbol == session.symbol and series.period == "intraday" and series.bars
                and (trading_date is None or series.bars[-1].timestamp.date() >= trading_date)
            ):
                session.watchlist_intraday = merge_watchlist_intraday(
                    session.watchlist_intraday, series, latest_quote=session.quote,
                )
                session.watchlist_intraday_refresh_at = monotonic() + (120 if is_china_market_open() else 900)
                self._update_mini_overlay()
            elif error is not None:
                self._logger.debug("%s 迷你分时加载失败：%s", session.symbol, error)
        self._queue_watchlist_intraday()

    def _request_current_chart_series(self) -> None:
        if self._chart_symbol is None:
            return
        self._request_sector_info()
        session = self._chart_session_for_symbol(self._chart_symbol)
        if session is None:
            return
        period = self._current_chart_period
        request_key = (session.symbol, period)
        if request_key in self._active_chart_requests:
            return
        self._chart_request_id += 1
        request_id = self._chart_request_id
        self._chart_request_history_before[request_id] = None
        self._chart_request_sessions[request_id] = session
        self._chart_request_generations[request_id] = self._chart_adjustment_generation
        worker = ChartUpdateWorker(
            request_id,
            session,
            period,
            self._chart_data_limit,
            adjustment=self._chart_adjustment,
        )
        worker.signals.finished.connect(self._finish_chart_update)
        self._active_chart_requests[request_key] = request_id
        self._update_intraday_chart()
        self._chart_thread_pool.start(worker)

    def _request_sector_info(self) -> None:
        symbol = self._chart_symbol
        if (
            self._sector_info_fetcher is None or symbol is None
            or not self._intraday_chart.isVisible() or self._allow_quit
        ):
            return
        if self._sector_display_symbol != symbol:
            self._sector_display_symbol = symbol
            self._sector_refresh_at = 0.0
            self._intraday_chart.set_sector_info(symbol, loading=True)
        if self._sector_active_symbol is not None or monotonic() < self._sector_refresh_at:
            return
        self._sector_active_symbol = symbol
        fetcher = self._sector_info_fetcher
        worker = RankingUpdateWorker(lambda: fetcher(symbol))
        worker.signals.finished.connect(self._finish_sector_info)
        self._sector_thread_pool.start(worker)

    @Slot(object, object)
    def _finish_sector_info(self, snapshot: SectorOverview | None, error: Exception | None) -> None:
        symbol, self._sector_active_symbol = self._sector_active_symbol, None
        if self._allow_quit or symbol != self._chart_symbol:
            self._request_sector_info()
            return
        self._sector_refresh_at = monotonic() + 30
        if snapshot is not None and snapshot.symbol == symbol:
            self._intraday_chart.set_sector_info(
                symbol, snapshot.industry, snapshot.concepts, snapshot.tooltip,
            )
        else:
            if error is not None:
                self._logger.warning("%s 行业及概念更新失败：%s", symbol, error)
            self._intraday_chart.set_sector_info(symbol, tooltip="板块数据暂不可用")

    @Slot(str)
    def _select_chart_adjustment(self, adjustment: str) -> None:
        if adjustment not in {"qfq", "hfq"} or adjustment == self._chart_adjustment:
            return
        self._chart_adjustment = adjustment
        self._chart_adjustment_generation += 1
        long_periods = {"day", "week", "month", "year"}
        self._active_chart_requests = {
            key: request_id for key, request_id in self._active_chart_requests.items()
            if key[1] not in long_periods
        }
        self._pending_chart_history_requests = {
            key for key in self._pending_chart_history_requests if key[1] not in long_periods
        }
        chart_sessions = self._sessions + (
            [self._speed_chart_session] if self._speed_chart_session is not None else []
        )
        for session in chart_sessions:
            for period in long_periods:
                session.chart_series.pop(period, None)
                session.chart_errors.pop(period, None)
        self._intraday_chart.set_adjustment(adjustment)
        self._update_intraday_chart()
        self._request_current_chart_series()

    @Slot(str)
    def _request_chart_history(self, period: str) -> None:
        if (
            period not in {"day", "week", "month"}
            or self._chart_symbol is None
            or period != self._current_chart_period
        ):
            self._intraday_chart.history_request_finished(period)
            return
        session = self._chart_session_for_symbol(self._chart_symbol)
        if session is None:
            self._intraday_chart.history_request_finished(period)
            return
        series = session.chart_series.get(period)
        if series is None or not series.bars:
            self._intraday_chart.history_request_finished(period)
            return
        request_key = (session.symbol, period)
        if request_key in self._active_chart_requests:
            self._pending_chart_history_requests.add(request_key)
            return
        self._chart_request_id += 1
        request_id = self._chart_request_id
        self._chart_request_history_before[request_id] = series.bars[0].timestamp
        self._chart_request_sessions[request_id] = session
        self._chart_request_generations[request_id] = self._chart_adjustment_generation
        worker = ChartUpdateWorker(
            request_id,
            session,
            period,
            self._chart_data_limit,
            history_before=series.bars[0].timestamp,
            adjustment=self._chart_adjustment,
        )
        worker.signals.finished.connect(self._finish_chart_update)
        self._active_chart_requests[request_key] = request_id
        self._update_intraday_chart()
        self._chart_thread_pool.start(worker)

    @Slot(int, str, str, object, object, object, object)
    def _finish_chart_update(
        self,
        request_id: int,
        symbol: str,
        period: str,
        series: ChartSeries | None,
        quote: MarketQuote | None,
        chart_error: Exception | None,
        quote_error: Exception | None,
    ) -> None:
        history_before = self._chart_request_history_before.pop(request_id, None)
        expected_session = self._chart_request_sessions.pop(request_id, None)
        generation = self._chart_request_generations.pop(request_id, None)
        if (
            period in {"day", "week", "month", "year"}
            and generation is not None
            and generation != self._chart_adjustment_generation
        ):
            return
        loading_history = history_before is not None
        request_key = (symbol, period)
        active_request_id = self._active_chart_requests.get(request_key)
        if active_request_id is not None and active_request_id != request_id:
            return
        self._active_chart_requests.pop(request_key, None)
        history_pending = request_key in self._pending_chart_history_requests
        self._pending_chart_history_requests.discard(request_key)
        session = self._chart_session_for_symbol(symbol)
        if expected_session is not None and session is not expected_session:
            if loading_history:
                self._intraday_chart.history_request_finished(period)
            if self._chart_symbol == symbol and session is not None:
                QTimer.singleShot(0, self._request_current_chart_series)
            return
        if session is None:
            return
        previous_quote = session.quote
        if quote is not None:
            quote = self._merge_display_quote(previous_quote, quote)
            session.quote = quote
            session.name = quote.name or session.name or session.symbol
            session.price = quote.price
            session.change_percent = quote.change_percent
            session.timestamp = quote.timestamp
            self._update_mini_overlay()
        elif quote_error is not None:
            self._logger.warning("%s 行情概览加载失败：%s", symbol, quote_error)
        history_previous_count: int | None = None
        if series is not None and period in {"day", "week", "month", "year"} and series.adjustment != self._chart_adjustment:
            series = None
            chart_error = MarketDataError("复权数据口径不一致，请重新加载图表")
        if series is not None:
            if not loading_history:
                session.chart_errors.pop(period, None)
            if loading_history:
                previous_series = session.chart_series.get(period)
                history_previous_count = (
                    len(previous_series.bars) if previous_series is not None else 0
                )
                merged_series = self._prepend_chart_series(previous_series, series)
                session.chart_series[period] = merged_series
            else:
                refreshed_series = (
                    apply_live_quote(series, quote, previous_quote)
                    if quote is not None
                    else series
                )
                previous_series = session.chart_series.get(period)
                if previous_series is not None and period in {"day", "week", "month"}:
                    merged_series = self._merge_chart_series(
                        previous_series, refreshed_series, prefer_incoming=True
                    )
                    session.chart_series[period] = replace(
                        merged_series,
                        previous_close=(
                            previous_series.previous_close
                            if previous_series.previous_close is not None
                            else refreshed_series.previous_close
                        ),
                    )
                else:
                    session.chart_series[period] = refreshed_series
            if not session.name:
                session.name = series.name
                self._update_mini_overlay()
        elif chart_error is not None:
            if not loading_history:
                session.chart_errors[period] = str(chart_error)
            self._logger.warning("%s %s 图表加载失败：%s", symbol, period, chart_error)
        if self._chart_symbol != symbol or self._current_chart_period != period:
            if loading_history:
                self._intraday_chart.history_request_finished(period)
            return
        if loading_history:
            if series is not None:
                # 合并后的长度减去合并前长度才是实际新增的历史柱数。
                current_count = len(session.chart_series[period].bars)
                previous_count = history_previous_count or 0
                # 只把实际新增的柱数交给图表，避免接口重叠数据改变缩放窗口。
                added_count = max(current_count - previous_count, 0)
                self._intraday_chart.prepend_history(
                    period, added_count, exhausted=added_count == 0
                )
            else:
                self._intraday_chart.history_request_finished(
                    period, exhausted=chart_error is None
                )
        self._update_intraday_chart()
        if history_pending and not loading_history:
            if self._intraday_chart.isVisible():
                QTimer.singleShot(0, lambda: self._request_chart_history(period))
            else:
                self._intraday_chart.history_request_finished(period)

    @staticmethod
    def _prepend_chart_series(
        current: ChartSeries | None, older: ChartSeries
    ) -> ChartSeries:
        return MainWindow._merge_chart_series(current, older, prefer_incoming=False)

    @staticmethod
    def _merge_chart_series(
        current: ChartSeries | None,
        incoming: ChartSeries,
        prefer_incoming: bool,
    ) -> ChartSeries:
        if current is None:
            return incoming
        if current.adjustment != incoming.adjustment:
            raise MarketDataError("不能合并不同复权口径的K线")
        bars_by_timestamp = {bar.timestamp: bar for bar in current.bars}
        if prefer_incoming:
            bars_by_timestamp.update({bar.timestamp: bar for bar in incoming.bars})
        else:
            bars_by_timestamp.update(
                {
                    bar.timestamp: bar
                    for bar in incoming.bars
                    if bar.timestamp not in bars_by_timestamp
                }
            )
        bars = tuple(
            bars_by_timestamp[timestamp]
            for timestamp in sorted(bars_by_timestamp)
        )
        return replace(
            current,
            bars=bars,
            # Older pages must not replace the latest page's reference close;
            # doing so distorts the scale when the user drags back to today.
            previous_close=(
                (
                    incoming.previous_close
                    if prefer_incoming and incoming.previous_close is not None
                    else current.previous_close
                    if current.previous_close is not None
                    else incoming.previous_close
                )
            ),
            is_stale=(
                incoming.is_stale
                if prefer_incoming
                else current.is_stale or incoming.is_stale
            ),
            adjusted_latest_price=(incoming.adjusted_latest_price if prefer_incoming else current.adjusted_latest_price),
            adjusted_latest_timestamp=(incoming.adjusted_latest_timestamp if prefer_incoming else current.adjusted_latest_timestamp),
        )

    @staticmethod
    def _merge_display_quote(
        previous: MarketQuote | None, current: MarketQuote
    ) -> MarketQuote:
        """保留上次快照中本次接口暂未返回的概览字段和买卖五档。"""
        if previous is None:
            return current
        optional_fields = (
            "change_percent",
            "cumulative_volume",
            "cumulative_amount",
            "previous_close",
            "open_price",
            "high_price",
            "low_price",
            "price_change",
            "turnover_rate",
            "amplitude",
            "volume_ratio",
            "average_price",
            "circulating_market_cap",
            "total_market_cap",
            "pe_ratio",
            "pb_ratio",
            "inside_volume",
            "outside_volume",
            "upper_limit",
            "lower_limit",
        )
        replacements = {
            field_name: getattr(previous, field_name)
            for field_name in optional_fields
            if getattr(current, field_name) is None
            and getattr(previous, field_name) is not None
        }
        if not current.name and previous.name:
            replacements["name"] = previous.name
        if not current.bid_levels and previous.bid_levels:
            replacements["bid_levels"] = previous.bid_levels
        if not current.ask_levels and previous.ask_levels:
            replacements["ask_levels"] = previous.ask_levels
        return replace(current, **replacements) if replacements else current

    def _set_chart_auto_hide(self, enabled: bool) -> None:
        self._intraday_chart.set_auto_hide_on_focus_loss(enabled)
        self._save_ui_preferences()

    def _set_show_call_auction(self, enabled: bool) -> None:
        self._update_intraday_chart()
        self._save_ui_preferences()

    def _update_call_auction_visibility(self, now: datetime | None = None) -> None:
        timezone = ZoneInfo("Asia/Shanghai")
        now = datetime.now(timezone) if now is None else now
        if now.tzinfo is not None:
            now = now.astimezone(timezone)
        minute = now.hour * 60 + now.minute
        active = 9 * 60 <= minute < 9 * 60 + 30
        if active == self._call_auction_time_active:
            return
        self._call_auction_time_active = active
        self._show_call_auction_action.setVisible(active)
        self._update_intraday_chart()

    def _quote_panel_collapsed_changed(self, _collapsed: bool) -> None:
        self._position_intraday_chart_if_visible()
        self._save_ui_preferences()

    def _save_ui_preferences(self, *_args) -> None:
        if self._preference_saver is None:
            return
        try:
            self._preference_saver(
                UiPreferences(
                    chart_auto_hide=self._auto_hide_chart_action.isChecked(),
                    chart_indicator=self._intraday_chart.indicator,
                    show_call_auction=self._show_call_auction_action.isChecked(),
                    quote_panel_collapsed=self._intraday_chart.quote_panel_collapsed,
                    overlay_sort_mode=self._overlay_sort_mode,
                    overlay_hidden_fields=self._mini_overlay.hidden_fields(),
                    rsi_alerts_enabled=self._rsi_alerts_enabled,
                )
            )
        except OSError as error:
            self._logger.warning("保存图表设置失败：%s", error)

    def _position_intraday_chart(self) -> None:
        screen = self._mini_overlay.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        gap = 10
        right_x = self._mini_overlay.frameGeometry().right() + gap
        if right_x + self._intraday_chart.width() <= available.right():
            x = right_x
        else:
            x = self._mini_overlay.frameGeometry().left() - self._intraday_chart.width() - gap
        x = max(available.left(), min(x, available.right() - self._intraday_chart.width()))
        y = max(
            available.top(),
            min(
                self._mini_overlay.frameGeometry().top(),
                available.bottom() - self._intraday_chart.height(),
            ),
        )
        self._intraday_chart.move(x, y)

    def _position_intraday_chart_if_visible(self) -> None:
        if self._intraday_chart.isVisible():
            self._position_intraday_chart()

    def _restore_saved_monitors(self, saved_monitors: list[MonitorDefinition]) -> None:
        for definition in saved_monitors:
            if any(session.symbol == definition.symbol for session in self._sessions):
                self._logger.warning("已忽略重复的已保存标的：%s", definition.symbol)
                continue
            try:
                engine = self._engine_factory(
                    definition.symbol,
                    definition.period,
                    definition.buy_threshold,
                    definition.sell_threshold,
                )
                if self._watch_settings_saver is not None or self._watch_settings.rules:
                    self._configure_monitor_rules(engine)
            except (TypeError, ValueError) as error:
                self._logger.warning("无法恢复 %s：%s", definition.symbol, error)
                self._append_event(f"无法恢复 {definition.symbol}：{error}")
                continue
            self._sessions.append(
                MonitorSession(
                    engine,
                    definition.symbol,
                    definition.period,
                    definition.buy_threshold,
                    definition.sell_threshold,
                )
            )
        self._render_table()
        if self._sessions:
            self._table.selectRow(0)
            self.start_monitoring()
            self._append_event(f"已恢复 {len(self._sessions)} 个监控项，已自动开始监控")

    def _update_session_persistence_status(self) -> None:
        protected = bool(self._session_load_error)
        if protected:
            message = "自选读取失败，已保护原数据，暂停保存。请恢复自选或检查数据文件。"
        elif self._session_save_failed:
            message = "自选保存失败，请稍后重试；当前清单尚未保存。"
        else:
            message = self._session_load_notice or ""
        self._session_persistence_label.setText(message)
        self._session_persistence_banner.setVisible(bool(message))
        self._session_recover_button.setVisible(protected)
        self._session_recover_button.setEnabled(self._session_recoverer is not None)
        self._add_button.setEnabled(not protected)
        self._symbol_input.setEnabled(not protected)
        for row in range(self._table.rowCount()):
            self._table.cellWidget(row, 2).setEnabled(not protected)

    def _recover_monitors(self) -> None:
        if not self._session_load_error or self._session_recoverer is None:
            return
        text, accepted = QInputDialog.getMultiLineText(
            self,
            "恢复自选",
            "请输入六位股票/ETF代码，用逗号、空格或换行分隔。\n"
            "使用默认监控周期和 RSI 阈值，确认后保存并恢复清单：",
        )
        if not accepted:
            return
        symbols = list(dict.fromkeys(re.split(r"[,，\s]+", text.strip())))
        if not symbols or any(not re.fullmatch(r"[0-9]{6}", symbol) for symbol in symbols):
            message = "恢复失败：请输入有效的六位代码，不能留空。"
            self._append_event(message)
            self._update_session_persistence_status()
            self._session_persistence_label.setText(
                self._session_persistence_label.text() + " " + message
            )
            return
        definitions = [
            MonitorDefinition(
                symbol,
                self._default_monitoring_period,
                self._default_buy_rsi_threshold,
                self._default_sell_rsi_threshold,
            )
            for symbol in symbols
        ]
        try:
            self._session_recoverer(definitions)
        except Exception as error:
            self._logger.exception("恢复自选失败")
            self._append_event(f"恢复自选失败，原数据仍受保护：{error}")
            self._update_session_persistence_status()
            self._session_persistence_label.setText(
                self._session_persistence_label.text() + " 恢复保存失败，请检查后重试。"
            )
            return
        self.stop_monitoring()
        self._sessions.clear()
        self._session_load_error = None
        self._session_save_failed = False
        self._session_load_notice = f"已恢复 {len(definitions)} 个自选，后续修改会自动保存。"
        self._restore_saved_monitors(definitions)
        self._update_session_persistence_status()
        self._append_event(self._session_load_notice)

    def _save_monitors(self) -> None:
        if self._session_saver is None or self._session_load_error:
            return
        definitions = [
            MonitorDefinition(
                session.symbol,
                session.period,
                session.buy_threshold,
                session.sell_threshold,
            )
            for session in self._sessions
        ]
        try:
            self._session_saver(definitions)
        except Exception as error:
            self._session_save_failed = True
            self._logger.exception("保存监控清单失败")
            self._append_event(f"保存监控清单失败：{error}")
        else:
            self._session_save_failed = False
        self._update_session_persistence_status()

    def _selected_row(self) -> int | None:
        selected_rows = self._table.selectionModel().selectedRows()
        return selected_rows[0].row() if selected_rows else None

    def _selected_session(self) -> MonitorSession | None:
        row = self._selected_row()
        return self._sessions[row] if row is not None else None

    def _append_event(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self._events.append(f"[{timestamp}] {message}")

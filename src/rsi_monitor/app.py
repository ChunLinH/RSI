from dataclasses import replace
import logging
import os
from shutil import copy2
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from rsi_monitor.config import AppConfig, load_config
from rsi_monitor.indicators.rsi import RsiCalculator
from rsi_monitor.market_data.breadth import EastmoneyMarketBreadthProvider
from rsi_monitor.market_data.convertible_rsi import T0RsiScanner
from rsi_monitor.market_data.sector_linkage import SectorLinkageProvider
from rsi_monitor.market_data.security_search import TencentSecuritySearcher
from rsi_monitor.market_data.speed_ranking import fetch_speed_ranking
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider
from rsi_monitor.monitoring.engine import MonitorEngine
from rsi_monitor.monitoring.session_store import MonitorSessionStore
from rsi_monitor.monitoring.watch_settings import (
    WatchSettings, WatchSettingsStore, WeChatSettings, valid_spt,
)
from rsi_monitor.monitoring.watchlist_db import SqliteMonitorSessionStore
from rsi_monitor.notifications.base import NotificationMessage, NotificationProvider, NotificationResult
from rsi_monitor.notifications.console import ConsoleNotificationProvider
from rsi_monitor.notifications.formatters import create_test_notification
from rsi_monitor.notifications.serverchan import ServerChanNotifier
from rsi_monitor.notifications.wxpusher import WxPusherNotifier
from rsi_monitor.signals.evaluator import SignalDetector
from rsi_monitor.ui.main_window import MainWindow
from rsi_monitor.ui.preferences import UiPreferences, UiPreferencesStore
from rsi_monitor.ui.single_instance import (
    activate_existing_window,
    create_single_instance_server,
)


def create_notifier(config: AppConfig) -> NotificationProvider:
    if config.notification_provider == "serverchan":
        return ServerChanNotifier(
            sendkey=config.serverchan_sendkey,
            timeout_seconds=config.notification_request_timeout_seconds,
            enabled=config.notification_enabled,
        )
    if config.notification_provider == "wxpusher":
        return WxPusherNotifier(
            spt=config.wxpusher_spt,
            timeout_seconds=config.notification_request_timeout_seconds,
            enabled=config.notification_enabled,
        )
    return ConsoleNotificationProvider(enabled=config.notification_enabled)


def send_test_notification(config: AppConfig, symbol: str, interval: str) -> NotificationResult:
    return create_notifier(config).send(create_test_notification(symbol, interval))


class _WatchNotifier(NotificationProvider):
    def __init__(self, config: AppConfig, settings: WeChatSettings | None) -> None:
        self._config = config
        self._original = create_notifier(config)
        self.configure(settings)

    def configure(self, settings: WeChatSettings | None) -> None:
        if settings is None or (not settings.enabled and self._config.notification_provider != "wxpusher"):
            self._active = self._original
        else:
            self._active = WxPusherNotifier(
                settings.spt, self._config.notification_request_timeout_seconds, settings.enabled,
            )

    def send(self, message: NotificationMessage) -> NotificationResult:
        return self._active.send(message)


def ensure_config_file(project_root: Path) -> Path:
    """首次运行时从不含密钥的模板创建本地配置。"""
    config_directory = project_root / "config"
    config_path = config_directory / "settings.ini"
    if config_path.exists():
        return config_path

    template_path = config_directory / "settings.example.ini"
    if not template_path.exists():
        bundle_root = getattr(sys, "_MEIPASS", None)
        if bundle_root:
            template_path = Path(bundle_root) / "config" / "settings.example.ini"
    if not template_path.exists():
        raise RuntimeError(f"缺少配置模板：{template_path}")

    config_directory.mkdir(parents=True, exist_ok=True)
    copy2(template_path, config_path)
    logging.getLogger(__name__).info("已创建默认配置：%s", config_path)
    return config_path


def create_engine(
    config: AppConfig,
    symbol: str,
    monitoring_period: str,
    buy_rsi_threshold: float,
    sell_rsi_threshold: float,
    cache_directory: Path | None = None,
    *,
    notifier: NotificationProvider | None = None,
) -> MonitorEngine:
    provider = TencentChinaMarketDataProvider(
        symbol=symbol,
        timeout_seconds=config.market_request_timeout_seconds,
        max_retries=config.max_retries,
        retry_delay_seconds=config.retry_delay_seconds,
        interval=monitoring_period,
        cache_directory=cache_directory,
    )
    return MonitorEngine(
        provider=provider,
        rsi_calculator=RsiCalculator(config.signal_rsi_period),
        additional_rsi_calculators={
            period: RsiCalculator(period)
            for period in config.rsi_periods
            if period != config.signal_rsi_period
        },
        signal_detector=SignalDetector(buy_rsi_threshold, sell_rsi_threshold),
        notifier=notifier if notifier is not None else create_notifier(config),
        price_history_size=config.price_history_size,
        monitoring_period=monitoring_period,
        history_retry_delay_seconds=config.history_retry_delay_seconds,
    )


def configure_logging(config: AppConfig, project_root: Path) -> None:
    log_path = project_root / config.log_file_path
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
        force=True,
    )


def create_monitor_session_store(config: AppConfig, project_root: Path) -> MonitorSessionStore:
    """将监控清单保存在 Windows 用户数据目录，避免更新 EXE 后丢失。"""
    configured_path = Path(config.monitor_state_file_path)
    if configured_path.is_absolute():
        return MonitorSessionStore(configured_path)

    data_root = _user_data_root(project_root)
    state_path = data_root / configured_path.name

    legacy_path = project_root / configured_path
    if data_root == project_root / "RSIWatchData":
        _migrate_file_once(
            state_path,
            (
                _preferred_user_data_root(project_root) / configured_path.name,
                legacy_path,
            ),
            "监控清单",
        )
    elif state_path != legacy_path:
        _migrate_file_once(state_path, (legacy_path,), "监控清单")
    return MonitorSessionStore(state_path)


def create_market_cache_directory(config: AppConfig, project_root: Path) -> Path:
    configured_path = Path(config.market_cache_directory)
    return (
        configured_path
        if configured_path.is_absolute()
        else _user_data_root(project_root) / configured_path
    )


def create_ui_preferences_store(project_root: Path) -> UiPreferencesStore:
    data_root = _user_data_root(project_root)
    preferences_path = data_root / "ui_preferences.json"
    if data_root == project_root / "RSIWatchData":
        _migrate_file_once(
            preferences_path,
            (_preferred_user_data_root(project_root) / "ui_preferences.json",),
            "界面设置",
        )
    return UiPreferencesStore(preferences_path)


def _user_data_root(project_root: Path) -> Path:
    fallback_root = project_root / "RSIWatchData"
    if fallback_root.is_dir():
        return fallback_root

    preferred_root = _preferred_user_data_root(project_root)
    try:
        preferred_root.mkdir(parents=True, exist_ok=True)
        return preferred_root
    except OSError as error:
        fallback_root.mkdir(parents=True, exist_ok=True)
        logging.getLogger(__name__).warning(
            "无法使用用户数据目录 %s（%s），保存目录已回退到 %s",
            preferred_root,
            error,
            fallback_root,
        )
        return fallback_root


def _preferred_user_data_root(project_root: Path) -> Path:
    return Path(os.environ.get("LOCALAPPDATA", project_root)) / "RSIWatch"


def _migrate_file_once(
    target: Path, sources: tuple[Path, ...], description: str
) -> None:
    if target.exists():
        return
    logger = logging.getLogger(__name__)
    for source in dict.fromkeys(sources):
        if source == target or not source.exists():
            continue
        if target.exists():
            return
        try:
            copy2(source, target)
        except OSError as error:
            logger.warning(
                "无法将旧%s从 %s 迁移到 %s：%s",
                description,
                source,
                target,
                error,
            )
            if target.exists():
                return
            continue
        logger.info("已迁移旧%s到 %s", description, target)
        return


def main() -> None:
    project_root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    config = load_config(ensure_config_file(project_root))
    if "--verify-watchlist-intraday" in sys.argv:
        config = replace(config, notification_enabled=False)
    configure_logging(config, project_root)
    application = QApplication(sys.argv)
    legacy_store = create_monitor_session_store(config, project_root)
    database_path = legacy_store.path.with_suffix(".sqlite3")
    instance_server = create_single_instance_server(application, database_path)
    if instance_server is None:
        return
    monitor_session_store = SqliteMonitorSessionStore(database_path, legacy_store)
    saved_monitors = monitor_session_store.load()
    logging.getLogger(__name__).info(
        "自选加载：%s，%d 个，状态：%s",
        database_path,
        len(saved_monitors),
        monitor_session_store.load_error or "正常",
    )
    market_cache_directory = create_market_cache_directory(config, project_root)
    market_breadth_provider = EastmoneyMarketBreadthProvider(
        timeout_seconds=config.market_request_timeout_seconds,
        max_retries=config.max_retries,
        retry_delay_seconds=config.retry_delay_seconds,
        cache_directory=market_cache_directory,
    )
    application.aboutToQuit.connect(market_breadth_provider.close)
    t0_rsi_scanner = T0RsiScanner(timeout_seconds=min(config.market_request_timeout_seconds, 3))
    application.aboutToQuit.connect(t0_rsi_scanner.close)
    sector_linkage_provider = SectorLinkageProvider(
        timeout_seconds=min(config.market_request_timeout_seconds, 3)
    )
    security_searcher = TencentSecuritySearcher(
        timeout_seconds=min(config.market_request_timeout_seconds, 3),
        max_retries=1,
        retry_delay_seconds=0,
    )
    preferences_store = create_ui_preferences_store(project_root)
    preferences = preferences_store.load(
        UiPreferences(
            chart_auto_hide=config.chart_auto_hide_on_focus_loss,
            chart_indicator=config.chart_default_indicator,
            show_call_auction=config.chart_show_call_auction,
            quote_panel_collapsed=config.chart_quote_panel_collapsed,
            overlay_sort_mode="rsi",
        )
    )
    watch_settings_store = WatchSettingsStore(_user_data_root(project_root) / "watch_alerts.json")
    watch_settings_error = None
    try:
        watch_settings = watch_settings_store.load()
    except (OSError, TypeError, ValueError, KeyError):
        logging.getLogger(__name__).warning("无法读取盯盘设置：%s", watch_settings_store.path)
        watch_settings_error = "原盯盘设置读取失败，已保留原文件。请检查数据目录中的 watch_alerts.json。"
        watch_settings = WatchSettings(legacy_rsi_enabled=False)
    verification_mode = "--verify-watchlist-intraday" in sys.argv
    notifier = _WatchNotifier(config, None if verification_mode else watch_settings.wechat)

    def save_watch_settings(settings: WatchSettings) -> None:
        watch_settings_store.save(settings)
        notifier.configure(None if verification_mode else settings.wechat)

    def test_wechat(spt: str) -> NotificationResult:
        sender = WxPusherNotifier(spt, config.notification_request_timeout_seconds, enabled=True)
        return sender.send(NotificationMessage("RSIWatch 测试通知", "RSIWatch 微信 ClawBot 测试通知。"))

    window = MainWindow(
        engine_factory=lambda symbol, period, buy, sell: create_engine(
            config, symbol, period, buy, sell, market_cache_directory, notifier=notifier,
        ),
        initial_symbol=config.symbol,
        monitoring_periods=config.allowed_monitoring_periods,
        default_monitoring_period=config.default_monitoring_period,
        default_buy_rsi_threshold=config.buy_rsi_threshold,
        default_sell_rsi_threshold=config.sell_rsi_threshold,
        rsi_periods=config.rsi_periods,
        signal_rsi_period=config.signal_rsi_period,
        test_notification_sender=lambda symbol, interval: notifier.send(
            create_test_notification(symbol, interval)
        ),
        refresh_interval_seconds=config.refresh_interval_seconds,
        saved_monitors=saved_monitors,
        session_saver=monitor_session_store.save,
        session_load_error=monitor_session_store.load_error,
        session_load_notice=monitor_session_store.notice,
        session_recoverer=monitor_session_store.recover,
        chart_data_limit=config.chart_data_limit,
        initial_chart_auto_hide=preferences.chart_auto_hide,
        initial_chart_indicator=preferences.chart_indicator,
        initial_chart_adjustment="qfq",
        initial_show_call_auction=preferences.show_call_auction,
        initial_quote_panel_collapsed=preferences.quote_panel_collapsed,
        initial_overlay_sort_mode=preferences.overlay_sort_mode,
        initial_overlay_hidden_fields=preferences.overlay_hidden_fields,
        initial_rsi_alerts_enabled=preferences.rsi_alerts_enabled,
        watch_settings=watch_settings,
        watch_settings_saver=save_watch_settings,
        watch_settings_error=watch_settings_error,
        default_wechat_settings=WeChatSettings(
            config.notification_enabled and config.notification_provider == "wxpusher",
            config.wxpusher_spt
            if config.notification_provider == "wxpusher" and valid_spt(config.wxpusher_spt)
            else "",
        ),
        wechat_test_sender=test_wechat,
        preference_saver=preferences_store.save,
        chart_refresh_interval_seconds=config.chart_refresh_interval_seconds,
        market_breadth_fetcher=market_breadth_provider.fetch_live,
        speed_ranking_fetcher=lambda: fetch_speed_ranking(
            timeout_seconds=min(config.market_request_timeout_seconds, 3)
        ),
        convertible_rsi_fetcher=t0_rsi_scanner.fetch,
        sector_info_fetcher=sector_linkage_provider.fetch,
        watchlist_intraday_fetcher=lambda symbol: TencentChinaMarketDataProvider(
            symbol, min(config.market_request_timeout_seconds, 3), 1, 0,
        ).fetch_chart_series("intraday", 242),
        security_searcher=security_searcher.search,
    )
    instance_server.newConnection.connect(
        lambda: activate_existing_window(instance_server, window.restore_from_tray)
    )
    application.setQuitOnLastWindowClosed(not window.has_system_tray)
    window.show()
    if "--verify-charts" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_check import start_packaged_chart_check

        parser = ArgumentParser()
        parser.add_argument("--verify-charts", required=True)
        parser.add_argument("--verify-symbol", default="300750")
        options, _ = parser.parse_known_args()
        start_packaged_chart_check(window, options.verify_charts, options.verify_symbol)
    elif "--verify-auction-window" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_auction_check import start_packaged_auction_check

        parser = ArgumentParser()
        parser.add_argument("--verify-auction-window", required=True)
        parser.add_argument("--verify-symbol", default="300604")
        options, _ = parser.parse_known_args()
        start_packaged_auction_check(window, options.verify_auction_window, options.verify_symbol)
    elif "--verify-market-breadth" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_breadth_check import start_packaged_breadth_check

        parser = ArgumentParser()
        parser.add_argument("--verify-market-breadth", required=True)
        options, _ = parser.parse_known_args()
        start_packaged_breadth_check(window, options.verify_market_breadth)
    elif "--verify-chart-pan" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_pan_check import start_packaged_pan_check

        parser = ArgumentParser()
        parser.add_argument("--verify-chart-pan", required=True)
        parser.add_argument("--verify-symbol", default="600000")
        options, _ = parser.parse_known_args()
        start_packaged_pan_check(window, options.verify_chart_pan, options.verify_symbol)
    elif "--verify-price-axis" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_check import start_packaged_axis_check

        parser = ArgumentParser()
        parser.add_argument("--verify-price-axis", required=True)
        parser.add_argument("--verify-symbol", default="000001")
        options, _ = parser.parse_known_args()
        start_packaged_axis_check(window, options.verify_price_axis, options.verify_symbol)
    elif "--verify-zoom-layout" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_check import start_packaged_zoom_layout_check

        parser = ArgumentParser()
        parser.add_argument("--verify-zoom-layout", required=True)
        parser.add_argument("--verify-symbol", default="300604")
        options, _ = parser.parse_known_args()
        start_packaged_zoom_layout_check(window, options.verify_zoom_layout, options.verify_symbol)
    elif "--verify-historical-turnover" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_turnover_check import start_packaged_turnover_check

        parser = ArgumentParser()
        parser.add_argument("--verify-historical-turnover", required=True)
        parser.add_argument("--verify-symbol", default="159558")
        options, _ = parser.parse_known_args()
        start_packaged_turnover_check(window, options.verify_historical_turnover, options.verify_symbol)
    elif "--verify-convertible-rsi" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_convertible_rsi_check import start_packaged_convertible_rsi_check

        parser = ArgumentParser()
        parser.add_argument("--verify-convertible-rsi", required=True)
        options, _ = parser.parse_known_args()
        start_packaged_convertible_rsi_check(window, options.verify_convertible_rsi)
    elif "--verify-sector-linkage" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_sector_check import start_packaged_sector_check

        parser = ArgumentParser()
        parser.add_argument("--verify-sector-linkage", required=True)
        options, _ = parser.parse_known_args()
        start_packaged_sector_check(window, options.verify_sector_linkage)
    elif "--verify-watchlist-intraday" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_watchlist_intraday_check import start_packaged_watchlist_intraday_check

        parser = ArgumentParser()
        parser.add_argument("--verify-watchlist-intraday", required=True)
        parser.add_argument("--verify-preferences-roundtrip", action="store_true")
        parser.add_argument("--verify-roundtrip-symbol")
        options, _ = parser.parse_known_args()
        if options.verify_roundtrip_symbol and not options.verify_preferences_roundtrip:
            parser.error("--verify-roundtrip-symbol requires --verify-preferences-roundtrip")
        start_packaged_watchlist_intraday_check(
            window, options.verify_watchlist_intraday,
            preferences_roundtrip=options.verify_preferences_roundtrip,
            roundtrip_symbol=options.verify_roundtrip_symbol,
        )
    elif "--verify-speed-ranking" in sys.argv:
        from argparse import ArgumentParser
        from rsi_monitor.ui.packaged_speed_check import start_packaged_speed_check

        parser = ArgumentParser()
        parser.add_argument("--verify-speed-ranking", required=True)
        parser.add_argument("--verify-speed-symbol")
        options, _ = parser.parse_known_args()
        start_packaged_speed_check(window, options.verify_speed_ranking, options.verify_speed_symbol)
    sys.exit(application.exec())

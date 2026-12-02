from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, time
from html import escape
from math import isfinite

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QCursor,
    QGuiApplication,
    QHelpEvent,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from rsi_monitor.market_data.base import ChartSeries
from rsi_monitor.market_data.convertible_rsi import (
    MIN_T0_AMPLITUDE,
    MIN_T0_MARKET_CAP,
    ConvertibleRsiSnapshot,
)
from rsi_monitor.market_data.speed_ranking import SpeedRankingSnapshot
from rsi_monitor.ui.chart_calculations import intraday_time_ratio
from rsi_monitor.ui.preferences import DEFAULT_OVERLAY_HIDDEN_FIELDS, OVERLAY_FIELDS


SORT_MODE_RSI = "rsi"
SORT_MODE_CHANGE = "change_percent"
SORT_MODES = (SORT_MODE_RSI, SORT_MODE_CHANGE)
_MORNING_OPEN, _MORNING_CLOSE = time(9, 30), time(11, 30)
_AFTERNOON_OPEN, _AFTERNOON_CLOSE = time(13), time(15)
_HEADER_DISPLAY_FIELDS = (
    ("title", "盯盘标题"), ("sort", "排序按钮"), ("speed", "3 分钟涨速"), ("tzero", "T+0 低 RSI"),
)
_QUOTE_DISPLAY_FIELDS = (
    ("name", "名称"), ("code", "代码"), ("trend", "迷你分时"), ("rsi", "RSI(6) 数值"),
    ("price", "现价"), ("change", "涨跌幅"),
)
_FOOTER_DISPLAY_FIELDS = (
    ("market", "全A标题"), ("advancers", "上涨家数"), ("decliners", "下跌家数"), ("flat", "平盘家数"),
    ("average", "全A均涨"), ("limit_up", "涨停家数"), ("limit_down", "跌停家数"),
    ("turnover", "沪深成交额"), ("difference", "较上日同刻成交额差"),
)
MINI_OVERLAY_FIELD_GROUPS = (
    ("顶部", _HEADER_DISPLAY_FIELDS), ("行情列", _QUOTE_DISPLAY_FIELDS), ("底部统计", _FOOTER_DISPLAY_FIELDS),
)
_QUOTE_FIELDS = frozenset(key for key, _ in _QUOTE_DISPLAY_FIELDS)
_FOOTER_FIELDS = frozenset(key for key, _ in _FOOTER_DISPLAY_FIELDS)
_FOOTER_DETAILS = _FOOTER_FIELDS - {"market", "advancers", "decliners"}


def _display_settings_icon() -> QIcon:
    # Draw at twice the logical size to keep thin strokes sharp on scaled displays.
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#b0b0b0"), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for y, knob in ((4, 6), (8, 10), (12, 7)):
        painter.drawLine(QPointF(2, y), QPointF(14, y))
        painter.drawLine(QPointF(knob, y - 1.5), QPointF(knob, y + 1.5))
    painter.end()
    return QIcon(pixmap)


@dataclass(frozen=True)
class MiniOverlayRow:
    symbol: str
    name: str
    rsi: float | None
    price: float | None
    change_percent: float | None
    intraday: ChartSeries | None = None


@dataclass(frozen=True)
class MiniOverlayFooter:
    name: str
    up_count: int | None
    down_count: int | None
    flat_count: int | None
    change_percent: float | None
    turnover_amount: float | None = None
    previous_same_time_amount: float | None = None
    limit_up_count: int | None = None
    limit_down_count: int | None = None
    limit_timestamp: datetime | None = None
    limit_error: str | None = None
    average_change_percent: float | None = None
    average_stock_count: int | None = None
    average_timestamp: datetime | None = None
    average_error: str | None = None
    timestamp: datetime | None = None
    turnover_timestamp: datetime | None = None
    quote_error: str | None = None
    quote_source: str = "东方财富"


class _IntradaySparkline(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(52, 18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._series: ChartSeries | None = None
        self._points: tuple[tuple[float, float], ...] = ()
        self._previous_close: float | None = None

    def set_series(self, series: ChartSeries | None) -> None:
        if series is self._series:
            return
        self._series = series
        self._points = ()
        self._previous_close = None
        if series is not None and series.period == "intraday" and series.bars:
            trading_day = series.bars[-1].timestamp.date()
            self._points = tuple(
                (intraday_time_ratio(bar.timestamp), bar.close)
                for bar in series.bars
                if bar.timestamp.date() == trading_day
                and (
                    _MORNING_OPEN <= bar.timestamp.time() <= _MORNING_CLOSE
                    or _AFTERNOON_OPEN <= bar.timestamp.time() <= _AFTERNOON_CLOSE
                )
                and isfinite(bar.close) and bar.close > 0
            )
            previous_close = series.previous_close
            if previous_close is not None and isfinite(previous_close) and previous_close > 0:
                self._previous_close = previous_close
        self.update()

    def paintEvent(self, event) -> None:
        if not self._points:
            return
        closes = tuple(price for _, price in self._points)
        previous_close = self._previous_close
        prices = closes if previous_close is None else (*closes, previous_close)
        low, high = min(prices), max(prices)
        center_price = (high + low) / 2
        scale = max(center_price * 0.001, (high - low) / 2)
        center_y = self.height() / 2
        start_ratio = self._points[0][0]
        time_span = self._points[-1][0] - start_ratio
        x_scale = (self.width() - 4) / time_span if time_span > 0 else 0.0
        y_scale = (center_y - 2) / scale
        points = [
            QPointF(
                2.0 + (ratio - start_ratio) * x_scale,
                center_y - (price - center_price) * y_scale,
            )
            for ratio, price in self._points
        ]
        change = closes[-1] - previous_close if previous_close is not None else None
        color = QColor(MiniOverlay._color_for_change(change))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        line = QPainterPath(points[0])
        for point in points[1:]:
            line.lineTo(point)
        endpoint = points[-1]
        if previous_close is not None:
            reference_y = center_y - (previous_close - center_price) * y_scale
            painter.setPen(QPen(QColor(176, 176, 176, 110), 0.6, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(1, reference_y), QPointF(self.width() - 1, reference_y))
        painter.setPen(QPen(
            color, 0.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
        ))
        painter.drawPath(line)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(endpoint, 0.9, 0.9)


class MiniOverlay(QWidget):
    """最小化后显示的透明、置顶行情摘要。"""

    geometry_changed = Signal()
    sort_mode_changed = Signal(str)
    hidden_fields_changed = Signal(object)
    speed_stock_clicked = Signal(str)
    convertible_rsi_clicked = Signal(str)

    def __init__(
        self,
        restore_callback: Callable[[], None],
        hide_callback: Callable[[], None],
        quit_callback: Callable[[], None],
        row_clicked_callback: Callable[[str], None] | None = None,
        sort_mode: str = SORT_MODE_RSI,
        *,
        hidden_fields: Iterable[str] = DEFAULT_OVERLAY_HIDDEN_FIELDS,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setWindowTitle("RSI 行情摘要")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setObjectName("miniOverlay")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setStyleSheet(
            """
            #miniOverlay {
                background-color: transparent;
                border: none;
            }
            QLabel#overlayTitle {
                color: #b0b0b0;
                font-size: 13px;
                font-weight: 600;
            }
            QToolButton#sortButton {
                color: #b0b0b0;
                background-color: transparent;
                border: 1px solid rgba(176, 176, 176, 0.5);
                border-radius: 7px;
                padding: 3px 8px;
                font-size: 11px;
            }
            QToolButton#sortButton:hover {
                color: #31a24c;
                border-color: #31a24c;
            }
            QToolButton#sortButton:pressed {
                color: #31a24c;
            }
            QToolButton#overlayDisplaySettings {
                background: transparent;
                border: none;
            }
            QToolButton#overlayDisplaySettings:hover {
                background: rgba(176, 176, 176, 0.18);
                border-radius: 4px;
            }
            QMenu#sortMenu {
                padding: 4px;
            }
            QMenu#sortMenu::item {
                padding: 7px 22px 7px 10px;
                border-radius: 5px;
            }
            QFrame#overlayDivider {
                background-color: rgba(176, 176, 176, 0.35);
                border: none;
                max-height: 1px;
            }
            """
        )
        self._restore_callback = restore_callback
        self._hide_callback = hide_callback
        self._quit_callback = quit_callback
        self._row_clicked_callback = row_clicked_callback or (lambda symbol: None)
        self._sort_mode = SORT_MODE_RSI
        self._hidden_fields = frozenset(hidden_fields) & OVERLAY_FIELDS
        self._speed_snapshot: SpeedRankingSnapshot | None = None
        self._speed_expanded = False
        self._convertible_rsi_ready = False
        self._pressed_speed_symbol: str | None = None
        self._pressed_convertible_symbol: str | None = None
        self._drag_offset: QPoint | None = None
        self._pressed_row: int | None = None
        self._press_global_position: QPoint | None = None
        self._drag_started = False
        self._drag_timer = QTimer(self)
        self._drag_timer.setInterval(16)
        self._drag_timer.timeout.connect(self._continue_drag)
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(12, 10, 12, 10)
        self._root_layout.setSpacing(7)
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)
        self._title_label = QLabel(self)
        self._title_label.setObjectName("overlayTitle")
        self._title_label.setTextFormat(Qt.TextFormat.RichText)
        self._title_label.setText(
            '<span style="color:#73cda9">●</span>&nbsp;&nbsp;RSI 盯盘'
        )
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header_layout.addWidget(self._title_label)
        header_layout.addStretch()
        self._sort_button = QToolButton(self)
        self._sort_button.setObjectName("sortButton")
        self._sort_button.setToolTip("选择悬浮窗排序方式")
        self._sort_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self._sort_button.setFixedHeight(27)
        self._sort_button.setMinimumWidth(112)
        self._sort_menu = QMenu(self)
        self._sort_menu.setObjectName("sortMenu")
        self._sort_button.setMenu(self._sort_menu)
        self._sort_actions = {}
        for mode, label in (
            (SORT_MODE_RSI, "RSI(6) 从高到低"),
            (SORT_MODE_CHANGE, "涨跌% 从高到低"),
        ):
            action = self._sort_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(
                lambda _checked=False, selected_mode=mode: self.set_sort_mode(
                    selected_mode, emit=True
                )
            )
            self._sort_actions[mode] = action
        header_layout.addWidget(self._sort_button)
        self._display_button = QToolButton(self)
        self._display_button.setObjectName("overlayDisplaySettings")
        self._display_button.setAccessibleName("浮窗设置")
        self._display_button.setToolTip("浮窗设置")
        self._display_button.setIcon(_display_settings_icon())
        self._display_button.setFixedSize(26, 27)
        self._display_menu = self._create_display_menu()
        self._display_button.clicked.connect(self.show_display_settings)
        header_layout.addWidget(self._display_button)
        compact_header = QVBoxLayout()
        compact_header.setContentsMargins(0, 0, 0, 0)
        compact_header.setSpacing(0)
        compact_header.addLayout(header_layout)
        self._speed_line = QWidget(self)
        self._speed_line.setFixedHeight(22)
        speed_layout = QHBoxLayout(self._speed_line)
        speed_layout.setContentsMargins(0, 0, 0, 0)
        speed_layout.setSpacing(6)
        self._speed_status = QLabel("3分速", self._speed_line)
        self._speed_status.setFixedWidth(34)
        self._speed_status.setStyleSheet("color: #b0b0b0; font-size: 11px;")
        speed_layout.addWidget(self._speed_status)
        self._speed_buttons: list[QToolButton] = []
        self._speed_labels: list[tuple[QLabel, QLabel]] = []
        for _ in range(3):
            button = QToolButton(self._speed_line)
            button.setObjectName("speedStock")
            button.setFixedHeight(22)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet(
                "QToolButton { background-color: transparent; border: none; padding: 0; }"
            )
            button_layout = QHBoxLayout(button)
            button_layout.setContentsMargins(0, 0, 0, 0)
            button_layout.setSpacing(4)
            name, speed = QLabel("--", button), QLabel("", button)
            for label in (name, speed):
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                label.setStyleSheet("color: #b0b0b0; font-size: 11px;")
            button_layout.addStretch()
            button_layout.addWidget(name)
            button_layout.addWidget(speed)
            button_layout.addStretch()
            button.pressed.connect(
                lambda stock_button=button: self._capture_speed_symbol(stock_button)
            )
            button.clicked.connect(self._open_pressed_speed_stock)
            button.setEnabled(False)
            speed_layout.addWidget(button, 1)
            self._speed_buttons.append(button)
            self._speed_labels.append((name, speed))
        self._speed_toggle = QToolButton(self._speed_line)
        self._speed_toggle.setObjectName("speedToggle")
        self._speed_toggle.setText("⌄")
        self._speed_toggle.setFixedSize(16, 22)
        self._speed_toggle.setToolTip("展开涨速详情")
        self._speed_toggle.setEnabled(False)
        self._speed_toggle.setStyleSheet(
            "color: #b0b0b0; background-color: transparent; border: none; padding: 0;"
        )
        self._speed_toggle.clicked.connect(self._toggle_speed_details)
        speed_layout.addWidget(self._speed_toggle)
        compact_header.addWidget(self._speed_line)
        self._speed_details = QWidget(self)
        details_layout = QVBoxLayout(self._speed_details)
        details_layout.setContentsMargins(0, 3, 0, 3)
        details_layout.setSpacing(2)
        self._speed_detail_labels: list[QLabel] = []
        for _ in range(3):
            label = QLabel(self._speed_details)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet("color: #b0b0b0; font-size: 11px;")
            details_layout.addWidget(label)
            self._speed_detail_labels.append(label)
        self._speed_detail_time = QLabel(self._speed_details)
        self._speed_detail_time.setStyleSheet("color: #909090; font-size: 11px;")
        details_layout.addWidget(self._speed_detail_time)
        self._speed_details.hide()
        compact_header.addWidget(self._speed_details)
        self._convertible_rsi_line = self._create_convertible_rsi_line()
        self._convertible_rsi_line.hide()
        compact_header.addWidget(self._convertible_rsi_line)
        self._root_layout.addLayout(compact_header)
        self._header_divider = QFrame(self)
        self._header_divider.setObjectName("overlayDivider")
        self._header_divider.setFrameShape(QFrame.Shape.HLine)
        self._header_divider.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._root_layout.addWidget(self._header_divider)
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(4)
        self._root_layout.addLayout(self._rows_layout)
        self._rows: list[MiniOverlayRow] = []
        self._footer: MiniOverlayFooter | None = None
        self._row_labels: list[tuple[QLabel, QLabel, QLabel, QLabel]] = []
        self._sparklines: list[_IntradaySparkline] = []
        self._footer_present = False
        self.set_sort_mode(sort_mode)
        # 透明拖动层放在文字下方，专门接收文字间隙的鼠标事件。
        # 文字标签本身鼠标穿透到这里，因此整块悬浮窗都能拖动。
        self._drag_surface = QWidget(self)
        self._drag_surface.setStyleSheet("background-color: rgba(0, 0, 0, 0.01);")
        self._drag_surface.setCursor(Qt.CursorShape.ArrowCursor)
        self._drag_surface.installEventFilter(self)
        self._update_header_visibility()
        self._header_divider.hide()

    def _create_display_menu(self) -> QMenu:
        menu = QMenu(self)
        # The checkboxes stay open while several display fields are adjusted.
        panel = QWidget(menu)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        self._display_checks: dict[str, QCheckBox] = {}
        for title, fields in MINI_OVERLAY_FIELD_GROUPS:
            layout.addWidget(QLabel(title, panel))
            check_layout = QGridLayout()
            check_layout.setHorizontalSpacing(12)
            for index, (key, label) in enumerate(fields):
                check = QCheckBox(label, panel)
                check.setChecked(key not in self._hidden_fields)
                check.toggled.connect(lambda shown, field=key: self._toggle_display_field(field, shown))
                check_layout.addWidget(check, index // 3, index % 3)
                self._display_checks[key] = check
            layout.addLayout(check_layout)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        return menu

    def show_display_settings(self) -> None:
        self._display_menu.popup(self._display_button.mapToGlobal(self._display_button.rect().bottomLeft()))

    def hidden_fields(self) -> frozenset[str]:
        return self._hidden_fields

    def set_hidden_fields(self, fields: Iterable[str], *, emit: bool = False) -> None:
        hidden_fields = frozenset(fields) & OVERLAY_FIELDS
        if hidden_fields == self._hidden_fields:
            return
        self._hidden_fields = hidden_fields
        for field, check in self._display_checks.items():
            was_blocked = check.blockSignals(True)
            check.setChecked(field not in hidden_fields)
            check.blockSignals(was_blocked)
        self._update_header_visibility()
        self.set_rows(self._rows, self._footer)
        if emit:
            self.hidden_fields_changed.emit(hidden_fields)

    def _toggle_display_field(self, field: str, shown: bool) -> None:
        fields = self._hidden_fields - {field} if shown else self._hidden_fields | {field}
        self.set_hidden_fields(fields, emit=True)

    def _update_header_visibility(self) -> None:
        self._title_label.setVisible("title" not in self._hidden_fields)
        self._sort_button.setVisible("sort" not in self._hidden_fields)
        self._speed_line.setVisible("speed" not in self._hidden_fields)
        self._speed_details.setVisible(self._speed_expanded and "speed" not in self._hidden_fields)
        self._convertible_rsi_line.setVisible(self._convertible_rsi_ready and "tzero" not in self._hidden_fields)

    def set_speed_ranking(
        self,
        snapshot: SpeedRankingSnapshot | None,
        error: str | Exception | None = None,
        *,
        market_open: bool = True,
    ) -> None:
        if snapshot is not None:
            self._speed_snapshot = snapshot
        entries = self._speed_snapshot.entries[:3] if self._speed_snapshot else ()
        outdated = [
            entry.quote_time is None
            or (datetime.now(entry.quote_time.tzinfo) - entry.quote_time).total_seconds() > 15
            for entry in entries
        ]
        if not market_open:
            status = "休市"
        elif error:
            status = "中断"
        elif any(outdated):
            status = "延迟"
        else:
            status = "3分速"
        self._speed_status.setText(status)
        source_times = [
            entry.quote_time.strftime("%Y-%m-%d %H:%M:%S")
            if entry.quote_time is not None else "行情时间未提供"
            for entry in entries
        ]
        status_tooltip = "沪深主板 / 创业板 · 最近3分钟涨速 · 每3秒刷新"
        if error:
            status_tooltip += f"\n获取中断：{error}"
        if source_times:
            status_tooltip += "\n行情时间：" + " / ".join(source_times)
        self._speed_status.setToolTip(status_tooltip)
        for index, (button, (name, speed), detail) in enumerate(zip(
            self._speed_buttons, self._speed_labels, self._speed_detail_labels, strict=True
        )):
            if index >= len(entries):
                name.setText("--")
                speed.setText("")
                button.setProperty("speedSymbol", None)
                button.setEnabled(False)
                button.setToolTip("")
                detail.hide()
                continue
            entry = entries[index]
            name.setText(entry.name)
            speed.setText(self._format_change(entry.speed_percent))
            muted = bool(error) or not market_open or outdated[index]
            color = "#909090" if muted else self._color_for_change(entry.speed_percent)
            name.setStyleSheet(
                f"color: {'#909090' if muted else '#b0b0b0'}; font-size: 11px;"
            )
            speed.setStyleSheet(f"color: {color}; font-size: 11px;")
            button.setProperty("speedSymbol", entry.symbol)
            button.setAccessibleName(f"查看{entry.name}{entry.symbol}分时图")
            button.setEnabled(True)
            price = "--" if entry.price is None else f"{entry.price:.3f}"
            tooltip = (
                f"{entry.name} {entry.symbol}\n3分钟涨速 {self._format_change(entry.speed_percent)}"
                f" · 当日 {self._format_change(entry.change_percent)}"
                f"\n行情时间：{source_times[index]}\n点击公司名称打开分时图"
            )
            if outdated[index] and market_open:
                tooltip += "\n此条行情已延迟"
            button.setToolTip(tooltip)
            quote_time = (
                entry.quote_time.strftime("%H:%M:%S")
                if entry.quote_time is not None else "时间未提供"
            )
            detail.setText(
                f"{entry.name} {entry.symbol}    价 {price}    "
                f"当日 {self._format_change(entry.change_percent)}    {quote_time}"
            )
            detail.setToolTip(tooltip)
            detail.show()
        self._speed_toggle.setEnabled(bool(entries))
        self._speed_detail_time.setText(
            "行情源时间见各行 · " + ("休市快照" if not market_open else status)
        )
        self._root_layout.activate()
        self.adjustSize()

    def _capture_speed_symbol(self, button: QToolButton) -> None:
        self._pressed_speed_symbol = button.property("speedSymbol")

    def _open_pressed_speed_stock(self) -> None:
        symbol, self._pressed_speed_symbol = self._pressed_speed_symbol, None
        if symbol:
            self.speed_stock_clicked.emit(symbol)

    def _toggle_speed_details(self) -> None:
        expanded = not self._speed_expanded
        self._speed_expanded = expanded
        self._update_header_visibility()
        self._speed_toggle.setText("⌃" if expanded else "⌄")
        self._speed_toggle.setToolTip("收起涨速详情" if expanded else "展开涨速详情")
        self._root_layout.activate()
        self.adjustSize()

    def _create_convertible_rsi_line(self) -> QWidget:
        line = QWidget(self)
        line.setObjectName("convertibleRsiLine")
        line.setFixedHeight(20)
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._convertible_rsi_label = QLabel("T+0 RSI<10", line)
        self._convertible_rsi_label.setTextFormat(Qt.TextFormat.PlainText)
        self._convertible_rsi_label.setStyleSheet("color: #b0b0b0; font-size: 11px;")
        self._convertible_rsi_name = QToolButton(line)
        self._convertible_rsi_name.setStyleSheet(
            "QToolButton { color: #b0b0b0; background: transparent; border: none; padding: 0; font-size: 11px; }"
            "QToolButton:hover:enabled { color: #5dcc8a; }"
        )
        self._convertible_rsi_name.pressed.connect(self._capture_convertible_symbol)
        self._convertible_rsi_name.clicked.connect(self._open_pressed_convertible)
        self._convertible_rsi_value = QLabel(line)
        self._convertible_rsi_value.setStyleSheet("color: #5dcc8a; font-size: 11px;")
        for widget in (self._convertible_rsi_label, self._convertible_rsi_name, self._convertible_rsi_value):
            layout.addWidget(widget)
        layout.addStretch()
        return line

    def set_convertible_rsi(
        self,
        snapshot: ConvertibleRsiSnapshot | None,
        *,
        market_open: bool = True,
        error: str | Exception | None = None,
    ) -> None:
        entry = None
        tooltip = "沪深 T+0 场内基金（剔除债券类） · 1分钟 RSI(6)\n市值 > 20亿元 · 日内振幅 > 5%"
        if not market_open or (snapshot is not None and snapshot.status == "closed"):
            name = "休市"
        elif error is not None or (snapshot is not None and snapshot.status == "stale"):
            name = "延迟"
            if error is not None:
                tooltip += f"\n行情更新失败：{error}"
        elif snapshot is None or snapshot.status == "loading":
            name = "载入中"
        elif (
            snapshot.entry is not None
            and 0 <= snapshot.entry.rsi < 10
            and snapshot.entry.market_cap > MIN_T0_MARKET_CAP
            and snapshot.entry.amplitude > MIN_T0_AMPLITUDE
        ):
            entry = snapshot.entry
            name = entry.name
            tooltip += f"\n场内基金 · {name} {entry.symbol}\n行情时间：{entry.timestamp:%Y-%m-%d %H:%M:%S}"
            tooltip += f"\n当前市值：{entry.market_cap / 100_000_000:.2f}亿元 · 日内振幅：{entry.amplitude:.2f}%"
            tooltip += "\n点击名称打开分时图"
        else:
            name = "暂无"
        if snapshot is not None and snapshot.total_count:
            tooltip += f"\n已扫描 {snapshot.scanned_count}/{snapshot.total_count} 只"

        button = self._convertible_rsi_name
        button.setText(name)
        button.setProperty("convertibleSymbol", entry.symbol if entry is not None else None)
        button.setEnabled(entry is not None)
        button.setAccessibleName(f"查看{name}{entry.symbol}分时图" if entry is not None else name)
        # A qualifying value just below 10 should stay visibly below 10.
        self._convertible_rsi_value.setText(f"{min(entry.rsi, 9.99):.2f}" if entry is not None else "")
        for widget in (button, self._convertible_rsi_label, self._convertible_rsi_value):
            widget.setToolTip(tooltip)
        self._convertible_rsi_ready = True
        self._convertible_rsi_line.setVisible("tzero" not in self._hidden_fields)
        self._root_layout.activate()
        self.adjustSize()

    def _capture_convertible_symbol(self) -> None:
        self._pressed_convertible_symbol = self._convertible_rsi_name.property("convertibleSymbol")

    def _open_pressed_convertible(self) -> None:
        symbol, self._pressed_convertible_symbol = self._pressed_convertible_symbol, None
        if symbol:
            self.convertible_rsi_clicked.emit(symbol)

    def set_rows(
        self, rows: list[MiniOverlayRow], footer: MiniOverlayFooter | None = None
    ) -> None:
        self._rows, self._footer = rows, footer
        hidden = self._hidden_fields
        if hidden.issuperset(_QUOTE_FIELDS):
            rows = []
        if hidden.issuperset(_FOOTER_FIELDS):
            footer = None
        display_row_count = len(rows) + (1 if footer is not None else 0)
        footer_present = footer is not None
        if (
            display_row_count != len(self._row_labels)
            or footer_present != self._footer_present
        ):
            self._rebuild_rows(display_row_count, footer_present)

        for row, (name, rsi, price, change), sparkline in zip(
            rows, self._row_labels[: len(rows)], self._sparklines, strict=True
        ):
            name.setVisible("name" not in hidden or "code" not in hidden)
            rsi.setVisible("rsi" not in hidden)
            price.setVisible("price" not in hidden)
            change.setVisible("change" not in hidden)
            sparkline.setVisible("trend" not in hidden)
            rsi.setText("--" if row.rsi is None else f"{row.rsi:.2f}")
            price.setText("--" if row.price is None else f"{row.price:.3f}")
            change.setTextFormat(Qt.TextFormat.PlainText)
            change.setFixedWidth(92)
            change.setText(self._format_change(row.change_percent))
            color = self._color_for_change(row.change_percent)
            for label in (name, rsi, price, change):
                label.setStyleSheet(f"color: {color}; font-size: 12px;")
            self._set_row_identity(name, row)
            sparkline.set_series(row.intraday)
        if footer is not None:
            name, rsi, price, change = self._row_labels[-1]
            name.setVisible("market" not in hidden)
            rsi.setVisible("advancers" not in hidden)
            price.setVisible("decliners" not in hidden)
            change.setVisible(not hidden.issuperset(_FOOTER_DETAILS))
            name.setText(footer.name)
            rsi.setText(f"涨{self._format_count(footer.up_count)}")
            price.setText(f"跌{self._format_count(footer.down_count)}")
            name.setStyleSheet("color: #aeb8c5; font-size: 11px;")
            rsi.setStyleSheet("color: #ff6b70; font-size: 11px;")
            price.setStyleSheet("color: #5dcc8a; font-size: 11px;")
            for label in (name, rsi, price):
                label.setMinimumWidth(0)
                label.setMaximumWidth(16777215)
                label.setFixedWidth(label.sizeHint().width())
            self._set_footer_details(change, footer, hidden)
            for label in (name, rsi, price):
                label.setToolTip(change.toolTip())
        self._header_divider.setVisible(bool(display_row_count))
        self.adjustSize()

    def _set_row_identity(self, label: QLabel, row: MiniOverlayRow) -> None:
        show_name = "name" not in self._hidden_fields
        show_code = "code" not in self._hidden_fields
        label.setFixedWidth(64 if show_code and not show_name else 104)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if show_name:
            display_name = label.fontMetrics().elidedText(
                row.name, Qt.TextElideMode.ElideRight, label.width(),
            )
            if show_code and row.name != row.symbol:
                label.setTextFormat(Qt.TextFormat.RichText)
                label.setText(
                    f'{escape(display_name)}<br><span style="font-size:11px">{escape(row.symbol)}</span>'
                )
            else:
                label.setText(display_name)
            label.setToolTip(row.name if display_name != row.name else "")
        else:
            label.setText(row.symbol if show_code else "")
            label.setToolTip("")

    def set_sort_mode(self, mode: str, *, emit: bool = False) -> None:
        if mode not in SORT_MODES:
            mode = SORT_MODE_RSI
        self._sort_mode = mode
        label = "RSI(6)" if mode == SORT_MODE_RSI else "涨跌%"
        self._sort_button.setText(f"↕ {label}")
        for action_mode, action in self._sort_actions.items():
            action.setChecked(action_mode == mode)
        if emit:
            self.sort_mode_changed.emit(mode)

    @property
    def sort_mode(self) -> str:
        return self._sort_mode

    def _rebuild_rows(self, row_count: int, footer_present: bool) -> None:
        self._clear_layout(self._rows_layout)
        self._row_labels.clear()
        self._sparklines.clear()
        self._footer_present = footer_present
        for row_index in range(row_count):
            if footer_present and row_index == row_count - 1:
                separator = QFrame(self)
                separator.setObjectName("overlayDivider")
                separator.setFrameShape(QFrame.Shape.HLine)
                separator.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
                )
                separator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self._rows_layout.addWidget(separator)
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            is_footer = footer_present and row_index == row_count - 1
            layout.setSpacing(6 if is_footer else 8)
            name = QLabel()
            name.setFixedWidth(164 if is_footer else 104)
            name.setTextFormat(Qt.TextFormat.PlainText)
            rsi = QLabel()
            rsi.setFixedWidth(55)
            price = QLabel()
            price.setFixedWidth(72)
            change = QLabel()
            change.setFixedWidth(92)
            name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            for label in (rsi, price, change):
                label.setAlignment(
                    (Qt.AlignmentFlag.AlignLeft if is_footer else Qt.AlignmentFlag.AlignRight)
                    | Qt.AlignmentFlag.AlignVCenter
                )
            widgets = [name]
            if not is_footer:
                sparkline = _IntradaySparkline()
                widgets.append(sparkline)
                self._sparklines.append(sparkline)
            widgets.extend((rsi, price, change))
            for label in widgets:
                # 标签视觉上位于底层拖动区上方，但鼠标事件会穿透至拖动区。
                # 因此文字、空白和两行之间的缝隙都能拖动窗口。
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                layout.addWidget(label)
            layout.addStretch()
            self._rows_layout.addLayout(layout)
            self._row_labels.append((name, rsi, price, change))
        self._drag_surface.lower()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (watched is self._drag_surface and isinstance(event, QHelpEvent)
                and event.type() == QEvent.Type.ToolTip):
            if self._footer_present and self._row_labels:
                for label in self._row_labels[-1]:
                    if label.isHidden() or not label.geometry().contains(event.pos()):
                        continue
                    QToolTip.showText(
                        event.globalPos(), label.toolTip(), self._drag_surface, label.geometry(),
                    )
                    return True
            row_index = self._row_at(event.pos())
            if row_index is not None:
                name = self._row_labels[row_index][0]
                if name.toolTip():
                    QToolTip.showText(
                        event.globalPos(), name.toolTip(), self._drag_surface, name.geometry(),
                    )
                    return True
            QToolTip.hideText()
        if watched is self._drag_surface and isinstance(event, QMouseEvent):
            handlers = {
                QEvent.Type.MouseButtonPress: self.mousePressEvent,
                QEvent.Type.MouseMove: self.mouseMoveEvent,
                QEvent.Type.MouseButtonRelease: self.mouseReleaseEvent,
                QEvent.Type.MouseButtonDblClick: self.mouseDoubleClickEvent,
            }
            handler = handlers.get(event.type())
            if handler is not None:
                handler(event)
                return event.isAccepted()
        if watched is self._drag_surface and isinstance(event, QContextMenuEvent):
            self.contextMenuEvent(event)
            return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._drag_surface.setGeometry(self.rect())
        self._drag_surface.lower()
        self.geometry_changed.emit()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self.geometry_changed.emit()

    @classmethod
    def _clear_layout(cls, layout: QVBoxLayout | QHBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif child_layout := item.layout():
                cls._clear_layout(child_layout)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # 以系统光标坐标作为拖动起点，避免透明置顶窗口在 Windows
            # 缩放比例下出现事件坐标与真实光标坐标的细小偏移。
            global_position = QCursor.pos()
            self._drag_offset = global_position - self.frameGeometry().topLeft()
            self._press_global_position = global_position
            self._pressed_row = self._row_at(event.position().toPoint())
            self._drag_started = False
            self._drag_timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._continue_drag()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_timer.stop()
        clicked_row = self._pressed_row
        should_open_row = not self._drag_started and clicked_row is not None
        self._drag_offset = None
        self._pressed_row = None
        self._press_global_position = None
        self._drag_started = False
        if should_open_row and clicked_row < len(self._rows):
            self._row_clicked_callback(self._rows[clicked_row].symbol)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _continue_drag(self) -> None:
        if self._drag_offset is None:
            self._drag_timer.stop()
            return
        if not QGuiApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self._drag_timer.stop()
            self._drag_offset = None
            return
        cursor_position = QCursor.pos()
        if (
            self._press_global_position is not None
            and (cursor_position - self._press_global_position).manhattanLength() >= 6
        ):
            self._drag_started = True
        if self._drag_started:
            self.move(cursor_position - self._drag_offset)

    def _row_at(self, position: QPoint) -> int | None:
        for index, sparkline in enumerate(self._sparklines):
            name, rsi, price, change = self._row_labels[index]
            targets = [widget for widget in (name, sparkline) if not widget.isHidden()]
            if not targets:
                targets = [widget for widget in (rsi, price, change) if not widget.isHidden()]
            if any(widget.geometry().contains(position) for widget in targets):
                return index
        return None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._restore_callback()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self._show_context_menu(event.globalPos())

    def _show_context_menu(self, position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("恢复主窗口", self._restore_callback)
        menu.addAction("浮窗设置", self.show_display_settings)
        menu.addAction("隐藏到托盘", self._hide_callback)
        menu.addSeparator()
        menu.addAction("退出程序", self._quit_callback)
        menu.exec(position)

    @staticmethod
    def _format_change(change_percent: float | None) -> str:
        return "--" if change_percent is None else f"{change_percent:+.2f}%"

    @classmethod
    def _set_footer_details(
        cls, label: QLabel, footer: MiniOverlayFooter, hidden: frozenset[str] = frozenset(),
    ) -> None:
        average = footer.average_change_percent
        market_color = cls._color_for_change(average)
        if average is None:
            average_text = "均涨--"
        elif round(average, 2) == 0:
            average_text = "均平0.00%"
            market_color = cls._color_for_change(0)
        else:
            average_text = ("均涨" if average > 0 else "均跌") + cls._format_change(average)
        if footer.average_error:
            average_text += "*"
        difference = (
            None
            if footer.turnover_amount is None or footer.previous_same_time_amount is None
            else footer.turnover_amount - footer.previous_same_time_amount
        )
        difference_color = cls._color_for_change(difference)
        limit_status = "*" if footer.limit_error else ""
        quote_status = "*" if footer.quote_error else ""
        amount = "--" if footer.turnover_amount is None else cls._format_amount(footer.turnover_amount)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(False)
        limit_up_status = limit_status if "limit_down" in hidden else ""
        turnover_status = quote_status if "difference" in hidden else ""
        sections = (
            ("flat", "#b0b0b0", f"平{cls._format_count(footer.flat_count)}"),
            ("average", market_color, average_text),
            ("limit_up", "#ff6b70", f"涨停{cls._format_count(footer.limit_up_count)}{limit_up_status}"),
            ("limit_down", "#5dcc8a", f"跌停{cls._format_count(footer.limit_down_count)}{limit_status}"),
            ("turnover", "#b0b0b0", f"额{amount}{turnover_status}"),
            ("difference", difference_color, f"较上日{cls._format_amount_difference(difference)}{quote_status}"),
        )
        label.setText("&nbsp;&nbsp;".join(
            f'<span style="color:{color}">{value}</span>'
            for key, color, value in sections if key not in hidden
        ))
        tooltip = "沪深京全A · 当前封在涨跌停价的家数，打开涨跌停板即移出"
        if footer.timestamp is not None:
            tooltip += f"\n涨跌家数行情时间：{footer.timestamp:%Y-%m-%d %H:%M:%S}"
        if footer.turnover_timestamp is not None:
            tooltip += f"\n沪深成交额行情时间：{footer.turnover_timestamp:%Y-%m-%d %H:%M:%S}"
        if footer.timestamp is not None or footer.turnover_timestamp is not None:
            tooltip += f"\n行情来源：{footer.quote_source}"
        tooltip += "\n较上日：沪深成交额与上一交易日同分钟的累计成交额之差"
        if footer.quote_error:
            tooltip += f"\n* {footer.quote_error}，显示最近有效的涨跌家数及成交额"
        tooltip += "\n均涨/均跌：全A个股相对昨收涨跌幅的算术平均（每只等权），数据源：东方财富"
        if footer.average_stock_count is not None:
            tooltip += f"\n统计有效报价{footer.average_stock_count}只，无有效报价的股票不计入"
        if footer.average_timestamp is not None:
            tooltip += f"\n均涨行情时间：{footer.average_timestamp:%Y-%m-%d %H:%M:%S}"
        if footer.average_error:
            tooltip += f"\n* {footer.average_error}"
            if average is not None:
                tooltip += "\n均涨显示最近有效值"
        if average is None:
            tooltip += "\n平均涨跌幅暂未获取"
        if footer.limit_timestamp is not None:
            tooltip += f"\n行情分钟：{footer.limit_timestamp:%Y-%m-%d %H:%M}"
        if footer.limit_error:
            tooltip += f"\n* 更新异常：{footer.limit_error}"
            if footer.limit_up_count is not None or footer.limit_down_count is not None:
                tooltip += "\n显示最近有效值"
        elif footer.limit_up_count is None or footer.limit_down_count is None:
            tooltip += "\n涨跌停家数暂未获取"
        label.setToolTip(tooltip)
        label.setStyleSheet("font-size: 11px;")
        label.setMinimumWidth(0)
        label.setMaximumWidth(16777215)
        label.setFixedWidth(label.sizeHint().width())

    @staticmethod
    def _format_amount(amount: float) -> str:
        if amount >= 1_000_000_000_000:
            return f"{amount / 1_000_000_000_000:.2f}万亿"
        return f"{amount / 100_000_000:.0f}亿"

    @staticmethod
    def _format_amount_difference(difference: float | None) -> str:
        if difference is None:
            return "--"
        return f"{difference / 100_000_000:+.0f}亿"

    @staticmethod
    def _format_count(count: int | None) -> str:
        return "--" if count is None else str(count)

    @staticmethod
    def _color_for_change(change_percent: float | None) -> str:
        if change_percent is None or change_percent == 0:
            return "#b0b0b0"
        return "#e53935" if change_percent > 0 else "#31a24c"

from collections.abc import Sequence
from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QStyle,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from rsi_monitor.monitoring.rules import (
    CATALOG,
    OPERATORS,
    IndicatorSpec,
    RuleCondition,
    WatchRule,
    describe_rule,
    validate_rule,
)


_PERIODS = {
    "1m": "1 分钟",
    "5m": "5 分钟",
    "15m": "15 分钟",
    "30m": "30 分钟",
    "60m": "60 分钟",
    "day": "日 K",
    "week": "周 K",
    "month": "月 K",
    "quote": "实时行情",
}
def _select(combo: QComboBox, value: str) -> None:
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)


class _NumericCondition(QWidget):
    def __init__(self, spec: IndicatorSpec, condition: RuleCondition | None) -> None:
        super().__init__()
        self.setObjectName("monitorRulesNumericCondition")
        self._fields = {field.key: field for field in spec.fields}
        self.field = QComboBox()
        self.field.setObjectName("monitorRulesNumericField")
        self.field.setAccessibleName("指标数值")
        for key, field in self._fields.items():
            self.field.addItem(field.label, key)
        self.operator = QComboBox()
        self.operator.setObjectName("monitorRulesOperator")
        self.operator.setAccessibleName("比较方式")
        for key, label in OPERATORS.items():
            self.operator.addItem(label, key)
        self.first = QLineEdit()
        self.first.setObjectName("monitorRulesThreshold")
        self.second = QLineEdit()
        self.second.setObjectName("monitorRulesUpperThreshold")
        self.second.setPlaceholderText("上限")
        self.second.setAccessibleName("上限")
        self.unit = QLabel()
        self.remove = QToolButton()
        self.remove.setText("×")
        self.remove.setToolTip("移除条件")
        self.remove.setAccessibleName("移除条件")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.field, 2)
        layout.addWidget(self.operator, 2)
        layout.addWidget(self.first, 2)
        layout.addWidget(self.second, 2)
        layout.addWidget(self.unit)
        layout.addWidget(self.remove)
        if condition is not None:
            _select(self.field, condition.field)
            _select(self.operator, condition.operator)
            for editor, value in zip((self.first, self.second), condition.values):
                editor.setText(repr(value))
        self.field.currentIndexChanged.connect(self._refresh)
        self.operator.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        is_interval = self.operator.currentData() in {"enter", "leave"}
        title = "下限" if is_interval else "阈值"
        self.first.setPlaceholderText(title)
        self.first.setAccessibleName(title)
        self.second.setVisible(is_interval)
        field = self._fields[self.field.currentData()]
        self.unit.setText(field.unit or "")

    def condition(self) -> RuleCondition:
        inputs = (self.first, self.second) if self.operator.currentData() in {"enter", "leave"} else (self.first,)
        try:
            values = tuple(float(editor.text().strip()) for editor in inputs)
        except ValueError as error:
            raise ValueError("请填写有效的数值条件。") from error
        return RuleCondition(self.field.currentData(), self.operator.currentData(), values)


class MonitorRulesDialog(QDialog):
    def __init__(
        self,
        rules: Sequence[WatchRule],
        parent: QWidget | None = None,
        *,
        legacy_rsi_enabled: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("monitorRulesDialog")
        self.setWindowTitle("RSIWatch · 盯盘规则")
        self.resize(840, 515)
        self.rules = tuple(rules)
        self.legacy_rsi_enabled = legacy_rsi_enabled
        self._working = list(rules)
        self._indicator: str | None = None
        self._current_row = -1
        self._editing = False
        self._dirty = False
        self._presets: dict[str, QCheckBox] = {}
        self._numeric_rows: list[_NumericCondition] = []
        self._categories: dict[str, list[str]] = {}
        for key, spec in CATALOG.items():
            self._categories.setdefault(spec.category, []).append(key)

        self._count = QLabel()
        self._legacy_rsi = QCheckBox("沿用原 RSI(6) 提醒")
        self._legacy_rsi.setObjectName("monitorRulesLegacyRsi")
        self._legacy_rsi.setToolTip("继续使用各自选标的已有的 RSI 周期和上下限。")
        self._legacy_rsi.setChecked(legacy_rsi_enabled)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("监控范围 · 全部自选"))
        heading.addStretch()
        heading.addWidget(self._legacy_rsi)
        heading.addWidget(self._count)

        self._list = QListWidget()
        self._list.setObjectName("monitorRulesList")
        self._list.setAccessibleName("已选规则")
        self._list.setWordWrap(True)
        add = QPushButton("＋ 添加规则")
        add.setObjectName("monitorRulesAdd")
        add.clicked.connect(self._open_library)
        sidebar_heading = QHBoxLayout()
        sidebar_heading.addWidget(QLabel("已选规则"))
        sidebar_heading.addStretch()
        sidebar_heading.addWidget(add)
        sidebar = QWidget()
        sidebar.setMinimumWidth(210)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 5, 0)
        sidebar_layout.addLayout(sidebar_heading)
        sidebar_layout.addWidget(self._list)

        self._pages = QStackedWidget()
        self._library = self._make_library()
        self._editor = self._make_editor()
        self._pages.addWidget(self._library)
        self._pages.addWidget(self._editor)
        panes = QSplitter()
        panes.addWidget(sidebar)
        panes.addWidget(self._pages)
        panes.setCollapsible(0, False)
        panes.setCollapsible(1, False)
        panes.setSizes([240, 570])
        panes.setStretchFactor(1, 1)

        self._error = QLabel()
        self._error.setObjectName("monitorRulesError")
        self._error.setWordWrap(True)
        self._error.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText("保存规则")
        save.setObjectName("monitorRulesSave")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(heading)
        layout.addWidget(panes, 1)
        layout.addWidget(self._error)
        layout.addWidget(buttons)
        self._list.currentRowChanged.connect(self._select_saved)
        self._list.itemChanged.connect(self._toggle_enabled)
        self._refresh_library(0)
        if self._working:
            self._show_editor(self._working[0], 0)
        else:
            self._open_library()

    def _make_library(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("选择盯盘指标"))
        self._tabs = QTabBar()
        self._tabs.setObjectName("monitorRulesCategories")
        self._tabs.setExpanding(False)
        for category in self._categories:
            self._tabs.addTab(category)
        layout.addWidget(self._tabs)
        self._catalog = QWidget()
        self._catalog_layout = QGridLayout(self._catalog)
        self._catalog_layout.setContentsMargins(0, 0, 0, 0)
        self._catalog_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._catalog)
        layout.addWidget(scroll, 1)
        self._tabs.currentChanged.connect(self._refresh_library)
        return page

    def _make_editor(self) -> QWidget:
        contents = QWidget()
        layout = QVBoxLayout(contents)
        self._title = QLabel()
        title_font = self._title.font()
        title_font.setBold(True)
        self._title.setFont(title_font)
        self._delete = QToolButton()
        self._delete.setObjectName("monitorRulesDelete")
        self._delete.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TrashIcon))
        self._delete.setToolTip("删除规则")
        self._delete.setAccessibleName("删除规则")
        self._delete.clicked.connect(self._delete_rule)
        editor_heading = QHBoxLayout()
        editor_heading.addWidget(self._title, 1)
        editor_heading.addWidget(self._delete)
        layout.addLayout(editor_heading)

        self._period = QComboBox()
        self._period.setObjectName("monitorRulesPeriod")
        self._timing = QComboBox()
        self._timing.setObjectName("monitorRulesTiming")
        self._timing.addItem("盘中实时", "live")
        self._timing.addItem("K 线收盘", "close")
        self._period.currentIndexChanged.connect(self._refresh_timing)
        self._combination = QComboBox()
        self._combination.setObjectName("monitorRulesCombination")
        self._combination.addItem("满足任一", "any")
        self._combination.addItem("同时满足", "all")
        fields = QGridLayout()
        for column, (label, combo) in enumerate((
            ("数据周期", self._period),
            ("确认时机", self._timing),
            ("多条件组合", self._combination),
        )):
            field_label = QLabel(label)
            field_label.setBuddy(combo)
            combo.setAccessibleName(label)
            fields.addWidget(field_label, 0, column)
            fields.addWidget(combo, 1, column)
            fields.setColumnStretch(column, 1)
            combo.currentIndexChanged.connect(self._mark_dirty)
        layout.addLayout(fields)

        self._signals_box = QGroupBox("常用信号")
        self._signals_layout = QGridLayout(self._signals_box)
        layout.addWidget(self._signals_box)
        self._advanced = QToolButton()
        self._advanced.setObjectName("monitorRulesAdvanced")
        self._advanced.setText("自定义数值")
        self._advanced.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._advanced.setCheckable(True)
        self._advanced.toggled.connect(self._toggle_advanced)
        layout.addWidget(self._advanced, alignment=Qt.AlignmentFlag.AlignLeft)
        self._numeric = QWidget()
        numeric_layout = QVBoxLayout(self._numeric)
        numeric_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout = QVBoxLayout()
        numeric_layout.addLayout(self._rows_layout)
        self._add_condition = QPushButton("＋ 添加数值条件")
        self._add_condition.setObjectName("monitorRulesAddCondition")
        self._add_condition.clicked.connect(lambda: self._add_threshold())
        numeric_layout.addWidget(self._add_condition, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._numeric)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(contents)
        return scroll

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._error.hide()

    def _refresh_timing(self) -> None:
        is_quote = self._period.currentData() == "quote"
        if is_quote:
            _select(self._timing, "live")
        self._timing.setEnabled(not is_quote)

    def _toggle_advanced(self, expanded: bool) -> None:
        self._advanced.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self._numeric.setVisible(expanded)

    def _open_library(self) -> None:
        if not self._keep_current():
            return
        self._editing = False
        self._current_row = -1
        self._pages.setCurrentWidget(self._library)
        self._refresh_list()

    def _refresh_library(self, tab: int) -> None:
        for button in self._catalog.findChildren(QPushButton, options=Qt.FindChildOption.FindDirectChildrenOnly):
            self._catalog_layout.removeWidget(button)
            button.setParent(None)
            button.deleteLater()
        keys = self._categories.get(self._tabs.tabText(tab), ())
        for index, key in enumerate(keys):
            button = QPushButton(CATALOG[key].label, self._catalog)
            button.setObjectName(f"monitorRulesIndicator_{key}")
            button.clicked.connect(lambda checked=False, key=key: self._new_rule(key))
            self._catalog_layout.addWidget(button, index // 2, index % 2)

    def _new_rule(self, indicator: str) -> None:
        spec = CATALOG[indicator]
        period = "day" if "day" in spec.periods else spec.periods[0]
        presets = (RuleCondition("event", spec.events[0].key),) if spec.events else ()
        rule = WatchRule(uuid4().hex, indicator, period, "live" if period == "quote" else "close", presets)
        self._show_editor(rule, -1)

    def _refresh_list(self) -> None:
        with QSignalBlocker(self._list):
            self._list.clear()
            for rule in self._working:
                label = CATALOG[rule.indicator].label
                text = f"{label} · {_PERIODS.get(rule.period, rule.period)}\n{describe_rule(rule)}"
                item = QListWidgetItem(text)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked)
                item.setToolTip(text)
                self._list.addItem(item)
            self._list.setCurrentRow(self._current_row)
        self._show_enabled_count()

    def _show_enabled_count(self) -> None:
        self._count.setText(f"已启用 {sum(rule.enabled for rule in self._working)} 条")

    def _toggle_enabled(self, item: QListWidgetItem) -> None:
        index = self._list.row(item)
        rule = self._working[index]
        self._working[index] = replace(rule, enabled=item.checkState() == Qt.CheckState.Checked)
        self._show_enabled_count()

    def _select_saved(self, row: int) -> None:
        if row < 0:
            return
        if not self._keep_current():
            with QSignalBlocker(self._list):
                self._list.setCurrentRow(self._current_row)
            return
        self._show_editor(self._working[row], row)

    def _show_editor(self, rule: WatchRule, row: int) -> None:
        self._current_row = row
        self._indicator = rule.indicator
        self._rule_id = rule.id
        self._editing = True
        spec = CATALOG[rule.indicator]
        action = "添加规则" if row < 0 else "编辑规则"
        self._title.setText(f"{action} · {spec.label}")
        self._delete.setVisible(row >= 0)
        self._period.clear()
        for key in spec.periods:
            self._period.addItem(_PERIODS.get(key, key), key)
        _select(self._period, rule.period)
        _select(self._timing, rule.timing)
        _select(self._combination, rule.combination)
        self._period.setEnabled(len(spec.periods) > 1)
        self._refresh_timing()
        for check in self._presets.values():
            self._signals_layout.removeWidget(check)
            check.setParent(None)
            check.deleteLater()
        self._presets.clear()
        selected = {condition.operator for condition in rule.conditions if condition.field == "event"}
        for index, event in enumerate(spec.events):
            title = f"{event.label}\n{event.description}" if event.description else event.label
            check = QCheckBox(title)
            check.setObjectName(f"monitorRulesSignal_{event.key}")
            if event.description:
                check.setToolTip(event.description)
                check.setAccessibleDescription(event.description)
            check.setChecked(event.key in selected)
            check.toggled.connect(self._mark_dirty)
            self._signals_layout.addWidget(check, index // 2, index % 2)
            self._presets[event.key] = check
        self._signals_box.setVisible(bool(spec.events))
        for previous in tuple(self._numeric_rows):
            self._remove_threshold(previous)
        numeric = [condition for condition in rule.conditions if condition.field != "event"]
        for condition in numeric:
            self._add_threshold(condition)
        if not spec.events and not numeric and spec.fields:
            self._add_threshold()
        self._advanced.setVisible(bool(spec.events and spec.fields))
        self._advanced.setChecked(bool(numeric))
        self._toggle_advanced(bool(numeric))
        self._numeric.setVisible(bool(spec.fields and (numeric or not spec.events)))
        self._pages.setCurrentWidget(self._editor)
        self._dirty = False
        self._error.hide()
        self._refresh_list()

    def _add_threshold(self, condition: RuleCondition | None = None) -> None:
        if not self._indicator:
            return
        row = _NumericCondition(CATALOG[self._indicator], condition)
        row.field.currentIndexChanged.connect(self._mark_dirty)
        row.operator.currentIndexChanged.connect(self._mark_dirty)
        row.first.textChanged.connect(self._mark_dirty)
        row.second.textChanged.connect(self._mark_dirty)
        row.remove.clicked.connect(lambda: self._remove_threshold(row))
        self._rows_layout.addWidget(row)
        self._numeric_rows.append(row)
        self._mark_dirty()

    def _remove_threshold(self, row: _NumericCondition) -> None:
        self._numeric_rows.remove(row)
        self._rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._mark_dirty()

    def _delete_rule(self) -> None:
        row = self._current_row
        del self._working[row]
        self._editing = False
        if self._working:
            remaining = min(row, len(self._working) - 1)
            self._show_editor(self._working[remaining], remaining)
        else:
            self._open_library()

    def _keep_current(self, *, force: bool = False) -> bool:
        if not self._editing or (not self._dirty and not (force and self._current_row < 0)):
            return True
        conditions = tuple(RuleCondition("event", event) for event, check in self._presets.items() if check.isChecked())
        try:
            conditions += tuple(row.condition() for row in self._numeric_rows)
            if not conditions:
                raise ValueError("请选择常用信号或添加数值条件。")
            existing = self._working[self._current_row] if self._current_row >= 0 else None
            rule = WatchRule(
                self._rule_id,
                self._indicator,
                self._period.currentData(),
                self._timing.currentData(),
                conditions,
                enabled=existing.enabled if existing else True,
                combination=self._combination.currentData(),
            )
            validate_rule(rule)
        except ValueError as error:
            self._error.setText(str(error))
            self._error.show()
            if self._numeric_rows and self._advanced.isVisible():
                self._advanced.setChecked(True)
            return False
        if self._current_row < 0:
            self._current_row = len(self._working)
            self._working.append(rule)
        else:
            self._working[self._current_row] = rule
        self._dirty = False
        return True

    def accept(self) -> None:
        if self._keep_current(force=True):
            self.rules = tuple(self._working)
            self.legacy_rsi_enabled = self._legacy_rsi.isChecked()
            super().accept()

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QLabel, QLineEdit, QListWidget, QPushButton, QTabBar, QToolButton

from rsi_monitor.monitoring.rules import CATALOG, RuleCondition, WatchRule
from rsi_monitor.ui.monitor_rules import MonitorRulesDialog


def _choose_indicator(dialog: MonitorRulesDialog, key: str) -> None:
    dialog.findChild(QPushButton, "monitorRulesAdd").click()
    tabs = dialog.findChild(QTabBar, "monitorRulesCategories")
    category = CATALOG[key].category
    tabs.setCurrentIndex(next(index for index in range(tabs.count()) if tabs.tabText(index) == category))
    dialog.findChild(QPushButton, f"monitorRulesIndicator_{key}").click()


def test_macd_preset_saves_a_crossing_without_threshold(qtbot) -> None:
    dialog = MonitorRulesDialog(())
    qtbot.addWidget(dialog)
    dialog.show()
    _choose_indicator(dialog, "macd")
    signals = dialog.findChildren(QCheckBox, "monitorRulesSignal_hist_up")
    assert len(signals) == 1 and signals[0].isChecked()
    assert not dialog.findChild(QToolButton, "monitorRulesAdvanced").isChecked()
    assert dialog.findChild(QLineEdit, "monitorRulesThreshold") is None

    period = dialog.findChild(QComboBox, "monitorRulesPeriod")
    period.setCurrentIndex(period.findData("15m"))
    dialog.findChild(QPushButton, "monitorRulesSave").click()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.rules[0].period == "15m"
    assert dialog.rules[0].conditions == (RuleCondition("event", "hist_up"),)


def test_rsi_threshold_validation_and_cancel_preserve_original(qtbot) -> None:
    original = WatchRule("rsi-test", "rsi", "5m", "live", (RuleCondition("rsi", "lt", (20,)),))
    dialog = MonitorRulesDialog((original,), legacy_rsi_enabled=True)
    qtbot.addWidget(dialog)
    dialog.show()
    threshold = dialog.findChild(QLineEdit, "monitorRulesThreshold")
    threshold.setText("-1")
    dialog.findChild(QPushButton, "monitorRulesSave").click()
    assert dialog.isVisible()
    assert dialog.findChild(QLabel, "monitorRulesError").isVisible()

    threshold.setText("18.5")
    dialog.findChild(QListWidget, "monitorRulesList").item(0).setCheckState(Qt.CheckState.Unchecked)
    dialog.findChild(QCheckBox, "monitorRulesLegacyRsi").setChecked(False)
    dialog.reject()
    assert dialog.rules == (original,)
    assert dialog.legacy_rsi_enabled


def test_realtime_quote_change_switches_confirmation_and_saves(qtbot) -> None:
    dialog = MonitorRulesDialog(())
    qtbot.addWidget(dialog)
    _choose_indicator(dialog, "volume")
    period = dialog.findChild(QComboBox, "monitorRulesPeriod")
    timing = dialog.findChild(QComboBox, "monitorRulesTiming")
    assert timing.currentData() == "close"
    period.setCurrentIndex(period.findData("quote"))
    assert timing.currentData() == "live"
    assert not timing.isEnabled()
    dialog.findChild(QLineEdit, "monitorRulesThreshold").setText("300")
    dialog.findChild(QPushButton, "monitorRulesSave").click()
    assert dialog.rules[0].timing == "live"

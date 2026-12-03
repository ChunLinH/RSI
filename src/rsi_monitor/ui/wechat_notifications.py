from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout,
)

from rsi_monitor.monitoring.watch_settings import WeChatSettings, valid_spt
from rsi_monitor.notifications.base import NotificationResult


def show_wechat_binding_help(parent) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("微信 ClawBot 绑定帮助")
    dialog.setObjectName("wechatBindingHelp")
    dialog.resize(465, 260)
    layout = QVBoxLayout(dialog)
    guidance = QLabel(
        "<ol>"
        "<li>打开 <a href='https://wxpusher.zjiecode.com/download/'>WxPusher App</a>，"
        "进入「我的 → 推送渠道 → 绑定微信 ClawBot」，按引导在微信里完成绑定。"
        " <a href='https://mp.weixin.qq.com/s/lYVNMLRtTNNjKKD7NLZxiA'>微信绑定教程</a></li>"
        "<li>在 WxPusher「我的」复制 SPT，填入 RSIWatch「设置 → 微信通知」的通知 ID。</li>"
        "<li>点「发送测试」，在微信 ClawBot 会话确认收到，再勾选「启用微信推送」并保存。</li>"
        "</ol><p>微信渠道每次激活后，24 小时内最多接收 10 条。"
        "用完后在微信 ClawBot 会话回复任意内容即可重新激活。</p>"
    )
    guidance.setWordWrap(True)
    guidance.setOpenExternalLinks(True)
    layout.addWidget(guidance)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()


class _TestSignals(QObject):
    finished = Signal(object)


class _TestPush(QRunnable):
    def __init__(self, sender: Callable[[str], NotificationResult], spt: str) -> None:
        super().__init__()
        self.signals = _TestSignals()
        self._sender = sender
        self._spt = spt

    @Slot()
    def run(self) -> None:
        try:
            result = self._sender(self._spt)
            result = NotificationResult(result.sent, result.status.replace(self._spt, "已隐藏的通知 ID"))
        except Exception:
            result = NotificationResult(False, "测试发送失败，请检查网络和通知 ID")
        self.signals.finished.emit(result)


class WeChatNotificationDialog(QDialog):
    def __init__(
        self, settings: WeChatSettings,
        test_sender: Callable[[str], NotificationResult],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._test_sender = test_sender
        self.setObjectName("wechatNotificationDialog")
        self.setWindowTitle("RSIWatch · 微信通知")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.resize(450, 190)
        layout = QVBoxLayout(self)
        first_row = QHBoxLayout()
        self._enabled = QCheckBox("启用微信推送")
        self._enabled.setObjectName("wechatPushEnabled")
        self._enabled.setChecked(settings.enabled)
        help_button = QPushButton("绑定帮助")
        help_button.clicked.connect(lambda: show_wechat_binding_help(self))
        first_row.addWidget(self._enabled)
        first_row.addStretch()
        first_row.addWidget(help_button)
        layout.addLayout(first_row)
        label = QLabel("通知 ID（WxPusher SPT）")
        self._spt = QLineEdit(settings.spt)
        self._spt.setObjectName("wechatNotificationId")
        self._spt.setAccessibleName(label.text())
        self._spt.setEchoMode(QLineEdit.EchoMode.Password)
        self._spt.setPlaceholderText("SPT_…")
        label.setBuddy(self._spt)
        layout.addWidget(label)
        input_row = QHBoxLayout()
        input_row.addWidget(self._spt, 1)
        show = QPushButton("显示")
        show.setCheckable(True)
        show.toggled.connect(lambda visible: self._toggle_id(show, visible))
        input_row.addWidget(show)
        layout.addLayout(input_row)
        self._status = QLabel()
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._status)
        self._spt.textEdited.connect(self._status.clear)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self._save = buttons.button(QDialogButtonBox.StandardButton.Save)
        self._save.setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self._test = buttons.addButton("发送测试", QDialogButtonBox.ButtonRole.ActionRole)
        self._test.setObjectName("wechatPushTest")
        self._test.clicked.connect(self._send_test)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _toggle_id(self, button: QPushButton, visible: bool) -> None:
        self._spt.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        button.setText("隐藏" if visible else "显示")

    def _validate(self, *, required: bool) -> str | None:
        spt = self._spt.text().strip()
        if (required or spt) and not valid_spt(spt):
            self._status.setText("请填写 WxPusher「我的」里以 SPT_ 开头的通知 ID。")
            self._spt.setFocus()
            return None
        return spt

    def accept(self) -> None:
        spt = self._validate(required=self._enabled.isChecked())
        if spt is not None:
            self.settings = WeChatSettings(self._enabled.isChecked(), spt)
            super().accept()

    def _send_test(self) -> None:
        spt = self._validate(required=True)
        if not spt:
            return
        self._test.setEnabled(False)
        self._save.setEnabled(False)
        self._spt.setReadOnly(True)
        self._status.setText("正在发送测试…")
        test = _TestPush(self._test_sender, spt)
        test.signals.finished.connect(self._finish_test)
        QThreadPool.globalInstance().start(test)

    @Slot(object)
    def _finish_test(self, result: NotificationResult) -> None:
        self._status.setText(
            "WxPusher 已受理，请在微信 ClawBot 会话确认收到了测试消息。"
            if result.sent else result.status
        )
        self._test.setEnabled(True)
        self._save.setEnabled(True)
        self._spt.setReadOnly(False)

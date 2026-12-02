import hashlib
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def create_single_instance_server(parent: QObject, data_path: Path) -> QLocalServer | None:
    """同一份自选只运行一个窗口；再次启动时唤醒现有窗口。"""
    identity = str(data_path.resolve()).casefold().encode("utf-8")
    name = "RSIWatch-" + hashlib.sha256(identity).hexdigest()[:24]
    probe = QLocalSocket()
    probe.connectToServer(name)
    if probe.waitForConnected(300):
        probe.disconnectFromServer()
        return None

    server = QLocalServer(parent)
    if not server.listen(name):
        probe.connectToServer(name)
        if probe.waitForConnected(300):
            probe.disconnectFromServer()
            return None
        raise OSError(f"无法建立程序实例保护：{server.errorString()}")
    return server


def activate_existing_window(server: QLocalServer, restore_window: Callable[[], None]) -> None:
    while server.hasPendingConnections():
        connection = server.nextPendingConnection()
        connection.close()
        connection.deleteLater()
        restore_window()

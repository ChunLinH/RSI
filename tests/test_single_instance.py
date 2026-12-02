from rsi_monitor.ui.single_instance import (
    activate_existing_window,
    create_single_instance_server,
)


def test_second_start_activates_existing_window_and_does_not_open_another(qtbot, qapp, tmp_path):
    first = create_single_instance_server(qapp, tmp_path / "watchlist.sqlite3")
    activations = []
    first.newConnection.connect(
        lambda: activate_existing_window(first, lambda: activations.append(True))
    )
    try:
        assert create_single_instance_server(qapp, tmp_path / "watchlist.sqlite3") is None
        qtbot.waitUntil(lambda: bool(activations))
    finally:
        first.close()


def test_clean_restart_can_acquire_instance_protection(qapp, tmp_path):
    first = create_single_instance_server(qapp, tmp_path / "watchlist.sqlite3")
    first.close()
    restarted = create_single_instance_server(qapp, tmp_path / "watchlist.sqlite3")
    assert restarted is not None
    restarted.close()

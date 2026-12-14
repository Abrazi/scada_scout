"""UI regression checks for the main window layout and status display.

Run headless: QT_QPA_PLATFORM=offscreen pytest tests/test_ui_layout.py
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QSettings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    # Fresh install: no saved dock layout
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path))
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings("ScadaScout", "Layout").clear()
    monkeypatch.chdir(tmp_path)
    from src.core.device_manager import DeviceManager
    from src.ui.main_window import MainWindow
    dm = DeviceManager(config_path=str(tmp_path / "devices.json"))
    w = MainWindow(dm)
    w.show()
    app.processEvents()
    yield w
    w.close()


def test_core_panels_visible_without_saved_layout(window):
    assert window.dock_left.isVisible()
    assert window.dock_right.isVisible() or window.dock_bottom.isVisible()
    assert window.dock_events.isVisible(), "Event Log hidden on a fresh start"
    assert not window.dock_bottom.isHidden(), "Watch List hidden on a fresh start"


def test_toolbar_actions_are_all_wired(window):
    texts = [a.text() for a in window.toolbar.actions() if not a.isSeparator()]
    # Run/Stop pointed at methods that never existed
    assert "Run" not in texts and "Stop" not in texts
    for act in window.toolbar.actions():
        if not act.isSeparator():
            assert not act.icon().isNull(), f"toolbar action '{act.text()}' has no icon"


def test_device_status_is_text_not_colour_only(app):
    from PySide6.QtGui import QStandardItem
    from src.ui.widgets.device_tree import _apply_status
    item = QStandardItem()
    _apply_status(item, False)
    assert "Offline" in item.text()
    _apply_status(item, True)
    assert "Online" in item.text()


def test_theme_toggle_keeps_settings_overrides(app):
    from src.ui.theme_manager import get_theme_manager
    tm = get_theme_manager()
    tm.apply_to_application(app)
    tm.set_overrides("QPushButton { min-height: 99px; }")
    try:
        tm.toggle_theme()
        assert "min-height: 99px" in app.styleSheet()
        tm.toggle_theme()
    finally:
        tm.set_overrides("")

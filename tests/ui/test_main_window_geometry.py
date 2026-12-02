"""Main-window geometry survives a new config store and a new window."""

import sys
from contextlib import contextmanager

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QGuiApplication

from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.core.events import EventBus
from nightreign_overlay.core.game_window import GameWindowMonitor
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.plugin import PluginManager
from nightreign_overlay.ui.main_window import DEFAULT_SIZE, MINIMUM_WIDTH, MainWindow
from nightreign_overlay.ui.overlay import OverlayManager
from tests.support.platform import FakeBackend
from tests.support.qt import delete_qobjects, process_events


@pytest.fixture(autouse=True)
def _without_native_window_placement(qapp, monkeypatch):
    if sys.platform == "win32" and qapp.platformName() == "offscreen":
        # FluentWindow's state handler queries Win32 with a fake HWND on Qt's offscreen backend.
        from qframelesswindow.utils import win32_utils

        monkeypatch.setattr(win32_utils, "isMaximized", lambda _hwnd: False)


@contextmanager
def _window(config_store):
    config = config_store.bind(AppConfig, "app")
    events, services = EventBus(), ServiceRegistry()
    plugins = PluginManager(config_store, Translator("zh_CN"), services, events)
    backend = FakeBackend()
    monitor = GameWindowMonitor(backend, events)
    overlays = OverlayManager(backend, config, monitor)
    window = MainWindow(config, plugins, overlays, monitor, services)
    try:
        yield window, config
    finally:
        delete_qobjects(window, overlays, monitor, plugins, events, services)


@pytest.mark.parametrize("maximized", [False, True])
def test_window_restores_bounds_and_state_after_exit(store, maximized):
    area = QGuiApplication.primaryScreen().availableGeometry()
    width = max(MINIMUM_WIDTH, min(960, area.width() - 28))
    bounds = QRect(area.x() + 11, area.y() + 57, width, 465)
    with _window(store) as (window, config):
        window.show()
        window.setGeometry(bounds)
        process_events(10)
        assert window.geometry() == bounds
        if maximized:
            window.showMaximized()
            process_events(10)
        saved = config.main_window_geometry.value
        assert saved
        window.showMinimized()
        process_events(10)
        assert config.main_window_geometry.value == saved
        window.hide()  # Same stored state when quitting from the tray.
    store.flush()

    restored_store = ConfigStore(store.path)
    try:
        with _window(restored_store) as (restored, config):
            assert not restored.isVisible()  # It can start hidden in the tray.
            process_events(10)
            assert config.main_window_geometry.value == saved
            restored.bring_to_front()
            process_events(10)
            assert restored.isMaximized() == maximized
            assert not restored.isMinimized()
            if maximized:
                restored.showNormal()
                process_events(10)
            assert restored.geometry() == bounds
    finally:
        delete_qobjects(restored_store)


@pytest.mark.parametrize("stored", ["", "deadbeef"])
def test_missing_or_unrecognized_geometry_falls_back_to_centered_default(store, stored):
    store.bind(AppConfig, "app").main_window_geometry.set(stored)
    with _window(store) as (window, _):
        window.show()
        process_events(10)
        area = QGuiApplication.primaryScreen().availableGeometry()
        assert window.width() == min(DEFAULT_SIZE[0], area.width())
        assert window.height() == min(DEFAULT_SIZE[1], area.height())
        assert (window.geometry().center() - area.center()).manhattanLength() <= 3

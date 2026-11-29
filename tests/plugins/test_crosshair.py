"""Crosshair geometry, general settings, and overlay lifecycle without a running game."""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget

from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.core.events import EventBus
from nightreign_overlay.core.game_window import GameWindowMonitor
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.screens import ScreenMapping
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.plugin import PluginManager
from nightreign_overlay.plugins.capture.api import CaptureApi
from nightreign_overlay.plugins.crosshair import overlay as crosshair_overlay
from nightreign_overlay.plugins.crosshair.config import CrosshairConfig
from nightreign_overlay.plugins.crosshair.overlay import CrosshairOverlay, _logical_center
from nightreign_overlay.plugins.crosshair.plugin import CrosshairPlugin
from nightreign_overlay.ui.components import ConfigRangeCard, ConfigSwitchCard, SettingSection
from nightreign_overlay.ui.overlay import OverlayManager
from nightreign_overlay.ui.pages.settings import SettingsPage
from tests.support.platform import FakeBackend
from tests.support.qt import delete_qobjects


def test_game_area_center_uses_the_screen_it_lands_on() -> None:
    # On Windows, screen origins stay in physical pixels even though their sizes are logical.
    left = ScreenMapping(QRect(-1600, 0, 1280, 800), 1.25, QPoint(-1600, 0))
    right = ScreenMapping(QRect(0, 0, 1600, 900), 1.5, QPoint(0, 0))
    mappings = [left, right]
    assert _logical_center(QRect(-1200, 100, 800, 500), mappings) == QPointF(-960, 280)
    # Top-left is on the left screen, but the crosshair is positioned using the right screen's DPR.
    assert _logical_center(QRect(-120, 30, 720, 360), mappings) == QPointF(160, 140)
    assert _logical_center(QRect(0, 0, 801, 601), mappings) == QPointF(400.5 / 1.5, 300.5 / 1.5)
    assert _logical_center(QRect(3000, 200, 800, 600), mappings) is None
    assert _logical_center(QRect(), mappings) is None
    assert _logical_center(None, mappings) is None


class _GameArea(CaptureApi):
    rect: QRect | None = QRect(40, 60, 640, 360)
    queries = 0

    def game_client_rect(self) -> QRect | None:
        self.queries += 1
        return self.rect


def test_crosshair_settings_and_game_area_tracking(
    store: ConfigStore, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = ScreenMapping(QRect(0, 0, 1920, 1080), 1.0, QPoint())
    monkeypatch.setattr(crosshair_overlay, "screen_mappings", lambda _: [screen])
    cfg = store.bind(AppConfig, "app")
    cfg.overlay_mode.set("window")
    events = EventBus()
    services = ServiceRegistry()
    backend = FakeBackend()
    monitor = GameWindowMonitor(backend, events, window_title="NIGHTREIGN")
    overlays = OverlayManager(backend, cfg, monitor)
    game_area = _GameArea()
    services.register(CaptureApi, game_area)
    services.register(OverlayManager, overlays)
    services.register(AppConfig, cfg)
    plugins = PluginManager(store, Translator("zh_CN"), services, events)
    plugins.discover()
    plugins.load_all()
    record = plugins.get("crosshair")
    assert record is not None and isinstance(record.plugin, CrosshairPlugin)
    plugin = record.plugin
    assert plugin.config.opacity.value == 100
    plugin.config.opacity.set(75)
    page = SettingsPage(cfg, plugins)
    plugin.on_activate()
    (overlay,) = overlays.windows()
    assert isinstance(overlay, CrosshairOverlay)
    try:
        section = next(
            group for group in page.findChildren(SettingSection) if group.titleLabel.text() == "十字准星"
        )
        index = page.contentLayout.indexOf(section)
        assert index > 0
        capture_panel = page.contentLayout.itemAt(index - 1).widget()
        assert capture_panel.findChild(QWidget, "captureModeCard") is not None
        enabled = section.findChild(ConfigSwitchCard)
        sliders = {card.item.key: card for card in section.findChildren(ConfigRangeCard)}
        size = sliders["size"]
        opacity = sliders["opacity"]
        assert enabled.titleLabel.text() == "开启十字准星"
        assert size.titleLabel.text() == "调整大小"
        assert not any(card.contentLabel.text() for card in (enabled, size, opacity))
        assert opacity.slider.value() == 75
        assert not enabled.switchButton.isChecked()
        assert not overlay.isVisible() and not overlay._timer.isActive()
        assert game_area.queries == 0

        enabled.switchButton.setChecked(True)
        assert overlay.isVisible() and overlay._timer.isActive()
        assert overlay.pos() == QPoint(348, 228)
        assert overlay.size() == QSize(24, 24)
        flags = overlay.windowFlags()
        assert flags & Qt.WindowType.WindowTransparentForInput
        assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
        assert flags & Qt.WindowType.FramelessWindowHint
        assert flags & Qt.WindowType.WindowStaysOnTopHint
        assert overlay.windowOpacity() == pytest.approx(0.75, abs=0.01)

        opacity.slider.setValue(40)
        assert opacity.valueLabel.text() == "40%"
        assert overlay.windowOpacity() == pytest.approx(0.4, abs=0.01)
        assert overlay.isVisible() and overlay.windowFlags() == flags
        store.flush()
        saved = ConfigStore(store.path, plugins).bind(CrosshairConfig, "plugins.crosshair")
        assert saved.opacity.value == 40

        size.slider.setValue(40)
        assert overlay.size() == QSize(40, 40)
        assert overlay.pos() == QPoint(340, 220)
        assert overlay.config.position.value is None
        assert overlay.config.position_width.value is None

        image = QImage(overlay.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        overlay.render(painter)
        painter.end()
        assert image.pixelColor(0, 0).alpha() == 0
        assert image.pixelColor(0, 20) == QColor(Qt.GlobalColor.white)
        assert image.pixelColor(20, 0) == QColor(Qt.GlobalColor.white)

        game_area.rect = QRect(200, 180, 800, 600)
        overlay._timer.timeout.emit()
        assert overlay.pos() == QPoint(580, 460)
        cfg.overlay_mode.set("overlay")
        cfg.overlay_mode.set("window")
        assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
        assert overlay.pos() == QPoint(580, 460)
        assert overlay.windowOpacity() == pytest.approx(0.4, abs=0.01)

        cfg.only_when_game_foreground.set(True)
        assert not overlay.isVisible()
        backend.title = "NIGHTREIGN"
        monitor._poll()
        assert overlay.isVisible()

        game_area.rect = None
        overlay._timer.timeout.emit()
        assert not overlay.isVisible()
        game_area.rect = QRect(40, 60, 640, 360)
        overlay._timer.timeout.emit()
        assert overlay.isVisible()
        enabled.switchButton.setChecked(False)
        assert not overlay.isVisible() and not overlay._timer.isActive()
        enabled.switchButton.setChecked(True)
    finally:
        plugin.ctx.release()
        assert not overlay._timer.isActive()
        assert not overlays.windows()
        delete_qobjects(overlay, page, overlays, monitor, plugins)

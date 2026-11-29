"""A click-through crosshair that follows the centre of the configured game area."""

from __future__ import annotations

from collections.abc import Sequence
from math import floor

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QGuiApplication, QPainter

from nightreign_overlay.core.screens import ScreenMapping, screen_mappings
from nightreign_overlay.plugins.capture.api import CaptureApi
from nightreign_overlay.plugins.crosshair.config import CrosshairConfig
from nightreign_overlay.ui.overlay import OverlayConfig, OverlayManager, OverlayWindow


def _logical_center(rect: QRect | None, mappings: Sequence[ScreenMapping]) -> QPointF | None:
    if rect is None or rect.isEmpty():
        return None
    center = QRectF(rect).center()
    # A game area may span screens. Use the DPI of the screen that contains its centre.
    pixel = QPoint(floor(center.x()), floor(center.y()))
    for mapping in mappings:
        if mapping.pixels.contains(pixel):
            return QPointF(mapping.logical.topLeft()) + (center - QPointF(mapping.origin)) / mapping.ratio
    return None


class CrosshairOverlay(OverlayWindow):
    always_transparent = True

    def __init__(
        self, manager: OverlayManager, capture: CaptureApi, config: CrosshairConfig, title: str
    ) -> None:
        self._capture = capture
        self._center: QPointF | None = None
        # Position is always derived from the game area, never saved with the appearance settings.
        window = OverlayConfig(
            "", {"input_mode": "passthrough", "opacity": config.opacity.value}, lambda *_: None
        )
        super().__init__(manager, window, title, QSize(config.size.value, config.size.value))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._follow_game)
        config.enabled.valueChanged.connect(self._apply_enabled)
        config.size.valueChanged.connect(self._apply_size_option)
        config.opacity.valueChanged.connect(window.opacity.set)
        self._apply_enabled(config.enabled.value)

    def paint_overlay(self, painter: QPainter) -> None:
        size = self.base_size.width()
        offset = size / 2 - 1
        painter.fillRect(QRectF(0, offset, size, 2), Qt.GlobalColor.white)
        painter.fillRect(QRectF(offset, 0, 2, size), Qt.GlobalColor.white)

    def dispose(self) -> None:
        self._timer.stop()
        super().dispose()

    def _apply_enabled(self, enabled: bool) -> None:
        if enabled:
            self._follow_game()
            self._timer.start()
        else:
            self._timer.stop()
            self._center = None
            self.hide_overlay()

    def _apply_size_option(self, size: int) -> None:
        self.set_base_size(QSize(size, size))

    def _follow_game(self) -> None:
        rect = self._capture.game_client_rect()
        self._center = _logical_center(rect, screen_mappings(QGuiApplication.screens()))
        if self._center is None:
            self.hide_overlay()
            return
        pos = self._default_position()
        if pos != self.pos():
            self._move_to(pos)
        self.show_overlay()

    def _default_position(self) -> QPoint:
        if self._center is None:
            return super()._default_position()
        return QPoint(
            round(self._center.x() - self.width() / 2),
            round(self._center.y() - self.height() / 2),
        )

    def _save_position(self) -> None:
        pass  # Window manager moves must not replace the game-area anchor.

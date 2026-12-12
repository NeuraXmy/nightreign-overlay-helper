"""Independent map overlay with the legacy image layers, crystal layouts and 50 ms opacity easing."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from PIL import Image
from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QGuiApplication, QImage, QPixmap
from PyQt6.QtWidgets import QGraphicsDropShadowEffect, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from nightreign_overlay.core.screens import mapping_for_rect
from nightreign_overlay.plugins.map_detect.crystal_layout import CrystalLayoutLayer
from nightreign_overlay.plugins.map_detect.localization import rendering_translator
from nightreign_overlay.ui.overlay import OverlayConfig, OverlayManager, OverlayWindow


def get_readable_timedelta(t: timedelta, tr: Callable[..., str] | None = None) -> str:
    if tr is None:
        localized = rendering_translator()
        tr = partial(localized.tr, "map_detect")
    seconds = int(t.total_seconds())
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return tr("overlay.duration.hours", hours=hours, minutes=minutes, seconds=seconds)
    if minutes > 0:
        return tr("overlay.duration.minutes", minutes=minutes, seconds=seconds)
    return tr("overlay.duration.seconds", seconds=seconds)


@dataclass
class MapOverlayState:
    x: int | None = None
    y: int | None = None
    w: int | None = None
    h: int | None = None
    opacity: float | None = None
    visible: bool | None = None
    overlay_images: list[Image.Image] | None = None
    display_crystal_layout: bool | None = None
    clear_image: bool = False
    map_pattern_matching: bool | None = None
    map_pattern_match_time: float | None = None


class MapInfoOverlay(OverlayWindow):
    def __init__(self, manager: OverlayManager, config: OverlayConfig, tr: Callable[..., str]) -> None:
        self._real_opacity = 0.0
        self.visible = True
        self._suppressed = False
        self._tr = tr
        super().__init__(manager, config, tr("plugin.name"), QSize(10, 10))
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        # 悬浮地图信息
        self.map_pattern_idx: int | None = None
        self.overlay_images: list[Image.Image] | None = None
        self.map_pattern_match_time: float = 0.0
        self.map_pattern_matching: bool = False

        self.overlay_image_box = QLabel(self)
        self.overlay_image_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.overlay_image_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay_image_box.setScaledContents(True)

        # 悬浮水晶信息
        self.crystal_layout_idx: int | None = None
        self._crystal_layer = CrystalLayoutLayer(tr, self)

        # 右下角标签VBOX
        self.vbox = QVBoxLayout(self)
        self.vbox.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)

        def add_shadow(label: QLabel) -> None:
            shadow_effect = QGraphicsDropShadowEffect(label)
            shadow_effect.setBlurRadius(5)
            shadow_effect.setOffset(2, 2)
            shadow_effect.setColor(QColor(0, 0, 0, 160))
            label.setGraphicsEffect(shadow_effect)

        # 水晶序号标签
        self.crystal_layout_label = QLabel(self)
        self.crystal_layout_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        add_shadow(self.crystal_layout_label)
        self.vbox.addWidget(self.crystal_layout_label)

        # 地图序号标签
        self.map_pattern_label = QLabel(self)
        self.map_pattern_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        add_shadow(self.map_pattern_label)
        self.vbox.addWidget(self.map_pattern_label)

        # 检测时间标签
        self.match_time_label = QLabel(self)
        self.match_time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        add_shadow(self.match_time_label)
        self.vbox.addWidget(self.match_time_label)

        self.target_opacity = 1.0
        self.visible = True

        self.update_ui_state(
            MapOverlayState(
                w=10,
                h=10,
                opacity=0.0,
                visible=True,
            )
        )

    def set_overlay_images(self, imgs: list[Image.Image] | None) -> None:
        self.overlay_images = imgs
        self.map_pattern_idx = 0
        self.update_overlay_images()

    def update_overlay_images(self) -> None:
        if not self.overlay_images:
            self.overlay_images = None
            self.overlay_image_box.clear()
            return
        img = self.overlay_images[self.map_pattern_idx]
        data = img.convert("RGBA").tobytes("raw", "RGBA")
        qimg = QImage(data, img.width, img.height, QImage.Format.Format_RGBA8888)
        pixmap = QPixmap.fromImage(qimg)
        pixmap.setDevicePixelRatio(self.devicePixelRatio())
        self.overlay_image_box.setPixmap(pixmap)

    def next_overlay_image(self) -> None:
        if self.overlay_images is not None:
            self.map_pattern_idx += 1
            if self.map_pattern_idx >= len(self.overlay_images):
                self.map_pattern_idx = 0
            self.update_overlay_images()

    def last_overlay_image(self) -> None:
        if self.overlay_images is not None:
            self.map_pattern_idx -= 1
            if self.map_pattern_idx < 0:
                self.map_pattern_idx = len(self.overlay_images) - 1
            self.update_overlay_images()

    @property
    def crystal_layout_count(self) -> int:
        return self._crystal_layer.count

    def update_crystal_layout(self) -> None:
        self._crystal_layer.setGeometry(self.rect())
        self._crystal_layer.set_layout(self.crystal_layout_idx)

    def next_crystal_layout(self) -> None:
        if self.crystal_layout_idx is not None:
            self.crystal_layout_idx += 1
            if self.crystal_layout_idx >= self.crystal_layout_count:
                self.crystal_layout_idx = 0
            self.update_crystal_layout()

    def last_crystal_layout(self) -> None:
        if self.crystal_layout_idx is not None:
            self.crystal_layout_idx -= 1
            if self.crystal_layout_idx < 0:
                self.crystal_layout_idx = self.crystal_layout_count - 1
            self.update_crystal_layout()

    def update_ui_state(self, state: MapOverlayState) -> None:
        if state.x is not None:
            self.set_map_region(QRect(state.x, state.y, state.w, state.h))
        if state.opacity is not None:
            self.target_opacity = state.opacity
        if state.visible is not None:
            self.visible = state.visible
        if state.overlay_images is not None:
            self.set_overlay_images(state.overlay_images)
        if state.clear_image:
            self.set_overlay_images(None)
        if state.map_pattern_matching is not None:
            self.map_pattern_matching = state.map_pattern_matching
        if state.map_pattern_match_time is not None:
            self.map_pattern_match_time = state.map_pattern_match_time
        if state.display_crystal_layout is not None:
            self.crystal_layout_idx = 0 if state.display_crystal_layout else None
            self.update_crystal_layout()
        self.show_overlay()
        self.update()

    def _tick(self) -> None:
        w, h = self.width(), self.height()
        self.overlay_image_box.setGeometry(0, 0, w, h)
        self._crystal_layer.setGeometry(0, 0, w, h)

        font_size = max(8, 24 * h // 750)

        # 更新vbox
        margin = int(font_size * 0.5)
        self.vbox.setContentsMargins(margin, margin, margin, margin)
        self.vbox.setSpacing(margin // 2)

        # 更新地图序号标签
        map_pattern_text = ""
        if self.overlay_images is not None and self.map_pattern_idx is not None:
            map_pattern_text = self._tr(
                "overlay.result", index=self.map_pattern_idx + 1, total=len(self.overlay_images)
            )
        self.map_pattern_label.setText(map_pattern_text)

        # 更新水晶布局标签
        crystal_layout_text = ""
        if self.crystal_layout_idx is not None:
            crystal_layout_text = self._tr("overlay.crystal")
            if self.crystal_layout_idx == 0:
                crystal_layout_text += self._tr("overlay.all")
            else:
                crystal_layout_text += f"{self.crystal_layout_idx}"
            crystal_layout_text += f"/{self.crystal_layout_count - 1}"
        self.crystal_layout_label.setText(crystal_layout_text)

        # 更新识别时间标签
        match_time_text = ""
        if self.map_pattern_matching:
            spin_line = ["|", "/", "-", "\\"][int(time.time() * 4) % 4]
            match_time_text = self._tr("overlay.matching", spinner=spin_line)
        elif self.map_pattern_match_time > 0:
            elapsed = time.time() - self.map_pattern_match_time
            match_time_text = self._tr(
                "overlay.elapsed", elapsed=get_readable_timedelta(timedelta(seconds=elapsed), self._tr)
            )
        self.match_time_label.setText(match_time_text)

        style = f"color: white; font-size: {font_size}px;"
        for label in (self.map_pattern_label, self.crystal_layout_label, self.match_time_label):
            if label.styleSheet() != style:
                label.setStyleSheet(style)

        # 更新透明度
        threshold = 0.01
        step = 0.6
        real_opacity = self._real_opacity
        dlt = self.target_opacity - real_opacity
        if abs(dlt) > threshold:
            real_opacity += dlt * step
            self._real_opacity = real_opacity
            self.setWindowOpacity(real_opacity)
        elif 0 < abs(dlt) <= threshold:
            real_opacity = self.target_opacity
            self._real_opacity = real_opacity
            self.setWindowOpacity(real_opacity)

        self.update_visibility()

    def set_suppressed(self, suppressed: bool) -> None:
        """Temporarily force-hide map information without losing its requested state."""
        self._suppressed = suppressed
        self.update_visibility()

    def should_be_visible(self) -> bool:
        return (
            not self._suppressed
            and self.visible
            and self._real_opacity > 0.01
            and super().should_be_visible()
        )

    def set_map_region(self, rect: QRect) -> None:
        logical = mapping_for_rect(rect, QGuiApplication.screens()).to_logical(rect, truncate=True)
        self.set_base_size(logical.size())
        self._move_to(logical.topLeft())

    def dispose(self) -> None:
        self._timer.stop()
        super().dispose()


class MapIssueOverlay(OverlayWindow):
    """Clickable issue-report control positioned over the map's upper-right corner."""

    def __init__(self, source: MapInfoOverlay, tr: Callable[..., str], callback: Callable[[], None]) -> None:

        self.source = source
        config = OverlayConfig("", {"input_mode": "locked"}, lambda *_: None)
        super().__init__(source.manager, config, tr("overlay.issue_report"), QSize(1, 1))
        self._tr = tr
        self._button = QPushButton(tr("overlay.issue_report"), self)
        self._button.clicked.connect(callback)
        self._status = QLabel("", self)
        self._status.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._status.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._button, alignment=Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._status, alignment=Qt.AlignmentFlag.AlignRight)
        source.installEventFilter(self)
        source._timer.timeout.connect(self.sync_from_map)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self._status.setText(""))
        # This auxiliary control follows the map and must not alter the public overlay window list.
        source.manager.unregister(self)
        self.sync_from_map()

    def show_status(self) -> None:
        self._status.setText(self._tr("overlay.issue_recorded"))
        self._status_timer.start(5000)

    def sync_from_map(self, *_: object) -> None:
        if self._disposing:
            return
        self.setFixedSize(self.source.width(), self.source.height())
        self._button.setStyleSheet(
            "QPushButton { color: white; background: rgba(0,0,0,170); border: 0; padding: 3px 6px; }"
        )
        self._status.setStyleSheet("QLabel { color: white; background: rgba(0,0,0,170); padding: 2px 4px; }")
        self._button.setFixedHeight(max(18, round(24 * self.source.width() / 750)))
        self._move_to(self.source.pos())
        self.setWindowOpacity(self.source.windowOpacity())
        self.update_visibility()

    def should_be_visible(self) -> bool:
        return (
            bool(self.source.overlay_images) and self.source.isVisible() and self.source.should_be_visible()
        )

    def eventFilter(self, watched: object, event: object) -> bool:
        if watched is self.source and getattr(event, "type", lambda: None)() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.Hide,
        ):
            QTimer.singleShot(0, self.sync_from_map)
        return super().eventFilter(watched, event)

    def dispose(self) -> None:
        self.source.removeEventFilter(self)
        self.source._timer.timeout.disconnect(self.sync_from_map)
        self._status_timer.stop()
        super().dispose()

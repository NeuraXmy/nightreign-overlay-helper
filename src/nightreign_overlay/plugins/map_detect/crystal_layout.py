"""Render crystal layouts from shared sprites instead of full transparent map images."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml
from PIL import Image
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QImage, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import QWidget

from nightreign_overlay.core.log import get_logger
from nightreign_overlay.plugins.map_detect.image_utils import draw_text
from nightreign_overlay.plugins.map_detect.resources import get_data_path

log = get_logger(__name__)

_MAP_SIZE = 750
_NORMAL, _UNDERGROUND, _LATER = "crystal", "underground_crystal", "later_crystal"
_ALPHA = [int(value * 0.8) for value in range(256)]


class CrystalLayoutLayer(QWidget):
    """Scale the legacy 750-unit coordinates to the current overlay rectangle at paint time."""

    def __init__(self, tr: Callable[[str], str], parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._tr = tr
        data = yaml.safe_load(Path(get_data_path("crystal.yaml")).read_text(encoding="utf-8"))
        points = data["crystals"] | data["underground_crystals"]
        underground = data["underground_crystals"]
        self._layouts: list[tuple[int, list[tuple[QPoint, str]]]] = []
        for pattern in data["patterns"]:
            size = _MAP_SIZE // (25 if set(pattern["initial"]) == set(points) else 20)
            placements = []
            for stage in ("initial", "later"):
                for identifier in pattern[stage]:
                    x, y = points[identifier]
                    pos = QPoint(int(x * _MAP_SIZE) - size // 2, int(y * _MAP_SIZE) - size // 2)
                    icon = (
                        _LATER
                        if stage == "later"
                        else (_UNDERGROUND if identifier in underground else _NORMAL)
                    )
                    placements.append((pos, icon))
            self._layouts.append((size, placements))
        self._sprites: dict[int, dict[str, QPixmap]] = {}
        self._legends: dict[int, tuple[QPoint, QPixmap]] = {}
        self._index: int | None = None
        self.hide()

    @property
    def count(self) -> int:
        return len(self._layouts)

    def set_layout(self, index: int | None) -> None:
        if index == self._index:
            return
        self._index = index
        if index is None:
            self.hide()
            return
        size, _ = self._layouts[index]
        if size not in self._sprites:
            images = {name: _load_sprite(name, size) for name in (_NORMAL, _UNDERGROUND, _LATER)}
            self._sprites[size] = {name: _pixmap(image) for name, image in images.items()}
            self._legends[size] = self._build_legend(size, images)
        self.show()
        self.update()

    def _build_legend(self, size: int, images: dict[str, Image.Image]) -> tuple[QPoint, QPixmap]:
        # Use the existing bundled font and outline. Rasterize only the legend strip (shared across
        # all layouts of the same size), then keep only its nontransparent bounds.
        x, y = int(_MAP_SIZE * 0.2), int(_MAP_SIZE * 0.87)
        left, top = x - 4, y - 4
        legend = Image.new("RGBA", (_MAP_SIZE - left, _MAP_SIZE - top))
        row_height = _MAP_SIZE // 25
        rows = [(_NORMAL, "crystal"), (_UNDERGROUND, "underground")]
        first = 1
        if size != row_height:
            rows.append((_LATER, "extra"))
            first = 0
        for row, (icon, label) in enumerate(rows, start=first):
            dy = row_height * row
            legend.alpha_composite(images[icon], (x - left, y + dy - top))
            draw_text(
                legend,
                (x + row_height + 5 - left, y + dy - top),
                self._tr(f"overlay.legend.{label}"),
                20,
                color=(255, 255, 255, 220),
                outline_width=2,
                align="lt",
            )
        bounds = legend.getbbox()
        if bounds is None:
            return QPoint(left, top), QPixmap()
        return QPoint(left + bounds[0], top + bounds[1]), _pixmap(legend.crop(bounds))

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._index is None:
            return
        size, placements = self._layouts[self._index]
        sprites = self._sprites[size]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(self.width() / _MAP_SIZE, self.height() / _MAP_SIZE)
        for point, icon in placements:
            painter.drawPixmap(point, sprites[icon])
        point, legend = self._legends[size]
        painter.drawPixmap(point, legend)
        painter.end()


def _load_sprite(name: str, size: int) -> Image.Image:
    path = get_data_path(f"icons/crystal/{name}.png")
    try:
        with Image.open(path) as source:
            image = source.convert("RGBA").resize((size, size), Image.Resampling.BICUBIC)
    except OSError:
        log.warning("Could not load crystal sprite: %s", path, exc_info=True)
        return Image.new("RGBA", (size, size))
    image.putalpha(image.getchannel("A").point(_ALPHA))
    return image


def _pixmap(image: Image.Image) -> QPixmap:
    return QPixmap.fromImage(
        QImage(image.tobytes(), image.width, image.height, QImage.Format.Format_RGBA8888)
    )

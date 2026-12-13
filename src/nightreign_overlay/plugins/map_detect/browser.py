from __future__ import annotations

from PIL import Image
from PyQt6.QtCore import QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, ComboBox, FluentWidget, LineEdit, PrimaryPushButton

from nightreign_overlay.plugins.map_detect.detector import (
    MapDetector,
    MapPatternMatchResult,
    get_poi_image,
    poi_key_for,
)
from nightreign_overlay.plugins.map_detect.image_utils import draw_icon
from nightreign_overlay.plugins.map_detect.map_id_model import MapIdListModel
from nightreign_overlay.plugins.map_detect.map_info import DEMON_MERCHANT_TYPE
from nightreign_overlay.plugins.map_detect.resources import VANILLA, get_data_path, terrain_image

_NIGHTLORD_MARKER_SIZE = 115
_PRISON_MARKER_SIZE = round(_NIGHTLORD_MARKER_SIZE / 6)


class _MapPreview(QWidget):
    """Fit the original map to the available space without distorting it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(563, 563)

    def setPixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        self.update()

    def paintEvent(self, event) -> None:
        if self._pixmap.isNull():
            return
        size = self._pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect((self.width() - size.width()) // 2, 0, size.width(), size.height())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(target, self._pixmap)


class MapBrowserWindow(FluentWidget):
    def __init__(self, tr, language: str | None = None, parent=None, *, game_version: str = VANILLA):
        super().__init__(parent)
        self.setMicaEffectEnabled(False)
        self._tr = tr
        self.setWindowTitle(tr("settings.browser.window_title"))
        self.resize(599, 700)
        self.setMinimumSize(560, 500)
        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        self._detector = MapDetector(language=language, game_version=game_version)
        patterns = self._detector.info.patterns
        names = self._detector.info.name_dict
        filters = QHBoxLayout()
        self.terrain = ComboBox()
        self.terrain.addItem(tr("settings.browser.all_terrains"))
        for terrain in sorted({p.earth_shifting for p in patterns}):
            self.terrain.addItem(names.get(200000 + terrain, str(terrain)), userData=terrain)
        self.nightlord = ComboBox()
        self.nightlord.addItem(tr("manual_filter.all_nightlords"))
        for nightlord in sorted({p.nightlord for p in patterns}):
            self.nightlord.addItem(names.get(100000 + nightlord, str(nightlord)), userData=nightlord)
        self.map_id = QComboBox()
        self._map_id_model = MapIdListModel(self.map_id)
        self.map_id.setModel(self._map_id_model)
        self.map_id.setMinimumWidth(92)
        self.map_id.setPlaceholderText(tr("manual_filter.map_id"))
        self.map_id.setAccessibleName(tr("manual_filter.map_id"))
        for label, combo in (
            ("manual_filter.earth_shifting", self.terrain),
            ("manual_filter.nightlord", self.nightlord),
        ):
            filters.addWidget(BodyLabel(tr(label)))
            filters.addWidget(combo, 1)
        filters.addWidget(self.map_id)
        layout.addLayout(filters)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(BodyLabel(tr("settings.browser.input_label")))
        self.input = LineEdit()
        self.input.setPlaceholderText(tr("settings.browser.placeholder"))
        self.input.setClearButtonEnabled(True)
        self.button = PrimaryPushButton(tr("settings.browser.browse"))
        self.status = BodyLabel()
        self.status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        controls.addWidget(self.input)
        controls.addWidget(self.button)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        self.image = _MapPreview()
        layout.addWidget(self.image, 1)
        window_layout = QVBoxLayout(self)
        window_layout.setContentsMargins(0, self.titleBar.height(), 0, 0)
        window_layout.setSpacing(0)
        window_layout.addWidget(root)
        self.titleBar.raise_()
        self.button.clicked.connect(self.browse)
        self.input.returnPressed.connect(self.browse)
        self.terrain.currentIndexChanged.connect(self._refresh_ids)
        self.nightlord.currentIndexChanged.connect(self._refresh_ids)
        self.map_id.activated.connect(self._browse_selection)
        self._refresh_ids()

    def _refresh_ids(self) -> None:
        terrain = self.terrain.currentData()
        nightlord = self.nightlord.currentData()
        self._map_id_model.set_ids(
            pattern.id
            for pattern in self._detector.info.patterns
            if (terrain is None or pattern.earth_shifting == terrain)
            and (nightlord is None or pattern.nightlord == nightlord)
        )
        self.map_id.setCurrentIndex(-1)
        self.map_id.setEnabled(self.map_id.count() > 0)

    def _browse_selection(self, index: int) -> None:
        self.input.setText(self.map_id.itemText(index))
        self.browse()

    def browse(self):
        try:
            pattern_id = int(self.input.text().strip())
        except ValueError:
            self.status.setText(self._tr("settings.browser.invalid"))
            return
        self.status.setText(self._tr("settings.browser.drawing"))
        self.button.setEnabled(False)
        QTimer.singleShot(0, lambda: self._draw(pattern_id))

    def _draw(self, pattern_id: int):
        try:
            pattern = next(p for p in self._detector.info.patterns if p.id == pattern_id)
        except StopIteration:
            self.status.setText(self._tr("settings.browser.not_found"))
            self.button.setEnabled(True)
            return
        try:
            size = (750, 750)
            bg = Image.open(get_data_path(terrain_image(pattern.earth_shifting))).convert("RGBA").resize(size)
            # Place prison markers beneath every POI, including overlapping neighbouring POIs.
            with Image.open(get_data_path("icons/prison.png")) as source:
                prison = source.convert("RGBA")
            prison.thumbnail((_PRISON_MARKER_SIZE, _PRISON_MARKER_SIZE), Image.Resampling.LANCZOS)
            for pos, construct in pattern.constructions():
                if construct.type // 10 in (4650, 4660, 4670, 4680):
                    x = int(pos[0] * size[0] / 750 - prison.width / 2)
                    y = int(pos[1] * size[1] / 750 - prison.height / 2)
                    bg.alpha_composite(prison, (x, y))

            # Draw all POIs first, so the map information layer remains readable above them.
            for pos, construct in pattern.constructions():
                ctype = construct.type
                if ctype == DEMON_MERCHANT_TYPE:
                    with Image.open(get_data_path("icons/demon_merchant.png")) as source:
                        draw_icon(bg, pos, source.convert("RGBA"), (30, 30))
                    continue
                poi_key = poi_key_for(self._detector.info, ctype)
                if poi_key is None:
                    continue
                icon = get_poi_image(ctype, with_subicon=True, info=self._detector.info)
                x = int(pos[0] * size[0] / 750 - icon.width / 2)
                y = int(pos[1] * size[1] / 750 - icon.height / 2)
                bg.alpha_composite(icon, (x, y))

            # Evernight uses the same ordinary nightlord portrait as the selected nightlord.
            nl = Image.open(get_data_path("icons/nightlord/bg.png")).convert("RGBA")
            try:
                icon = Image.open(get_data_path(f"icons/nightlord/{pattern.nightlord}.png")).convert("RGBA")
            except FileNotFoundError:
                icon = Image.open(get_data_path("icons/nightlord/unk.png")).convert("RGBA")
            icon.thumbnail((int(nl.width * 0.65), int(nl.height * 0.65)))
            nl.alpha_composite(icon, ((nl.width - icon.width) // 2, (nl.height - icon.height) // 2))
            nl.thumbnail((_NIGHTLORD_MARKER_SIZE, _NIGHTLORD_MARKER_SIZE))
            bg.alpha_composite(nl, (18, size[1] - nl.height - 18))

            overlay = self._detector._draw_overlay_image(
                MapPatternMatchResult(pattern, pattern.nightlord, 0, 0), size, 0
            )
            bg.alpha_composite(overlay)
            qimg = QImage(bg.tobytes("raw", "RGBA"), bg.width, bg.height, QImage.Format.Format_RGBA8888)
            self.image.setPixmap(QPixmap.fromImage(qimg.copy()))
            self.status.setText(self._tr("settings.browser.done", id=pattern_id))
        except (OSError, ValueError, KeyError):
            self.status.setText(self._tr("settings.browser.not_found"))
        finally:
            self.button.setEnabled(True)

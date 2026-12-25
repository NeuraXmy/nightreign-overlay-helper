"""Interactive transparent overlay for manually narrowing map candidates."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from html import escape

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QRect, QSignalBlocker, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygon,
    QRegion,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListView,
    QMenu,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

from nightreign_overlay.plugins.map_detect.manual_catalog import (
    EMPTY,
    UNSET,
    ManualFilterCatalog,
    NamedPoint,
    PoiChoice,
    Subicon,
)
from nightreign_overlay.plugins.map_detect.map_id_model import MapIdListModel
from nightreign_overlay.plugins.map_detect.map_info import Position
from nightreign_overlay.ui.overlay import OverlayConfig, OverlayManager, OverlayWindow

_OPTION_HOVER = "#54728e"
_BOSS_OPTION_STYLE = (
    "QFrame { background: #263442; border: 1px solid #74899f; }"
    "QPushButton { color: white; background: #3a4d60; border: 1px solid #687f96; padding: 4px; }"
    f"QPushButton:hover, QPushButton[selected=true]:hover {{ background: {_OPTION_HOVER}; }}"
    "QPushButton[selected=true] { background: #486681; }"
    "QPushButton:pressed { background: #20344a; }"
)


class _FilterCombo(QComboBox):
    choicesRequested = pyqtSignal()
    inline = False
    columns = 1

    def showPopup(self) -> None:
        if self.isEnabled():
            self.choicesRequested.emit()

    def wheelEvent(self, event) -> None:
        if self.columns > 1:
            event.ignore()
        else:
            super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        if self.columns > 1 and event.key() in (
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
            Qt.Key.Key_PageUp,
            Qt.Key.Key_PageDown,
        ):
            self.showPopup()
            return
        super().keyPressEvent(event)


class _ClearablePointButton(QPushButton):
    clearRequested = pyqtSignal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton and self.rect().contains(event.position().toPoint()):
            event.accept()
            self.clearRequested.emit()
            return
        super().mouseReleaseEvent(event)


class _PointButton(_ClearablePointButton):
    """Offset only the content, leaving the border and hit area in place."""

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, option)
        option.rect.translate(0, -1)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, option)


class _NamedOptionButton(QPushButton):
    """Use the same text layout for plain and highlighted named options."""

    def __init__(self, text: str, tag: str, parent: QWidget, *, highlighted: bool = False) -> None:
        super().__init__(text, parent)
        markup = escape(text)
        if highlighted:
            markup = f'<span style="color: #ffeb3b;">{markup}</span>'
        elif tag:
            prefix, _, name = text.partition(tag)
            markup = f'{escape(prefix)}<span style="color: #ffeb3b;">{escape(tag)}</span>{escape(name)}'
        label = QLabel(markup, self)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        label.setStyleSheet(
            "QLabel { color: white; background: transparent; border: 0; }QLabel:disabled { color: #a9b3bc; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 0, 5, 0)
        layout.addWidget(label)
        self.setMinimumWidth(label.sizeHint().width() + 10)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        QStylePainter(self).drawControl(QStyle.ControlElement.CE_PushButton, option)


def _scrollbar_width(panel: QScrollArea) -> int:
    style = panel.style()
    return style.pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent) + max(
        4, style.pixelMetric(QStyle.PixelMetric.PM_ScrollView_ScrollBarSpacing)
    )


def _fit_boss_contents(panel: QScrollArea, contents: QWidget, width: int, height_limit: int) -> QSize:
    panel.setFrameShape(QFrame.Shape.NoFrame)
    panel.setStyleSheet("QScrollArea { background: #263442; border: 0; padding: 0; }")
    panel.ensurePolished()
    panel.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    bar = _scrollbar_width(panel)
    preferred = contents.sizeHint().expandedTo(contents.minimumSizeHint())
    if preferred.width() <= width and preferred.height() <= height_limit:
        panel.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        contents.resize(preferred)
        return preferred

    content_width = max(1, width - bar)
    if content_width < preferred.width():
        for button in contents.findChildren(_NamedOptionButton):
            button.setMinimumWidth(0)
            button.findChild(QLabel).setWordWrap(True)
    layout = contents.layout()
    content_height = max(preferred.height(), layout.heightForWidth(content_width))
    panel.setVerticalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAlwaysOn
        if content_height > height_limit
        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    contents.resize(content_width, content_height)
    return QSize(width, min(content_height, height_limit))


class _FilterChoiceDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        option.displayAlignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        option.textElideMode = Qt.TextElideMode.ElideNone

    def sizeHint(self, option, index) -> QSize:
        return self.parent().gridSize() - QSize(2, 0)


class _BossPopup(QWidget):
    def __init__(self, parent: QWidget, primary: QScrollArea, *, inline: bool) -> None:
        flags = Qt.WindowType.Widget if inline else Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
        super().__init__(parent, flags)
        self.primary = primary
        primary.setParent(self)
        self.side = QScrollArea(self)
        self.side.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.side.hide()

    def show_side_list(self, contents: QWidget, anchor: QWidget, bounds: QRect) -> None:
        gap = 6
        anchor_center = self.mapFromGlobal(anchor.mapToGlobal(anchor.rect().center()))
        center_y = self.y() + anchor_center.y()
        bar = _scrollbar_width(self.side)
        combined_width = max(2, bounds.width() - gap)
        preferred_size = contents.sizeHint().expandedTo(contents.minimumSizeHint())
        preferred_side_width = preferred_size.width() + (
            bar if preferred_size.height() > bounds.height() else 0
        )
        primary_width = min(
            self.primary.width(), max(combined_width // 2, combined_width - preferred_side_width)
        )
        if primary_width != self.primary.width():
            size = _fit_boss_contents(
                self.primary, self.primary.widget(), primary_width, self.primary.height()
            )
            self.primary.setFixedSize(size)
        side_width = min(preferred_side_width, combined_width - primary_width)
        side_size = _fit_boss_contents(self.side, contents, side_width, bounds.height())
        side_width, side_height = side_size.width(), side_size.height()
        side_y = max(bounds.top(), min(center_y - (side_height - 1) // 2, bounds.bottom() + 1 - side_height))
        primary_y = self.y() + self.primary.y()
        top = min(primary_y, side_y)
        width = primary_width + gap + side_width
        x = max(bounds.left(), min(self.x(), bounds.right() + 1 - width))
        self.primary.move(0, primary_y - top)
        self.side.setWidget(contents)
        self.side.setGeometry(primary_width + gap, side_y - top, side_width, side_height)
        self.setGeometry(
            x, top, width, max(self.primary.geometry().bottom(), self.side.geometry().bottom()) + 1
        )
        self.setMask(QRegion(self.primary.geometry()) | QRegion(self.side.geometry()))
        self.side.show()


class _DiamondButton(_ClearablePointButton):
    """Use the POI colors with an actual diamond border and hit region."""

    unset = True
    _hovered = False

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def clear_hover_visual(self) -> None:
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(255, 255, 255, 80) if self.unset else QColor(100, 100, 100, 85))
        painter.setPen(
            QPen(QColor("white") if self._hovered else QColor(0, 0, 0, 210), 2 if self._hovered else 1)
        )
        w, h = self.width() - 1, self.height() - 1
        painter.drawPolygon(
            QPolygon([QPoint(w // 2, 1), QPoint(w - 1, h // 2), QPoint(w // 2, h - 1), QPoint(1, h // 2)])
        )
        painter.setPen(QColor("black") if self.unset else QColor("white"))
        painter.drawText(self.rect().translated(0, -1), Qt.AlignmentFlag.AlignCenter, self.text())


class ManualFilterOverlay(OverlayWindow):
    """Cover the calibrated map region with interactive manual-filter controls."""

    earthShiftingChanged = pyqtSignal(object)
    nightlordChanged = pyqtSignal(object)
    visibilityChanged = pyqtSignal(bool)
    poiChoiceChanged = pyqtSignal(object, object)
    autoRecognizeRequested = pyqtSignal(object)
    visiblePoisRequested = pyqtSignal()
    applyRequested = pyqtSignal()
    mapIdSelected = pyqtSignal(int)

    def __init__(
        self,
        manager: OverlayManager,
        tr: Callable[..., str],
        earth_shiftings: Sequence[tuple[int, str]],
        nightlords: Sequence[tuple[int, str]],
    ) -> None:
        # OverlayWindow.__init__ calls should_be_visible(), so these must exist first.
        self._map_open = False
        self._capture_hidden = False
        config = OverlayConfig("", {"input_mode": "locked"}, lambda *_: None)
        super().__init__(manager, config, tr("manual_filter.title"), QSize(1, 1))
        self._tr = tr
        self.catalog: ManualFilterCatalog | None = None
        self.earth_shifting: int | None = None
        self.nightlord: int | None = None
        self.explicit_choices: dict[Position | NamedPoint, PoiChoice] = {}
        self.inferred_choices: dict[Position | NamedPoint, PoiChoice] = {}
        self.position_buttons: dict[Position, QPushButton] = {}
        self.named_buttons: dict[NamedPoint, QPushButton] = {}
        self.badge_buttons: dict[Position, QPushButton] = {}
        self._visible_positions: set[Position | NamedPoint] = set()
        self._recognizing_pos: Position | None = None
        self._recognizing_visible_pois = False
        self._popup: QWidget | None = None
        self._popup_anchor: QWidget | None = None

        self.earth_shifting_combo = _FilterCombo(self)
        self.earth_shifting_combo.setPlaceholderText(tr("manual_filter.unselected"))
        for earth_shifting, name in earth_shiftings:
            self.earth_shifting_combo.addItem(name, earth_shifting)
        self.earth_shifting_combo.setCurrentIndex(-1)
        self.earth_shifting_combo.currentIndexChanged.connect(self._on_earth_shifting_changed)

        self.nightlord_combo = _FilterCombo(self)
        self.nightlord_combo.addItem(tr("manual_filter.all_nightlords"), None)
        for nightlord, name in nightlords:
            self.nightlord_combo.addItem(name, nightlord)
        self.nightlord_combo.currentIndexChanged.connect(self._on_nightlord_changed)

        self.map_id_combo = _FilterCombo(self)
        self.map_id_model = MapIdListModel(self.map_id_combo)
        self.map_id_combo.setModel(self.map_id_model)
        self.map_id_combo.columns = 2
        self.map_id_combo.setPlaceholderText(tr("manual_filter.map_id"))
        self.map_id_combo.setAccessibleName(tr("manual_filter.map_id"))
        self.map_id_combo.setEnabled(False)
        self.map_id_combo.activated.connect(self._map_id_activated)
        self._combos = (self.earth_shifting_combo, self.nightlord_combo, self.map_id_combo)

        combo_style = (
            "QComboBox { color: white; background: rgba(53, 69, 87, 235);"
            " border: 1px solid #92bde3; border-radius: 4px; padding: 2px 24px 2px 8px; }"
            "QComboBox:hover { background: rgba(72, 102, 129, 245); }"
            "QComboBox:disabled { color: #a9b3bc; border-color: #687f96; }"
            "QComboBox QAbstractItemView { color: white; background: #354557;"
            " selection-background-color: #486681; }"
            f"QComboBox QAbstractItemView::item:hover {{ background: {_OPTION_HOVER}; }}"
        )
        for combo in self._combos:
            combo.setStyleSheet(combo_style)
            combo.view().setMouseTracking(True)
            combo.choicesRequested.connect(lambda combo=combo: self._show_combo_choices(combo))

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(QLabel(tr("manual_filter.earth_shifting"), self))
        row.addWidget(self.earth_shifting_combo)
        row.addWidget(QLabel(tr("manual_filter.nightlord"), self))
        row.addWidget(self.nightlord_combo)
        row.addStretch(1)

        self.visible_pois_button = QPushButton(tr("manual_filter.recognize_visible_pois"), self)
        self.visible_pois_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.visible_pois_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.visible_pois_button.setEnabled(False)
        self.visible_pois_button.clicked.connect(self.visiblePoisRequested.emit)

        map_id_row = QHBoxLayout()
        map_id_row.setContentsMargins(0, 0, 0, 0)
        map_id_row.setSpacing(8)
        map_id_row.addWidget(QLabel(tr("manual_filter.or_select_directly"), self))
        map_id_row.addWidget(self.map_id_combo)
        map_id_row.addWidget(self.visible_pois_button)
        map_id_row.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 6, 6)
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        layout.addLayout(map_id_row)
        layout.addStretch(1)

        self.status_label = QLabel("", self)
        self.status_label.hide()
        self.filter_hint = QLabel(tr("manual_filter.filter_hint"), self)
        self.filter_hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.filter_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.filter_hint.setStyleSheet("color: #e5edf5; background: rgba(0, 0, 0, 150); padding: 3px;")
        self.filter_hint.hide()
        self.apply_button = QPushButton(tr("manual_filter.apply_now"), self)
        self.apply_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.apply_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_button.setStyleSheet(
            "QPushButton { color: white; background: rgba(53, 69, 87, 235); border: 1px solid #92bde3;"
            " border-radius: 4px; padding: 3px 8px; font-weight: bold; }"
            "QPushButton:hover { background: rgba(72, 102, 129, 245); }"
            "QPushButton:pressed { background: #20344a; }"
        )
        self.visible_pois_button.setStyleSheet(
            self.apply_button.styleSheet() + "QPushButton:disabled { color: #a9b3bc; border-color: #687f96; }"
        )
        self.apply_button.clicked.connect(lambda _checked=False: self.applyRequested.emit())
        self.apply_button.hide()
        self._apply_control_size()

    # Catalog and filter state ------------------------------------------------------------------

    def set_catalog(self, catalog: ManualFilterCatalog) -> None:
        if self.catalog is catalog:
            return
        self.catalog = catalog
        for pos in catalog.all_positions():
            position = _PointButton("+", self)
            position.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            position.setCursor(Qt.CursorShape.PointingHandCursor)
            position.clicked.connect(lambda _checked=False, p=pos: self._show_base_popup(p))
            position.clearRequested.connect(lambda p=pos: self._clear_point_choice(p))
            position.hide()
            self.position_buttons[pos] = position

            badge = _PointButton("+", self)
            badge.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            badge.setCursor(Qt.CursorShape.PointingHandCursor)
            badge.clicked.connect(lambda _checked=False, p=pos: self._show_badge_popup(p))
            badge.hide()
            self.badge_buttons[pos] = badge
        for point in catalog.named_positions():
            button = (_DiamondButton if point.kind == "boss" else _PointButton)("+", self)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, p=point: self._show_named_popup(p))
            button.clearRequested.connect(lambda p=point: self._clear_point_choice(p))
            button.hide()
            self.named_buttons[point] = button
        self._layout_position_buttons()

    def reset_selection(self) -> None:
        """Restore entry defaults without treating the reset as user input."""
        earth_blocker = QSignalBlocker(self.earth_shifting_combo)
        nightlord_blocker = QSignalBlocker(self.nightlord_combo)
        # Force the placeholder state on every entry, even when the previous
        # session left a recognized terrain selected.
        self.earth_shifting_combo.setCurrentIndex(-1)
        self.earth_shifting_combo.setPlaceholderText(self._tr("manual_filter.unselected"))
        self.nightlord_combo.setCurrentIndex(0)
        self.earth_shifting = None
        self.nightlord = None
        del earth_blocker, nightlord_blocker
        self.clear_poi_choices()
        self.refresh_positions()
        self.show_select_earth_shifting()

    def set_recognized_parameters(self, earth_shifting: int | None, nightlord: int | None) -> None:
        earth_blocker = QSignalBlocker(self.earth_shifting_combo)
        nightlord_blocker = QSignalBlocker(self.nightlord_combo)
        earth_index = self.earth_shifting_combo.findData(earth_shifting)
        self.earth_shifting_combo.setCurrentIndex(earth_index if earth_index >= 0 else -1)
        nightlord_index = self.nightlord_combo.findData(nightlord)
        self.nightlord_combo.setCurrentIndex(nightlord_index if nightlord_index >= 0 else 0)
        self.earth_shifting = earth_shifting
        self.nightlord = nightlord
        del earth_blocker, nightlord_blocker
        self.refresh_positions()

    def clear_poi_choices(self) -> None:
        self.explicit_choices.clear()
        self.inferred_choices.clear()
        self._recognizing_pos = None
        self.clear_status()
        self.close_popup()
        self._refresh_buttons()

    def set_filter_state(
        self,
        explicit: dict[Position | NamedPoint, PoiChoice],
        inferred: dict[Position | NamedPoint, PoiChoice],
    ) -> None:
        self.explicit_choices = dict(explicit)
        self.inferred_choices = dict(inferred)
        self._recognizing_pos = None
        self._refresh_buttons()

    def set_candidate_ids(self, map_ids: Sequence[int]) -> None:
        if self._popup_anchor is self.map_id_combo:
            self.close_popup()
        self.map_id_model.set_ids(map_ids)
        self.map_id_combo.setCurrentIndex(-1)
        self.map_id_combo.setEnabled(self.map_id_combo.count() > 0)

    def _map_id_activated(self, index: int) -> None:
        map_id = self.map_id_combo.itemData(index)
        if map_id is not None:
            self.mapIdSelected.emit(int(map_id))

    def refresh_positions(self) -> None:
        if self.catalog is None or self.earth_shifting is None:
            self._visible_positions = set()
        else:
            self._visible_positions = set(self.catalog.filter_positions(self.earth_shifting, self.nightlord))
        self._refresh_buttons()

    def set_auto_recognizing(self, pos: Position | None, *, all_visible: bool = False) -> None:
        self._recognizing_pos = pos
        self._recognizing_visible_pois = all_visible
        self.visible_pois_button.setText(
            self._tr(
                "manual_filter.recognizing_visible_pois"
                if all_visible
                else "manual_filter.recognize_visible_pois"
            )
        )
        self._refresh_buttons()

    def show_select_earth_shifting(self) -> None:
        self._show_status(self._tr("manual_filter.select_earth_shifting"), "#ff4242")

    def show_entry_recognizing(self) -> None:
        self._show_status(self._tr("manual_filter.recognizing_entry"), "white")

    def show_candidate_count(self, count: int, can_apply: bool = False) -> None:
        self._show_status(
            self._tr("manual_filter.remaining_candidates", count=count), "white", can_apply, show_hint=True
        )

    def show_no_match(self) -> None:
        self._show_status(self._tr("manual_filter.no_match"), "#ff4242")

    def _show_status(
        self, text: str, color: str, can_apply: bool = False, *, show_hint: bool = False
    ) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"color: {color}; background: rgba(0, 0, 0, 150); padding: 3px; font-weight: bold;"
        )
        self.status_label.show()
        self.status_label.raise_()
        self.filter_hint.setVisible(show_hint)
        self.filter_hint.raise_()
        self.apply_button.setVisible(can_apply)
        self.apply_button.raise_()
        self._layout_status()

    def clear_status(self) -> None:
        self.status_label.hide()
        self.filter_hint.hide()
        self.apply_button.hide()

    # Visibility --------------------------------------------------------------------------------

    def set_map_open(self, open_: bool) -> None:
        """Temporarily hide with the map while retaining the current choices."""
        if open_ == self._map_open:
            return
        self._map_open = open_
        self.update_visibility()
        self.visibilityChanged.emit(self.should_be_visible())

    @property
    def map_open(self) -> bool:
        return self._map_open

    def set_capture_hidden(self, hidden: bool) -> None:
        if hidden == self._capture_hidden:
            return
        self._capture_hidden = hidden
        self.update_visibility()
        self.visibilityChanged.emit(self.should_be_visible())

    def should_be_visible(self) -> bool:
        return self._map_open and not self._capture_hidden and super().should_be_visible()

    @property
    def inline_choices_open(self) -> bool:
        return self._keep_game_focus and self._popup is not None

    @property
    def map_id_choices_open(self) -> bool:
        return self._popup_anchor is self.map_id_combo

    def set_keep_game_focus(self, enabled: bool) -> None:
        self.close_popup()
        super().set_keep_game_focus(enabled)
        for combo in self._combos:
            if combo.inline != self._keep_game_focus:
                combo.hidePopup()
                combo.inline = self._keep_game_focus
                combo.setFocusPolicy(Qt.FocusPolicy.NoFocus if combo.inline else Qt.FocusPolicy.WheelFocus)

    def hideEvent(self, event) -> None:
        if self._keep_game_focus or isinstance(self._popup, (QScrollArea, _BossPopup)):
            self.close_popup()
        super().hideEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if event.reason() == QContextMenuEvent.Reason.Mouse:
            event.accept()
            return
        super().contextMenuEvent(event)

    # Choices and popup --------------------------------------------------------------------------

    def _show_combo_choices(self, combo: _FilterCombo) -> None:
        self.close_popup()
        count = combo.count()
        if not count:
            return
        columns = combo.columns
        contents = QFrame()
        contents.setStyleSheet(
            "QFrame { background: #263442; border: 1px solid #74899f; }"
            "QListView { color: white; background: #263442; border: 0; }"
            "QListView::item { padding: 4px 8px; }"
            "QListView::item:selected { background: #486681; }"
            f"QListView::item:hover {{ background: {_OPTION_HOVER}; }}"
        )
        layout = QVBoxLayout(contents)
        layout.setContentsMargins(1, 1, 1, 1)
        view = QListView(contents)
        view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        view.setMouseTracking(True)
        view.setViewMode(QListView.ViewMode.IconMode)
        view.setMovement(QListView.Movement.Static)
        view.setFlow(QListView.Flow.LeftToRight)
        view.setWrapping(True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setUniformItemSizes(True)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        model = combo.model()
        view.setModel(model)
        view.setItemDelegate(_FilterChoiceDelegate(view))
        metrics = view.fontMetrics()
        text_width = max(metrics.horizontalAdvance(combo.itemText(i)) for i in range(count))
        cell_width = max(64, combo.width() // columns, text_width + 24)
        view.setGridSize(QSize(cell_width, 24))
        # Qt wraps a cell when its right edge reaches the viewport boundary.
        rows = (count + columns - 1) // columns
        view.setFixedSize(columns * cell_width + 2, rows * 24)
        view.setCurrentIndex(model.index(combo.currentIndex(), 0))
        view.clicked.connect(
            lambda index: self._popup_choice(lambda: self._select_combo_choice(combo, index.row()))
        )
        layout.addWidget(view)
        self._popup_anchor = combo
        self._show_scroll_panel(contents, combo, inline=self._keep_game_focus)

    def _select_combo_choice(self, combo: _FilterCombo, row: int) -> None:
        if combo is self.map_id_combo:
            self._map_id_activated(row)
        else:
            combo.setCurrentIndex(row)

    def _clear_point_choice(self, point: Position | NamedPoint) -> None:
        if point in self.explicit_choices:
            self._popup_choice(lambda: self.poiChoiceChanged.emit(point, None))

    def _show_named_popup(self, point: NamedPoint) -> None:
        if self.catalog is None or self.earth_shifting is None:
            return
        choices = self.catalog.named_options(
            self.earth_shifting, self.nightlord, self.explicit_choices, point
        )
        available = set(choices)
        if point.kind == "boss":
            choices = [value for value in choices if self.catalog.boss_wildcard_for(value) is None]
        empty = self._tr("manual_filter.empty")
        labels = {
            ctype: self.catalog.named_option_label(point, ctype) if ctype else empty for ctype in choices
        }
        groups = {i: value for i, value in enumerate(choices) if self.catalog.is_boss_wildcard(value)}
        for value in groups.values():
            labels[value] += "..."
        if point.kind == "boss" or self._keep_game_focus:
            current = self._display_choice(point)
            active = (self.catalog.boss_wildcard_for(current.base) or current.base) if current else None
            selected = choices.index(active) if active in choices else -1
            self._show_popup(
                self.named_buttons[point],
                [
                    (
                        labels[ctype],
                        None,
                        lambda value=ctype: self.poiChoiceChanged.emit(point, PoiChoice(value, None)),
                    )
                    for ctype in choices
                ],
                columns=1,
                selected=selected,
                scrollable=point.kind == "boss",
                boss_groups=groups if point.kind == "boss" else None,
                open_group=lambda group, button: self._show_boss_variants(point, group, available, button),
            )
            return
        self.close_popup()
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { color: white; background: #263442; border: 1px solid #74899f;"
            " font-size: 12px; padding: 3px; }"
            "QMenu::item { padding: 3px 12px; }"
            "QMenu::item:selected { background: #54728e; }"
        )
        for ctype in choices:
            action = menu.addAction(labels[ctype])
            action.triggered.connect(
                lambda _checked=False, value=ctype: self._popup_choice(
                    lambda: self.poiChoiceChanged.emit(point, PoiChoice(value, None))
                )
            )
        self._popup = menu
        self._popup_anchor = self.named_buttons[point]
        menu.aboutToHide.connect(self._clear_popup_hover)
        anchor = self._popup_anchor
        menu.popup(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _show_boss_variants(
        self, point: NamedPoint, group: int, available: set[int], anchor: QWidget
    ) -> None:
        panel = self._popup
        catalog = self.catalog
        if not isinstance(panel, _BossPopup) or catalog is None:
            return
        variants = [boss for boss in catalog.boss_wildcard_members(group) if boss in available]
        if len(variants) == 1:
            self._popup_choice(lambda: self.poiChoiceChanged.emit(point, PoiChoice(group, None)))
            return
        tag = self._tr("manual_filter.boss_wildcard")
        contents = QFrame()
        contents.setStyleSheet(_BOSS_OPTION_STYLE)
        layout = QVBoxLayout(contents)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        current = self._display_choice(point)
        for value in (group, *variants):
            name = catalog.boss_name(value)
            button = _NamedOptionButton(
                f"{tag} {name}" if value == group else name, tag if value == group else "", contents
            )
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMinimumHeight(24)
            button.setProperty("selected", current is not None and value == current.base)
            button.clicked.connect(
                lambda _checked=False, choice=value: self._popup_choice(
                    lambda: self.poiChoiceChanged.emit(point, PoiChoice(choice, None))
                )
            )
            layout.addWidget(button)
        contents.adjustSize()
        panel.show_side_list(contents, anchor, self._popup_bounds(anchor, inline=self._keep_game_focus))

    def _show_base_popup(self, pos: Position) -> None:
        if self.catalog is None or self.earth_shifting is None or pos == self._recognizing_pos:
            return
        options: list[tuple[str | None, Image.Image | None, Callable[[], None]]] = [
            (
                self._tr("manual_filter.auto_recognize"),
                None,
                lambda: self.autoRecognizeRequested.emit(pos),
            )
        ]
        for base in self.catalog.base_options(
            self.earth_shifting, self.nightlord, self.explicit_choices, pos
        ):
            if base == EMPTY:
                options.append((self._tr("manual_filter.empty"), None, lambda: self._choose_base(pos, EMPTY)))
            else:
                options.append(
                    (None, self.catalog.base_image(base), lambda b=base: self._choose_base(pos, b))
                )
        self._show_popup(self.position_buttons[pos], options)

    def _show_badge_popup(self, pos: Position) -> None:
        if self.catalog is None or self.earth_shifting is None:
            return
        displayed = self._display_choice(pos)
        if displayed is None or displayed.base == EMPTY:
            return
        options: list[tuple[str | None, Image.Image | None, Callable[[], None]]] = []
        for subicon in self.catalog.subicon_options(
            self.earth_shifting, self.nightlord, self.explicit_choices, pos, displayed.base
        ):
            if subicon is None:
                options.append(
                    (
                        self._tr("manual_filter.empty"),
                        None,
                        lambda: self._choose_badge(pos, None),
                    )
                )
            else:
                options.append(
                    (None, self.catalog.subicon_image(subicon), lambda s=subicon: self._choose_badge(pos, s))
                )
        self._show_popup(self.badge_buttons[pos], options)

    def _choose_base(self, pos: Position, base: int) -> None:
        self.poiChoiceChanged.emit(pos, PoiChoice(base, None if base == EMPTY else UNSET))

    def _choose_badge(self, pos: Position, subicon: Subicon) -> None:
        displayed = self._display_choice(pos)
        if displayed is not None:
            self.poiChoiceChanged.emit(pos, PoiChoice(displayed.base, subicon))

    def _show_popup(
        self,
        anchor: QWidget,
        options: list[tuple[str | None, Image.Image | None, Callable[[], None]]],
        *,
        columns: int = 4,
        selected: int = -1,
        scrollable: bool = False,
        boss_groups: dict[int, int] | None = None,
        open_group: Callable[[int, QWidget], None] | None = None,
    ) -> None:
        self.close_popup()
        if not options:
            return
        inline = self._keep_game_focus
        popup = QFrame() if inline or scrollable else QFrame(None, Qt.WindowType.Popup)
        popup.setStyleSheet(
            "QFrame { background: #263442; border: 1px solid #74899f; }"
            "QPushButton { color: white; background: #3a4d60; border: 1px solid #687f96; padding: 4px; }"
            f"QPushButton:hover, QPushButton[selected=true]:hover {{ background: {_OPTION_HOVER}; }}"
            + ("QPushButton { text-align: left; }" if columns == 1 or scrollable else "")
            + (
                "QPushButton[selected=true] { background: #486681; }"
                "QPushButton:pressed { background: #20344a; }"
                if inline or scrollable
                else ""
            )
        )
        grid = QGridLayout(popup)
        grid.setContentsMargins(6, 6, 6, 6)
        grid.setSpacing(4)
        for index, (text, image, callback) in enumerate(options):
            button = (
                _NamedOptionButton(text or "", "", popup, highlighted=index in boss_groups)
                if boss_groups is not None
                else QPushButton(text or "", popup)
            )
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if scrollable or (inline and columns == 1):
                button.setProperty("selected", index == selected)
                button.setMinimumHeight(24)
            else:
                button.setFixedSize(80 if text else 42, 42)
            if image is not None:
                button.setIcon(QIcon(_pil_pixmap(image)))
                button.setIconSize(QSize(34, 34))
            if open_group is not None and boss_groups is not None and index in boss_groups:
                button.clicked.connect(
                    lambda _checked=False, group=boss_groups[index], row=button: open_group(group, row)
                )
            else:
                button.clicked.connect(lambda _checked=False, cb=callback: self._popup_choice(cb))
            grid.addWidget(button, index // columns, index % columns)
        popup.adjustSize()
        self._popup_anchor = anchor
        if inline or scrollable:
            self._show_scroll_panel(popup, anchor, inline=inline, boss=scrollable)
        else:
            popup.move(anchor.mapToGlobal(QPoint(0, anchor.height())))
            self._popup = popup
            popup.installEventFilter(self)
            popup.show()

    def _popup_bounds(self, anchor: QWidget, *, inline: bool) -> QRect:
        screen = QGuiApplication.screenAt(anchor.mapToGlobal(anchor.rect().center())) or self.screen()
        work_area = screen.availableGeometry()
        if inline:
            work_area.translate(-self.mapToGlobal(QPoint()))
            return work_area.intersected(self.rect())
        return work_area

    def _show_scroll_panel(
        self, contents: QWidget, anchor: QWidget, *, inline: bool, boss: bool = False
    ) -> None:
        panel = QScrollArea(self)
        if not inline and not boss:
            panel.setWindowFlags(Qt.WindowType.Popup)
        panel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        panel.setWidget(contents)
        panel.setStyleSheet("QScrollArea { background: #263442; border: 0; }")
        size = contents.size()
        bar = panel.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        top = anchor.mapTo(self, QPoint())
        below = top.y() + anchor.height()
        above_space = top.y()
        below_space = self.height() - below
        height_limit = max(1, above_space, below_space)
        bounds = self.rect()
        if boss:
            height_limit = min(self.height(), height_limit + self.height() // 10) * 3 // 2
            bounds = self._popup_bounds(anchor, inline=inline)
            if not inline:
                top = anchor.mapToGlobal(QPoint())
                below = top.y() + anchor.height()
        height_limit = max(1, min(height_limit, bounds.height()))
        width_limit = max(1, bounds.width() - (7 if boss else 0))
        if boss:
            bar = _scrollbar_width(panel)
        width = min(size.width() + (bar if size.height() > height_limit else 0), width_limit)
        height = min(size.height() + (bar if size.width() > width else 0), height_limit)
        if boss:
            fitted = _fit_boss_contents(panel, contents, width, height_limit)
            width, height = fitted.width(), fitted.height()
        panel.setFixedSize(width, height)
        x = max(bounds.left(), min(top.x(), bounds.right() + 1 - width))
        y = top.y() if boss else below if below + height <= bounds.bottom() + 1 else top.y() - height
        y = max(bounds.top(), min(y, bounds.bottom() + 1 - height))
        if boss:
            popup = _BossPopup(self, panel, inline=inline)
            popup.resize(panel.size())
        else:
            popup = panel
            if not inline:
                position = self.mapToGlobal(QPoint(x, y))
                x, y = position.x(), position.y()
        self._popup = popup
        QApplication.instance().installEventFilter(self)
        popup.move(x, y)
        popup.show()
        if inline:
            popup.raise_()

    def _popup_choice(self, callback: Callable[[], None]) -> None:
        self.close_popup()
        callback()

    def eventFilter(self, watched, event) -> bool:
        popup = self._popup
        if isinstance(popup, (QScrollArea, _BossPopup)):
            if event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
                position = popup.mapFromGlobal(event.globalPosition().toPoint())
                inside = popup.rect().contains(position) and (
                    popup.mask().isEmpty() or popup.mask().contains(position)
                )
                in_popup = watched is popup or popup.isAncestorOf(watched)
                if not (inside and in_popup):
                    self.close_popup()
                    return in_popup or watched is self or self.isAncestorOf(watched)
            if watched is popup and event.type() == QEvent.Type.Hide:
                self._forget_popup()
        if watched is self._popup and event.type() == QEvent.Type.Hide:
            self._clear_popup_hover()
        return super().eventFilter(watched, event)

    def _clear_popup_hover(self) -> None:
        anchor = self._popup_anchor
        if isinstance(anchor, _DiamondButton):
            anchor.clear_hover_visual()
        if isinstance(anchor, QComboBox):
            anchor.hidePopup()
        elif isinstance(anchor, QPushButton):
            anchor.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
            anchor.setDown(False)
            anchor.style().unpolish(anchor)
            anchor.style().polish(anchor)
            anchor.update()
        self._popup_anchor = None

    def _forget_popup(self) -> QWidget | None:
        if isinstance(self._popup, (QScrollArea, _BossPopup)):
            QApplication.instance().removeEventFilter(self)
        self._clear_popup_hover()
        popup, self._popup = self._popup, None
        if popup is not None:
            popup.deleteLater()
        return popup

    def close_popup(self) -> None:
        popup = self._forget_popup()
        if popup is not None:
            popup.close()

    # Rendering and geometry --------------------------------------------------------------------

    def _display_choice(self, pos: Position | NamedPoint) -> PoiChoice | None:
        return self.inferred_choices.get(pos, self.explicit_choices.get(pos))

    def _refresh_buttons(self) -> None:
        self.visible_pois_button.setEnabled(
            self.earth_shifting is not None
            and self._recognizing_pos is None
            and not self._recognizing_visible_pois
        )
        if self.catalog is None:
            return
        for pos, button in self.position_buttons.items():
            visible = pos in self._visible_positions
            button.setVisible(visible)
            badge = self.badge_buttons[pos]
            if not visible:
                badge.hide()
                continue
            recognizing = pos == self._recognizing_pos
            choice = self._display_choice(pos)
            button.setEnabled(not recognizing)
            button.setIcon(QIcon())
            text = "+" if choice is None else "∅" if choice.base == EMPTY else ""
            button.setText("…" if recognizing else text)
            button.setStyleSheet(_choice_style(choice is None))
            if choice is not None and choice.base != EMPTY:
                button.setIcon(QIcon(_pil_pixmap(self.catalog.base_image(choice.base))))
                button.setIconSize(button.size() - QSize(4, 4))

            show_badge = False
            if choice is not None and choice.base != EMPTY and self.earth_shifting is not None:
                options = self.catalog.subicon_options(
                    self.earth_shifting, self.nightlord, self.explicit_choices, pos, choice.base
                )
                show_badge = any(subicon is not None for subicon in options)
            badge.setVisible(show_badge)
            if show_badge:
                badge.setIcon(QIcon())
                badge.setText("+")
                badge.setStyleSheet(_choice_style(choice.subicon is UNSET))
                if choice.subicon is None:
                    badge.setText("")
                elif choice.subicon is not UNSET:
                    badge.setText("")
                    badge.setIcon(QIcon(_pil_pixmap(self.catalog.subicon_image(choice.subicon))))
                    badge.setIconSize(badge.size() - QSize(2, 2))
                badge.raise_()
        for point, button in self.named_buttons.items():
            button.setVisible(point in self._visible_positions)
            choice = self._display_choice(point)
            button.setText("+" if choice is None else "✓")
            button.setStyleSheet(_choice_style(choice is None))
            if isinstance(button, _DiamondButton):
                button.unset = choice is None
                button.update()
            name = ""
            if choice and choice.base:
                if self.catalog.is_boss_wildcard(choice.base):
                    name = self.catalog.named_option_label(
                        point, choice.base, wildcard_tag=self._tr("manual_filter.boss_wildcard")
                    )
                else:
                    name = self.catalog.info.get_name(choice.base)
            button.setToolTip(name or "")
            button.raise_()
        self.visible_pois_button.raise_()
        self.status_label.raise_()
        self.filter_hint.raise_()
        self.apply_button.raise_()

    def _apply_control_size(self) -> None:
        scale = max(0.1, self.width() / 750)
        height = max(1, round(35 * scale))
        font = self.font()
        font.setPixelSize(max(1, round(16 * scale)))
        for label in self.findChildren(QLabel):
            label.setFont(font)
        self.apply_button.setFont(font)
        self.visible_pois_button.setFont(font)
        self.visible_pois_button.setFixedHeight(height)
        for combo in (self.earth_shifting_combo, self.nightlord_combo):
            combo.setFont(font)
            content_width = max(
                (combo.fontMetrics().horizontalAdvance(combo.itemText(i)) for i in range(combo.count())),
                default=0,
            )
            combo.setFixedSize(max(round(216 * scale), content_width + round(58 * scale)), height)
        self.map_id_combo.setFont(font)
        self.map_id_combo.setFixedSize(
            max(
                round(120 * scale),
                self.map_id_combo.fontMetrics().horizontalAdvance(self.map_id_combo.placeholderText())
                + round(40 * scale),
            ),
            height,
        )
        self._layout_position_buttons()
        self._layout_status()

    def _layout_position_buttons(self) -> None:
        scale = max(0.1, self.width() / 750)
        diameter = max(9, round(38 * scale))
        badge_size = max(7, round(18 * scale))
        badge_offset = max(1, round(3 * scale))
        for pos, button in self.position_buttons.items():
            x, y = round(pos[0] * scale), round(pos[1] * scale)
            button.setGeometry(x - diameter // 2, y - diameter // 2, diameter, diameter)
            badge = self.badge_buttons[pos]
            badge.setGeometry(
                x + diameter // 2 - badge_size + badge_offset,
                y + diameter // 2 - badge_size + badge_offset,
                badge_size,
                badge_size,
            )

        for point, button in self.named_buttons.items():
            size = max(1, round(diameter * (1.0 if point.kind == "boss" else 1.2)))
            x, y = (round(value * scale) for value in point.pos)
            left = x - size // 2
            if point.kind == "castle":
                left -= round(size / 2)
            button.setGeometry(left, y - size // 2, size, size)
            if point.kind == "boss":
                button.setMask(
                    QRegion(
                        QPolygon(
                            [
                                QPoint(size // 2, 0),
                                QPoint(size - 1, size // 2),
                                QPoint(size // 2, size - 1),
                                QPoint(0, size // 2),
                            ]
                        )
                    )
                )

        # The rooftop/basement points share the castle's neighborhood. Stack
        # their controls against the relocated castle instead of the map labels.
        for point, castle in self.named_buttons.items():
            if point.kind != "castle":
                continue
            rect = castle.geometry()
            for pos, above in (((328, 409), True), ((355, 409), False)):
                boss = self.named_buttons.get(NamedPoint("boss", pos))
                if boss is None:
                    continue
                boss.move(
                    rect.x() + (rect.width() - boss.width()) // 2,
                    rect.y() - boss.height() if above else rect.y() + rect.height(),
                )

    def _layout_status(self) -> None:
        self.status_label.adjustSize()
        scale = max(0.1, self.width() / 750)
        margin = max(4, round(8 * scale))
        x = max(0, self.width() - self.status_label.width() - margin)
        y = max(0, self.height() - self.status_label.height() - margin)
        self.status_label.move(x, y)
        self.filter_hint.setWordWrap(False)
        hint_size = self.filter_hint.sizeHint()
        hint_width = min(hint_size.width(), max(1, self.width() - 2 * margin))
        wrap_hint = hint_width < hint_size.width()
        self.filter_hint.setWordWrap(wrap_hint)
        hint_height = self.filter_hint.heightForWidth(hint_width) if wrap_hint else hint_size.height()
        self.filter_hint.setGeometry(
            self.width() - margin - hint_width, max(0, y - hint_height - 2), hint_width, hint_height
        )
        self.apply_button.adjustSize()
        self.apply_button.setFixedHeight(self.status_label.height())
        self.apply_button.move(
            max(0, x - self.apply_button.width() - round(6 * scale)),
            y,
        )

    def _on_earth_shifting_changed(self, index: int) -> None:
        earth_shifting = self.earth_shifting_combo.itemData(index)
        if earth_shifting == self.earth_shifting:
            return
        self.earth_shifting = earth_shifting
        self.clear_status()
        self.earthShiftingChanged.emit(earth_shifting)

    def _on_nightlord_changed(self, index: int) -> None:
        nightlord = self.nightlord_combo.itemData(index)
        if nightlord == self.nightlord:
            return
        self.nightlord = nightlord
        self.clear_status()
        self.nightlordChanged.emit(nightlord)

    def set_map_region(self, rect: QRect) -> None:
        """Match the calibrated map region's device-pixel coordinates."""
        screen = next(
            (
                candidate
                for candidate in QGuiApplication.screens()
                if 0
                <= (rect.x() - candidate.geometry().x()) / candidate.devicePixelRatio()
                < candidate.geometry().width()
                and 0
                <= (rect.y() - candidate.geometry().y()) / candidate.devicePixelRatio()
                < candidate.geometry().height()
            ),
            QGuiApplication.primaryScreen(),
        )
        ratio = screen.devicePixelRatio() if screen is not None else 1.0
        size = QSize(max(1, int(rect.width() / ratio)), max(1, int(rect.height() / ratio)))
        if isinstance(self._popup, (QScrollArea, _BossPopup)) and size != self.base_size:
            self.close_popup()
        origin = screen.geometry().topLeft() if screen is not None else QPoint()
        self.set_base_size(size)
        self._apply_control_size()
        self._move_to(
            QPoint(
                origin.x() + int((rect.x() - origin.x()) / ratio),
                origin.y() + int((rect.y() - origin.y()) / ratio),
            )
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        """Keep the full-window background transparent in every presentation mode."""

    def dispose(self) -> None:
        self.close_popup()
        super().dispose()


def _pil_pixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    return QPixmap.fromImage(QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888).copy())


def _choice_style(unset: bool) -> str:
    background = "rgba(255, 255, 255, 80)" if unset else "rgba(100, 100, 100, 85)"
    color = "black" if unset else "white"
    return (
        f"QPushButton {{ background: {background}; color: {color}; border: 1px solid rgba(0,0,0,210);"
        " border-radius: 0; font-weight: bold; padding: 0; }"
        "QPushButton:hover { border: 2px solid white; }"
        "QPushButton:disabled { color: white; background: rgba(90,90,90,95); }"
    )

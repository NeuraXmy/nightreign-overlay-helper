"""Process selection controls shared by screenshot and audio capture settings."""

from __future__ import annotations

import sys
from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidgetItem
from qfluentwidgets import BodyLabel, FluentIcon, ListWidget, MessageBoxBase, PushButton, SubtitleLabel

from nightreign_overlay.core.config import ConfigItem
from nightreign_overlay.platforms.windows_processes import list_window_processes as list_windows_win32
from nightreign_overlay.ui.components.setting_cards import _ConfigCard

Tr = Callable[..., str]


class ProcessSettingCard(_ConfigCard):
    def __init__(
        self,
        item: ConfigItem[str],
        tr: Tr,
        content: str | None = None,
        *,
        resolve_hosted_apps: bool = False,
    ) -> None:
        super().__init__(item, FluentIcon.APPLICATION, tr("settings.process.title"), content, None)
        self._tr = tr
        self._resolve_hosted_apps = resolve_hosted_apps
        self.button = PushButton(self)
        self.button.clicked.connect(self._pick_process)
        self._addControl(self.button)
        self._refresh(item.value)
        item.valueChanged.connect(self._refresh)

    def _refresh(self, process: str) -> None:
        text = (
            self._tr("settings.process.current", process=process)
            if process
            else self._tr("settings.process.auto")
        )
        self.button.setText(text)

    def _pick_process(self) -> None:
        dialog = ProcessPickerDialog(
            self.window(),
            current=self.item.value,
            tr=self._tr,
            resolve_hosted_apps=self._resolve_hosted_apps,
        )
        if dialog.exec():
            self.item.set(dialog.selected_process())


class ProcessPickerDialog(MessageBoxBase):
    """List windows with their owning process; the empty value means auto-detect."""

    def __init__(
        self, parent=None, current: str = "", tr: Tr = lambda key: key, *, resolve_hosted_apps: bool = False
    ) -> None:
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(tr("settings.process.dialog_title"), self)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(BodyLabel(tr("settings.process.dialog_hint")))

        self.listWidget = ListWidget(self)
        self.listWidget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.listWidget.setTextElideMode(Qt.TextElideMode.ElideRight)
        auto = tr("settings.process.auto")
        self._add_row(auto, "", selected=not current)
        if sys.platform == "win32":
            entries = list_windows_win32(resolve_hosted_apps=resolve_hosted_apps)
        elif sys.platform == "darwin":
            from nightreign_overlay.platforms.macos_processes import list_window_processes

            entries = list_window_processes()
        else:
            entries = []
        for title, image in entries:
            if image:
                self._add_row(f"{title}    [{image}]", image, selected=image.casefold() == current.casefold())
        if current and self.listWidget.currentItem() is None:
            self._add_row(current, current, selected=True)
        self.listWidget.itemDoubleClicked.connect(lambda _item: self.accept())
        self.viewLayout.addWidget(self.listWidget, 1)

        self.yesButton.setText(tr("settings.process.confirm"))
        self.cancelButton.setText(tr("settings.process.cancel"))
        self.widget.setMinimumSize(520, 420)

    def _add_row(self, label: str, process: str, selected: bool = False) -> None:
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, process)
        self.listWidget.addItem(item)
        if selected:
            self.listWidget.setCurrentItem(item)

    def selected_process(self) -> str:
        """Process image name pinned as the capture target; empty string means auto-detect."""
        item = self.listWidget.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

"""Lightweight Qt model for large map ID lists."""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import QAbstractListModel, QModelIndex, Qt


class MapIdListModel(QAbstractListModel):
    """Expose map IDs without allocating one Qt item object per ID."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._ids: tuple[int, ...] = ()

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        parent = parent or QModelIndex()
        return 0 if parent.isValid() else len(self._ids)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._ids):
            return None
        map_id = self._ids[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(map_id)
        if role == Qt.ItemDataRole.UserRole:
            return map_id
        return None

    def set_ids(self, map_ids: Sequence[int]) -> None:
        ids = tuple(sorted(map_ids))
        if ids == self._ids:
            return
        self.beginResetModel()
        self._ids = ids
        self.endResetModel()


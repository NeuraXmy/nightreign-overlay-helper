"""Hold diagnostic alerts while the main window is hidden."""

from time import monotonic

from PyQt6.QtCore import Qt
from qfluentwidgets import InfoBar, InfoBarPosition

from nightreign_overlay.core.i18n import tr
from nightreign_overlay.core.notifications import DiagnosticNotice


class DiagnosticNotices:
    def __init__(self, window, *, clock=monotonic):
        self._window = window
        self._clock = clock
        self._pending: dict[DiagnosticNotice, DiagnosticNotice] = {}
        self._active: set[DiagnosticNotice] = set()
        self._last_shown: dict[DiagnosticNotice, float] = {}
        self._stopped = False

    def add(self, notice: DiagnosticNotice) -> None:
        if self._stopped or not notice.is_current() or notice in self._active:
            return
        last_shown = self._last_shown.get(notice)
        if last_shown is not None and self._clock() - last_shown < 30:
            return
        if self._window.is_present:
            self._show([notice], delayed=False)
        else:
            previous = self._pending.get(notice)
            if previous is None or not previous.is_current():
                self._pending[notice] = notice

    def show_pending(self, present: bool) -> None:
        if not present or not self._window.is_present or self._stopped or not self._pending:
            return
        notices = [notice for notice in self._pending.values() if notice.is_current()]
        self._pending.clear()
        if notices:
            self._show(notices, delayed=True)

    def stop(self) -> None:
        self._stopped = True
        self._pending.clear()

    def _show(self, notices: list[DiagnosticNotice], *, delayed: bool) -> None:
        lines = []
        for notice in notices:
            label = notice.title + " · " if len(notices) > 1 else ""
            age = self._age(notice.occurred_at) + " · " if delayed else ""
            lines.append(age + label + notice.content)
        bar = InfoBar.error(
            title=notices[0].title if len(notices) == 1 else tr("diagnostics.title"),
            content="\n".join(lines),
            orient=Qt.Orientation.Vertical,
            position=InfoBarPosition.TOP_RIGHT,
            duration=-1 if delayed or any(notice.persistent for notice in notices) else 8000,
            parent=self._window,
        )
        self._active.update(notices)
        now = self._clock()
        self._last_shown = {notice: shown for notice, shown in self._last_shown.items() if now - shown < 30}
        self._last_shown.update(dict.fromkeys(notices, now))
        bar.closedSignal.connect(lambda: self._active.difference_update(notices))
        for notice in notices:
            if notice.on_shown is not None:
                notice.on_shown()

    def _age(self, occurred_at: float) -> str:
        minutes = int(max(0, self._clock() - occurred_at)) // 60
        if minutes >= 1440:
            return tr("diagnostics.days_ago", count=minutes // 1440)
        if minutes >= 60:
            return tr("diagnostics.hours_ago", count=minutes // 60)
        if minutes:
            return tr("diagnostics.minutes_ago", count=minutes)
        return tr("diagnostics.just_now")

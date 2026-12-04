"""Bounded anonymous public-profile queries; no API key or Steam login required."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from nightreign_overlay.core.steam import public_profile_url, valid_steam_id
from nightreign_overlay.core.steam_public_browser import MAX_PAGE_BYTES, BrowserPage, installed_browser

from .models import P2PPeer
from .public_playtime import parse_public_playtime

logger = logging.getLogger(__name__)
TRANSIENT_ERRORS = {
    QNetworkReply.NetworkError.RemoteHostClosedError,
    QNetworkReply.NetworkError.TimeoutError,
    QNetworkReply.NetworkError.OperationCanceledError,
    QNetworkReply.NetworkError.TemporaryNetworkFailureError,
}


@dataclass(frozen=True)
class PlaytimeResult:
    state: str
    minutes: int | None = None


class PlaytimeService(QObject):
    resultsChanged = pyqtSignal(object)
    requestFailed = pyqtSignal()

    def __init__(self, parent: QObject | None = None, *, clock=time.monotonic) -> None:
        super().__init__(parent)
        self.clock = clock
        self.enabled = False
        self._peers: set[str] = set()
        self.results: dict[str, PlaytimeResult] = {}
        self._cache: dict[str, tuple[float, PlaytimeResult]] = {}
        self._pending: dict[str, QNetworkReply] = {}
        self._network = QNetworkAccessManager(self)
        self._browser = installed_browser()
        self._waiting: dict[str, str] = {}
        self._browser_job: BrowserPage | None = None
        self._browser_target = ""
        self.timer = QTimer(self)
        self.timer.setInterval(30_000)
        self.timer.timeout.connect(self._query)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if enabled:
            self.timer.start()
            self._query()
        else:
            self.stop()

    def stop(self) -> None:
        self.enabled = False
        self.timer.stop()
        self._waiting.clear()
        self._cancel_browser()
        pending, self._pending = self._pending, {}
        for reply in pending.values():
            reply.abort()
        self.results.clear()
        self.resultsChanged.emit({})

    def set_peers(self, peers: list[P2PPeer]) -> None:
        self._peers = {peer.steam_id for peer in peers if valid_steam_id(peer.steam_id)}
        for target in self._waiting.keys() - self._peers:
            del self._waiting[target]
        if self._browser_target not in self._peers:
            self._cancel_browser()
        for target in set(self._pending) - self._peers:
            self._pending.pop(target).abort()
        self.results = {key: value for key, value in self.results.items() if key in self._peers}
        self.resultsChanged.emit(dict(self.results))
        self._query()

    def _query(self) -> None:
        if not self.enabled:
            return
        if self._waiting and not self._browser_job and self._browser:
            browser_target = next(iter(self._waiting))
            original_error = self._waiting.pop(browser_target)
            job = self._browser_job = BrowserPage(self)
            self._browser_target = browser_target

            def finished(data: bytes, reason: str) -> None:
                active = self._browser_target == browser_target
                self._browser_job = None
                self._browser_target = ""
                if active:
                    self._record(browser_target, data, reason, transient=bool(reason))
                    logger.info(
                        "Steam playtime browser fallback: direct_error=%s state=%s",
                        original_error,
                        self.results[browser_target].state,
                    )
                self._query()

            job.finished.connect(finished)
            job.start(self._browser, browser_target)
        now = self.clock()
        for target in sorted(self._peers):
            if target in self._pending or target in self._waiting or target == self._browser_target:
                continue
            cached = self._cache.get(target)
            if cached and now < cached[0]:
                self.results[target] = cached[1]
            elif len(self._pending) + len(self._waiting) + bool(self._browser_job) < 2:
                self._start(target)
        self.resultsChanged.emit(dict(self.results))

    def _cancel_browser(self) -> None:
        if self._browser_job and self._browser_target:
            self._browser_target = ""
            self._browser_job.abort()

    def _record(self, target: str, data: bytes, reason: str, *, transient: bool = False) -> None:
        minutes = None
        if not reason:
            try:
                minutes = parse_public_playtime(data)
                reason = "no_matching_playtime"
            except (ValueError, UnicodeError):
                reason = "invalid_page"
        previous = self._cache.get(target)
        if minutes is None:
            result = PlaytimeResult("unavailable")
            ttl = 30 if transient and (not previous or previous[1].state == "available") else 300
            logger.info("Steam playtime unavailable: reason=%s retry_after=%ds", reason, ttl)
            if ttl == 30:
                self.requestFailed.emit()
        else:
            result = PlaytimeResult("available", minutes)
            ttl = 600
        self._cache[target] = (self.clock() + ttl, result)
        while len(self._cache) > 64:
            del self._cache[next(iter(self._cache))]
        self.results[target] = result

    def _start(self, target: str) -> None:
        request = QNetworkRequest(QUrl(public_profile_url(target) or ""))
        request.setTransferTimeout(10_000)
        request.setRawHeader(b"Accept-Language", b"en-US,en;q=0.8")
        request.setRawHeader(b"User-Agent", b"NightreignOverlayHelper/1.0")
        request.setAttribute(
            QNetworkRequest.Attribute.CookieLoadControlAttribute, QNetworkRequest.LoadControl.Manual
        )
        request.setAttribute(
            QNetworkRequest.Attribute.CookieSaveControlAttribute, QNetworkRequest.LoadControl.Manual
        )
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy,
        )
        reply = self._network.get(request)
        self._pending[target] = reply
        self.results[target] = PlaytimeResult("loading")
        data = bytearray()
        oversized = False
        deadline = QTimer(reply)
        deadline.setSingleShot(True)
        deadline.timeout.connect(reply.abort)

        def read() -> None:
            nonlocal oversized
            if oversized:
                return
            # PyQt can return None at EOF, including the final finished callback
            # after readyRead already consumed the entire response.
            chunk = reply.read(MAX_PAGE_BYTES + 1 - len(data))
            if chunk:
                data.extend(bytes(chunk))
            if len(data) > MAX_PAGE_BYTES:
                oversized = True
                reply.abort()

        def finish() -> None:
            deadline.stop()
            read()
            active = self._pending.get(target) is reply
            if active:
                del self._pending[target]
                error = reply.error()
                if oversized:
                    self._record(target, b"", "page_too_large")
                elif error in TRANSIENT_ERRORS and self._browser:
                    self._waiting[target] = error.name
                else:
                    self._record(
                        target,
                        bytes(data),
                        "" if error == QNetworkReply.NetworkError.NoError else error.name,
                        transient=error in TRANSIENT_ERRORS,
                    )
                self._query()
            reply.deleteLater()

        reply.readyRead.connect(read)
        reply.finished.connect(finish)
        deadline.start(10_000)

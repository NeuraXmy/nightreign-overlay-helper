"""Shared capture on a dedicated thread: the MaaWin32Screencap DLL with selectable method masks.

Threading model (the GUI thread never touches a backend, the capture thread never touches plugin state):

* GUI thread — :class:`CapturePlugin`: stream leases, timer, foreground gating, config snapshots, request
  bookkeeping, ``latest_frame`` and publishing :class:`FrameCaptured`.
* Capture thread — :class:`_CaptureWorker`: creates, uses and closes the DLL backend (bound to the thread
  that created it) and detaches each image into an immutable frame.

The two sides only talk through queued signals carrying plain values or immutable frames. Every request
carries the plugin's ``generation``; results from an older generation are discarded when the backend
settings change or capture stops.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QPoint, QRect, Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication, QWidget
from qfluentwidgets import FluentIcon, InfoBar, InfoBarPosition

from nightreign_overlay.core.game_window import ForegroundPolicy
from nightreign_overlay.core.i18n import tr as core_tr
from nightreign_overlay.core.notifications import DiagnosticNotice
from nightreign_overlay.core.screens import capture_origin
from nightreign_overlay.platforms import PlatformBackend
from nightreign_overlay.plugin import Plugin, PluginKind, PluginManifest, SettingsScope
from nightreign_overlay.plugins.capture.api import CaptureApi, CaptureSetupApi, FrameCaptured
from nightreign_overlay.plugins.capture.config import CaptureConfig
from nightreign_overlay.plugins.input.api import HotkeyApi, HotkeyBinding
from nightreign_overlay.plugins.region.api import RegionApi, RegionStatus
from nightreign_overlay.ui.components import (
    ConfigChoiceCard,
    ConfigRangeCard,
    ConfigSwitchCard,
    HotkeySettingCard,
    SettingSection,
    SettingsPanel,
)
from nightreign_overlay.ui.components.process_picker import ProcessSettingCard

if TYPE_CHECKING:
    from nightreign_overlay.plugins.capture.win32 import Manager

FrameCallback = Callable[[FrameCaptured | None], None]


_GAME_WINDOW_REGION = "capture.game_window"
_CALIBRATE_GAME_WINDOW = "capture.calibrate_game_window"
_GAME_WINDOW_COLOR = "#686435"
_GAME_WINDOW_ASPECT = 16 / 9
_GAME_WINDOW_ASPECT_TOLERANCE = 0.05
#: How long deactivation waits for an in-flight grab before abandoning the capture thread.
_STOP_TIMEOUT_MS = 3000
#: Threads that did not stop in time; kept referenced so Qt never destroys a running QThread.
_abandoned: list[tuple[QThread, QObject]] = []


def _crop_game_window_16_9(rect: QRect) -> QRect | None:
    """Accept a near-16:9 selection and center-crop it to an exact 16:9 game area."""
    if rect.isEmpty():
        return None
    ratio = rect.width() / rect.height()
    if abs(ratio / _GAME_WINDOW_ASPECT - 1) > _GAME_WINDOW_ASPECT_TOLERANCE:
        return None
    if ratio > _GAME_WINDOW_ASPECT:
        width = round(rect.height() * _GAME_WINDOW_ASPECT)
        return QRect(rect.x() + (rect.width() - width) // 2, rect.y(), width, rect.height())
    height = round(rect.width() / _GAME_WINDOW_ASPECT)
    return QRect(rect.x(), rect.y() + (rect.height() - height) // 2, rect.width(), height)


class _CaptureService(CaptureApi):
    def __init__(self, plugin: CapturePlugin) -> None:
        self._plugin = plugin

    def latest_frame(self) -> FrameCaptured | None:
        return self._plugin.latest_frame

    def request_frame(self, callback: FrameCallback) -> None:
        self._plugin.request_frame(callback)

    def collection_enabled(self) -> bool:
        return self._plugin.config.collection_enabled.value

    def acquire_stream(self, owner: str) -> None:
        self._plugin.acquire_stream(owner)

    def release_stream(self, owner: str) -> None:
        self._plugin.release_stream(owner)

    def hdr_enabled(self) -> bool:
        return self._plugin.config.hdr_processing.value

    def game_client_rect(self) -> QRect | None:
        return self._plugin.game_client_rect()

    def capture_status(self) -> str:
        return self._plugin.capture_status

    def capture_method(self) -> str | None:
        return self._plugin.capture_method


class CapturePlugin(Plugin):
    statusChanged = pyqtSignal(str)
    manifest = PluginManifest(
        id="capture",
        kind=PluginKind.INFRASTRUCTURE,
        icon="CAMERA",
        settings_scope=SettingsScope.GENERAL,
        order=0,
        requires=("input", "region"),
    )

    # GUI thread -> capture thread: (request id, generation, mode, process, hdr, allow foreground activation).
    _grab_requested = pyqtSignal(int, int, str, str, bool, bool)
    # GUI thread -> capture thread: release the current backend.
    _close_requested = pyqtSignal()

    def on_load(self) -> None:
        self.config = self.ctx.config(CaptureConfig)
        self._collection_paused = Event()
        self._collection_generation = 0
        if not self.config.collection_enabled.value:
            self._collection_paused.set()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._capture_stream_tick)
        self.config.interval_ms.valueChanged.connect(self._timer.setInterval)
        self.config.hdr_processing.valueChanged.connect(
            lambda value: self.ctx.log.info("HDR image processing enabled: %s", value)
        )
        self._latest_frame: FrameCaptured | None = None
        self.config.mode.valueChanged.connect(self._on_capture_settings_changed)
        self.config.process.valueChanged.connect(self._on_capture_settings_changed)
        self.config.allow_foreground_activation.valueChanged.connect(self._on_capture_settings_changed)
        self._stream_owners: dict[str, int] = {}
        # All of the following are GUI-thread state only.
        self._thread: QThread | None = None
        self._worker: _CaptureWorker | None = None
        self._generation = 0
        self._last_request = 0
        # The stream keeps at most one grab in flight; ticks arriving meanwhile are dropped.
        self._stream_request: int | None = None
        self._callbacks: dict[int, FrameCallback] = {}
        self._game_window = None
        self._capture_status = "inactive"
        self._permission_denied = False
        self._permission_checked_at = float("-inf")
        self._capture_method: str | None = None
        self._capture_testing = False
        from nightreign_overlay.plugins.capture.detection import CaptureSetupController

        self._setup = CaptureSetupController(
            self.config, self.ctx.root_dir, self.ctx.tr, self._set_capture_testing, self
        )
        self.ctx.provide(CaptureSetupApi, self._setup)
        self.config.collection_enabled.valueChanged.connect(self._on_collection_enabled)

    @property
    def capture_status(self) -> str:
        return self._capture_status

    def _set_capture_status(self, status: str, method: str | None = None) -> None:
        changed = self._capture_status != status or self._capture_method != method
        self._capture_method = method if status == "running" else None
        if changed:
            self._capture_status = status
            self.statusChanged.emit(status)

    @property
    def capture_method(self) -> str | None:
        return self._capture_method

    @property
    def latest_frame(self) -> FrameCaptured | None:
        return self._latest_frame

    def on_activate(self) -> None:
        if self.ctx.services.get(CaptureSetupApi) is None:
            self.ctx.provide(CaptureSetupApi, self._setup)
        self.ctx.provide(CaptureApi, _CaptureService(self))
        self.ctx.on_cleanup(self._stop_stream)
        hotkeys = self.ctx.services.get(HotkeyApi)
        if hotkeys is not None:
            hotkeys.register(_CALIBRATE_GAME_WINDOW, HotkeyBinding(None), self._calibrate_game_window)
            self.ctx.on_cleanup(lambda: hotkeys.unregister(_CALIBRATE_GAME_WINDOW))

    def on_deactivate(self) -> None:
        self._setup.shutdown()
        self._stop_stream()
        self._stop_worker()
        self._game_window = None

    def game_client_rect(self) -> QRect | None:
        regions = self.ctx.services.get(RegionApi)
        manual = regions.manual_region(_GAME_WINDOW_REGION) if regions is not None else None
        if manual is not None:
            return manual
        if sys.platform != "win32":
            return None
        if self._game_window is None:
            from nightreign_overlay.plugins.capture.win32 import GameClientLocator

            self._game_window = GameClientLocator()
        geometry = self._game_window.geometry()
        return QRect(*geometry) if geometry is not None else None

    def _calibrate_game_window(self) -> None:
        regions = self.ctx.services.require(RegionApi)
        selected = regions.request_region(
            _GAME_WINDOW_REGION,
            self.ctx.tr("settings.game_window.annotate"),
            _GAME_WINDOW_COLOR,
        )
        if selected is None:
            return
        normalized = _crop_game_window_16_9(selected)
        if normalized is None:
            regions.clear_region(_GAME_WINDOW_REGION)
            InfoBar.error(
                self.ctx.tr("settings.game_window.failed_title"),
                self.ctx.tr("settings.game_window.failed_content"),
                position=InfoBarPosition.TOP,
                parent=QApplication.activeWindow(),
            )
            return
        regions.save_region(_GAME_WINDOW_REGION, normalized)

    def _on_capture_settings_changed(self, _value: object = None) -> None:
        self._invalidate()
        if self._worker is not None:
            self._close_requested.emit()
        if self._stream_owners and self.config.collection_enabled.value:
            self._set_capture_status(
                "waiting" if self.config.mode.value != "mss" else "running",
                "mss" if self.config.mode.value == "mss" else None,
            )
        self.ctx.log.info(
            "Capture settings changed: mode=%s, process=%s, allow_foreground_activation=%s",
            self.config.mode.value,
            self.config.process.value or "(auto detect)",
            self.config.allow_foreground_activation.value,
        )

    def _on_collection_enabled(self, enabled: bool) -> None:
        self._collection_generation += 1
        if enabled:
            self._collection_paused.clear()
            if self._stream_owners:
                self._start_stream()
            return
        self._collection_paused.set()
        self._timer.stop()
        self._invalidate()
        if self._worker is not None:
            self._close_requested.emit()
        for request_id in tuple(self._callbacks):
            QTimer.singleShot(0, lambda request_id=request_id: self._resolve(request_id, None))
        self._set_capture_status("inactive")

    def _set_capture_testing(self, active: bool) -> None:
        if self._capture_testing == active:
            return
        self._capture_testing = active
        self._invalidate()
        if self._worker is not None:
            self._close_requested.emit()

    def _invalidate(self) -> None:
        """Make every in-flight grab stale; their callbacks receive ``None``."""
        self._generation += 1
        self._stream_request = None
        self._latest_frame = None

    # -- stream ---------------------------------------------------------------------------------

    def acquire_stream(self, owner: str) -> None:
        if not owner:
            raise ValueError("a capture stream owner must not be empty")
        was_idle = not self._stream_owners
        self._stream_owners[owner] = self._stream_owners.get(owner, 0) + 1
        if was_idle and self.config.collection_enabled.value:
            self._start_stream()

    def _start_stream(self) -> None:
        self._set_capture_status(
            "waiting" if self.config.mode.value != "mss" else "running",
            "mss" if self.config.mode.value == "mss" else None,
        )
        self._timer.start(self.config.interval_ms.value)
        # Queue the initial frame so callers can subscribe before it is published.
        QTimer.singleShot(0, self._capture_stream_tick)

    def release_stream(self, owner: str) -> None:
        count = self._stream_owners.get(owner)
        if count is None:
            self.ctx.log.warning("Capture stream released by unknown owner %r", owner)
            return
        if count == 1:
            del self._stream_owners[owner]
        else:
            self._stream_owners[owner] = count - 1
        if not self._stream_owners:
            self._timer.stop()
            self._set_capture_status("inactive")

    def _capture_stream_tick(self) -> None:
        if self._stream_owners and self._stream_request is None:
            self._stream_request = self._request(None)

    def _stop_stream(self) -> None:
        self._timer.stop()
        self._stream_owners.clear()
        self._set_capture_status("inactive")

    # -- requests -------------------------------------------------------------------------------

    def request_frame(self, callback: FrameCallback) -> None:
        self._request(callback)

    def _request(self, callback: FrameCallback | None) -> int | None:
        """Queue one grab on the capture thread; returns its id, or ``None`` when detection is not allowed."""
        self._last_request += 1
        request_id = self._last_request
        if callback is not None:
            self._callbacks[request_id] = callback
        # Legacy "仅在游戏时显示和检测": no detection while the game is in the background.
        if (
            not self.config.collection_enabled.value
            or self._capture_testing
            or not self.ctx.services.require(ForegroundPolicy).detection_allowed
        ):
            if callback is not None:
                QTimer.singleShot(0, lambda: self._resolve(request_id, None))
            return None
        if sys.platform == "darwin":
            now = time.monotonic()
            if now - self._permission_checked_at >= 2:
                self._permission_checked_at = now
                backend = self.ctx.services.get(PlatformBackend)
                denied = backend is not None and not backend.has_screen_capture_access()
                if denied and not self._permission_denied:
                    self.ctx.log.warning("Capture blocked by screen recording permission")
                    self._notify_capture_failure("capture_permission")
                elif self._permission_denied and not denied:
                    self.ctx.log.info("Screen recording permission restored")
                self._permission_denied = denied
            if self._permission_denied:
                if callback is not None:
                    QTimer.singleShot(0, lambda: self._resolve(request_id, None))
                return None
        self._ensure_worker()
        self._grab_requested.emit(
            request_id,
            self._generation,
            self.config.mode.value,
            self.config.process.value,
            self.config.hdr_processing.value,
            self.config.allow_foreground_activation.value,
        )
        return request_id

    @pyqtSlot(int, int, object)
    def _on_grabbed(self, request_id: int, generation: int, frame: FrameCaptured | None) -> None:
        if request_id == self._stream_request:
            self._stream_request = None
        policy = self.ctx.services.require(ForegroundPolicy)
        if generation != self._generation or not policy.detection_allowed:
            frame = None
        else:
            self._latest_frame = frame
            if frame is not None:
                self.ctx.publish(frame)
        if generation == self._generation and self.config.collection_enabled.value and self._stream_owners:
            if frame is not None:
                self._set_capture_status("running", frame.capture_method)
            elif self.config.mode.value != "mss":
                self._set_capture_status("waiting")
        self._resolve(request_id, frame)

    def _resolve(self, request_id: int, frame: FrameCaptured | None) -> None:
        callback = self._callbacks.pop(request_id, None)
        if callback is None:
            return
        try:
            callback(frame)
        except Exception:
            self.ctx.log.exception("Capture callback %r failed", callback)

    # -- capture thread -------------------------------------------------------------------------

    def _notify_capture_failure(self, key: str) -> None:
        generation = self._collection_generation
        self.ctx.publish(
            DiagnosticNotice(
                core_tr("diagnostics.capture_title"),
                core_tr(f"diagnostics.{key}"),
                is_current=lambda: generation == self._collection_generation,
            )
        )

    @pyqtSlot(int)
    def _on_capture_failed(self, generation: int) -> None:
        if generation == self._generation and self.config.collection_enabled.value:
            self._notify_capture_failure("capture_failed")

    def _ensure_worker(self) -> None:
        if self._worker is not None:
            return
        thread = QThread()
        thread.setObjectName("capture")
        worker = _CaptureWorker(self.ctx.root_dir, self.ctx.log, self._collection_paused)
        worker.moveToThread(thread)
        queued = Qt.ConnectionType.QueuedConnection
        self._grab_requested.connect(worker.grab, queued)
        self._close_requested.connect(worker.close, queued)
        worker.grabbed.connect(self._on_grabbed, queued)
        worker.failed.connect(self._on_capture_failed, queued)
        # ``finished`` is emitted on the capture thread itself, so backends are closed on their own thread.
        thread.finished.connect(worker.close, Qt.ConnectionType.DirectConnection)
        thread.start()
        self._thread, self._worker = thread, worker

    def _stop_worker(self) -> None:
        self._invalidate()
        self._callbacks.clear()
        thread, worker = self._thread, self._worker
        if thread is None or worker is None:
            return
        self._thread = self._worker = None
        self._grab_requested.disconnect(worker.grab)
        self._close_requested.disconnect(worker.close)
        thread.quit()
        if not thread.wait(_STOP_TIMEOUT_MS):
            self.ctx.log.warning("Capture thread did not stop within %d ms; abandoning it", _STOP_TIMEOUT_MS)
            _abandoned.append((thread, worker))

    def create_settings_widget(self, parent: QWidget) -> QWidget:
        panel = SettingsPanel(parent)
        section = SettingSection(self.ctx.tr("settings.title"))
        section.addCard(
            ConfigSwitchCard(
                self.config.collection_enabled, FluentIcon.CAMERA, self.ctx.tr("settings.enabled")
            )
        )
        process_card = ProcessSettingCard(
            self.config.process, self.ctx.tr, self.ctx.tr("settings.process.content")
        )
        mode_card = ConfigChoiceCard(
            self.config.mode,
            [(mode, self.ctx.tr(f"settings.mode.{mode}")) for mode in self.config.mode.option.choices],
            FluentIcon.CAMERA,
            self.ctx.tr("settings.mode.title"),
            self.ctx.tr("settings.mode.content"),
        )
        mode_card.setObjectName("captureModeCard")
        mode_card.hBoxLayout.insertSpacing(mode_card.hBoxLayout.count() - 1, 8)
        mode_card.hBoxLayout.insertWidget(
            mode_card.hBoxLayout.count() - 1, self._setup.create_button(mode_card)
        )
        section.addCards(mode_card)
        if sys.platform == "win32":
            section.addCard(
                ConfigSwitchCard(
                    self.config.allow_foreground_activation,
                    FluentIcon.FIT_PAGE,
                    self.ctx.tr("settings.foreground_activation.title"),
                    self.ctx.tr("settings.foreground_activation.content"),
                )
            )
        section.addCards(
            process_card,
            ConfigRangeCard(
                self.config.interval_ms,
                FluentIcon.SPEED_HIGH,
                self.ctx.tr("settings.interval.title"),
                self.ctx.tr("settings.interval.content"),
                formatter=lambda value: self.ctx.tr("settings.interval.value", milliseconds=value),
            ),
            ConfigSwitchCard(
                self.config.hdr_processing,
                FluentIcon.BRIGHTNESS,
                self.ctx.tr("settings.hdr.title"),
                self.ctx.tr("settings.hdr.content"),
            ),
            HotkeySettingCard(
                self.ctx.services.require(HotkeyApi),
                _CALIBRATE_GAME_WINDOW,
                HotkeyBinding(None),
                FluentIcon.CAMERA,
                self.ctx.tr("settings.game_window.title"),
                self.ctx.tr("settings.game_window.content"),
                actions=[(self.ctx.tr("settings.game_window.button"), self._calibrate_game_window)],
                accessories=[RegionStatus(self.ctx.services, _GAME_WINDOW_REGION, _GAME_WINDOW_COLOR)],
            ),
        )
        panel.addSection(section)
        return panel


class _CaptureWindowUnavailableError(RuntimeError):
    """Expected while the target application is closed or its window is being recreated."""


class _CaptureWorker(QObject):
    """Owns the capture backend. Constructed on the GUI thread; every slot then runs on the capture thread."""

    # Capture thread -> GUI thread: (request id, generation, frame or None).
    grabbed = pyqtSignal(int, int, object)
    failed = pyqtSignal(int)

    def __init__(self, root_dir: Path, log: logging.Logger, paused: Event | None = None) -> None:
        super().__init__()
        self._root_dir = root_dir
        self._log = log
        self._paused = paused
        self._backend: _AutoCapture | _MaaCapture | _MssCapture | None = None
        self._backend_key: tuple[str, str, bool] | None = None
        self._failures = 0
        self._last_failure_log = float("-inf")
        self._failure_logged = False
        self._request_key: tuple[str, str, bool] | None = None
        self._waiting = False
        self._retry_at = 0.0
        self._retry_delay = 1.0

    @pyqtSlot(int, int, str, str, bool, bool)
    def grab(
        self,
        request_id: int,
        generation: int,
        mode: str,
        process: str,
        hdr: bool,
        allow_foreground_activation: bool,
    ) -> None:
        if self._paused is not None and self._paused.is_set():
            self.grabbed.emit(request_id, generation, None)
            return
        frame = None
        key = (mode, process, allow_foreground_activation)
        if self._request_key != key:
            self.close()
            self._request_key = key
        if time.monotonic() < self._retry_at:
            self.grabbed.emit(request_id, generation, None)
            return
        try:
            image = self._grab(mode, process, allow_foreground_activation)
        except _CaptureWindowUnavailableError as error:
            if not self._waiting:
                self._log.debug("Capture is waiting for the target window: %s; retrying with backoff", error)
            self._waiting = True
            self._failures = 0
            self._failure_logged = False
            self._retry_at = time.monotonic() + self._retry_delay
            self._retry_delay = min(self._retry_delay * 2, 2.0)
            self._close_backend()
        except Exception:
            self._failures += 1
            now = time.monotonic()
            if not self._failure_logged and now - self._last_failure_log >= 60:
                self._log.exception(
                    "Capture failed in %s mode (process %s); will retry",
                    mode,
                    process or "(auto detect)",
                )
                self._last_failure_log = now
                self._failure_logged = True
            if self._failures == 3:
                self.failed.emit(generation)
            self._retry_at = now + 1
            self._close_backend()
        else:
            if image is not None and not image.isNull():
                if self._failure_logged:
                    self._log.info("Capture recovered in %s mode after %d failures", mode, self._failures)
                self._failures = 0
                self._failure_logged = False
                self._waiting = False
                self._retry_at = 0.0
                self._retry_delay = 1.0
                # All backends return an owned snapshot. Hand it off without copying the pixels
                # again; producers and consumers must not mutate the image after publication.
                frame = FrameCaptured(image, time.monotonic(), hdr, self._selected_method(mode))
        self.grabbed.emit(request_id, generation, frame)

    def _selected_method(self, mode: str) -> str:
        if mode == "mss":
            return "mss"
        return getattr(self._backend, "selected_method", None) or ""

    def _grab(self, mode: str, process: str, allow_foreground_activation: bool) -> QImage | None:
        """Get a fresh, owned image that remains valid after the next grab or backend close."""
        key = (mode, process, allow_foreground_activation)
        if self._backend_key != key:
            self._close_backend()
        if self._backend is None:
            self._backend = self._open(mode, process, allow_foreground_activation)
            self._backend_key = key
        image = self._backend.grab()
        if image is None and mode != "auto":
            self._close_backend()
        return image

    def _open(
        self, mode: str, process: str, allow_foreground_activation: bool
    ) -> _AutoCapture | _MaaCapture | _MssCapture:
        if mode == "auto":
            backend = _AutoCapture(
                self._root_dir, process, self._log, allow_foreground_activation=allow_foreground_activation
            )
            self._log.info("Capture backend: auto (Maa)")
            return backend
        if mode == "mss":
            self._log.info("Capture backend: mss")
            return _MssCapture()
        if sys.platform != "win32":
            raise RuntimeError("Capture mode requires Windows; choose the mss compatibility mode")
        backend = _MaaCapture(
            self._root_dir, mode, process, allow_foreground_activation=allow_foreground_activation
        )
        backend.connect()
        self._log.info(
            "Capture backend: %s (process %s, method %s)",
            mode,
            process or "(auto detect)",
            backend.selected_method,
        )
        return backend

    @pyqtSlot()
    def close(self) -> None:
        self._close_backend()
        self._request_key = None
        self._waiting = False
        self._retry_at = 0.0
        self._retry_delay = 1.0
        self._failures = 0
        self._failure_logged = False

    def _close_backend(self) -> None:
        backend, self._backend, self._backend_key = self._backend, None, None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                self._log.exception("Closing the capture backend failed")


class _AutoCapture:
    """Legacy automatic backend for standalone diagnostics; not a user-selectable capture mode."""

    def __init__(
        self, plugin_dir: Path, process: str, log: logging.Logger, *, allow_foreground_activation: bool = True
    ) -> None:
        self._plugin_dir = plugin_dir
        self._process = process
        self._log = log
        self._allow_foreground_activation = allow_foreground_activation
        self._maa: _MaaCapture | None = None

    @property
    def selected_method(self) -> str | None:
        return self._maa.selected_method if self._maa is not None else None

    def grab(self) -> QImage | None:
        if sys.platform != "win32":
            return None
        if self._maa is None:
            candidate = None
            try:
                candidate = _MaaCapture(
                    self._plugin_dir,
                    "auto",
                    self._process,
                    allow_foreground_activation=self._allow_foreground_activation,
                )
                candidate.connect()
            except Exception:
                if candidate is not None:
                    candidate.close()
                raise
            self._maa = candidate
            self._log.info("Automatic capture candidate selected: Maa (%s)", candidate.selected_method)
        try:
            image = self._maa.grab()
        except Exception:
            self._maa.close()
            self._maa = None
            raise
        if image is not None and not image.isNull():
            return image
        self._maa.close()
        self._maa = None
        return None

    def close(self) -> None:
        if self._maa is not None:
            self._maa.close()
            self._maa = None


class _MaaCapture:
    """Minimal ctypes bridge for the MaaWin32Screencap manager."""

    def __init__(
        self, plugin_dir: Path, mode: str, process: str = "", *, allow_foreground_activation: bool = True
    ) -> None:
        self._plugin_dir = plugin_dir
        self._mode = mode
        self._process = process
        self._allow_foreground_activation = allow_foreground_activation
        self.selected_method: str | None = None
        self._manager: Manager | None = None
        self._hwnd: int | None = None

    def connect(self) -> None:
        from nightreign_overlay.meta import GAME_WINDOW_TITLE
        from nightreign_overlay.plugins.capture.win32 import (
            SCREENCAP_METHOD_MASKS,
            Manager,
            _is_game_window,
            find_hwnd_by_process,
            find_window_by_title,
        )

        dll_dir = self._plugin_dir / "native"
        if self._process:
            # Manually pinned capture process (e.g. a PS5 remote-play app): the game itself
            # does not run on this PC, so resolve the window through that process instead.
            hwnd = find_hwnd_by_process(self._process)
            if hwnd is None:
                raise _CaptureWindowUnavailableError(
                    f"Capture process '{self._process}' has no visible top-level window"
                )
        else:
            hwnd = find_window_by_title(GAME_WINDOW_TITLE, accept=_is_game_window)
            if hwnd is None:
                raise _CaptureWindowUnavailableError(f"Game window '{GAME_WINDOW_TITLE}' not found")
        if not (dll_dir / "MaaWin32Screencap.dll").exists():
            raise RuntimeError(f"MaaWin32Screencap.dll not found in {dll_dir}")
        methods = SCREENCAP_METHOD_MASKS.get(self._mode)
        if methods is None:
            raise RuntimeError(f"Unknown capture mode '{self._mode}'")
        manager = Manager(
            dll_dir, hwnd, methods, allow_foreground_activation=self._allow_foreground_activation
        )
        try:
            if not manager.connect():
                raise RuntimeError("MaaWin32Screencap could not connect to the game window")
            self.selected_method = manager.selected_unit_name()
        except Exception:
            manager.close()
            raise
        self._manager = manager
        self._hwnd = hwnd

    def grab(self) -> QImage | None:
        if self._manager is None:
            return None
        before = self._geometry()
        image = self._manager.screencap()
        if image is None:
            return None
        after = self._geometry()
        # A window moving/resizing during a grab has no reliable desktop origin; retry next tick.
        if before != after or after[2] <= 0 or after[3] <= 0:
            return None
        # The DLL captures the client area. Normalize any backend/DPI scaling to native desktop pixels.
        if image.size().width() != after[2] or image.size().height() != after[3]:
            image = image.scaled(after[2], after[3], Qt.AspectRatioMode.IgnoreAspectRatio)
        image.setOffset(QPoint(after[0], after[1]))
        return image

    def _geometry(self) -> tuple[int, int, int, int]:
        from nightreign_overlay.plugins.capture.win32 import client_geometry

        try:
            return client_geometry(self._hwnd)
        except OSError as error:
            # A normal window teardown must enter the same waiting path as startup.
            from nightreign_overlay.plugins.capture.win32 import window_exists

            if not window_exists(self._hwnd):
                raise _CaptureWindowUnavailableError("Capture window closed") from error
            raise

    def close(self) -> None:
        if self._manager is not None:
            self._manager.close()
            self._manager = None
        self._hwnd = None


class _MssCapture:
    """mss desktop capture, with no game-window operations or WGC sessions.

    By default the virtual desktop is captured once for all consumers (Windows legacy mode). QImage.offset
    stores its physical origin so calibrated global rectangles work on monitors left of or above the primary
    monitor as well. macOS captures each display separately into a non-overlapping native-pixel atlas.
    Creation, grabbing and closing all run on the capture thread (mss instances are thread-bound).
    """

    def __init__(self) -> None:
        import mss

        if sys.platform == "darwin":
            import mss.darwin

            # Physical (Retina) pixels like the calibrated regions; mss defaults to the nominal resolution.
            mss.darwin.IMAGE_OPTIONS &= ~mss.darwin.kCGWindowImageNominalResolution
        # ``MSS`` is the non-deprecated 10.2+ entry point; keep compatibility with mss 10.0/10.1.
        factory = getattr(mss, "MSS", None)
        self._sct = factory() if factory is not None else mss.mss()

    def grab(self) -> QImage:
        if sys.platform == "darwin":
            return self._grab_macos()
        monitor = self._sct.monitors[0]
        return self._grab_monitor(monitor)

    def _grab_monitor(self, monitor: dict) -> QImage:
        screenshot = self._sct.grab(monitor)
        # BGRX: desktop alpha is unused and must not make pixels transparent.
        image = QImage(
            screenshot.bgra,
            screenshot.width,
            screenshot.height,
            screenshot.width * 4,
            QImage.Format.Format_RGB32,
        ).copy()
        image.setOffset(QPoint(monitor["left"], monitor["top"]))
        return image

    def _grab_macos(self) -> QImage:
        # A combined CoreGraphics grab uses one scale for the entire desktop. Grab each display
        # separately instead: mixed Retina / non-Retina screens must keep their native pixels.
        monitors = self._sct.monitors[1:]
        if not monitors:
            raise RuntimeError("No displays available for screen capture")
        images = [(monitor, self._grab_monitor(monitor)) for monitor in monitors]
        ratio = max(
            max(image.width() / monitor["width"], image.height() / monitor["height"])
            for monitor, image in images
        )
        tiles = [
            (capture_origin(QPoint(monitor["left"], monitor["top"]), ratio), image)
            for monitor, image in images
        ]
        if len(tiles) == 1:
            origin, image = tiles[0]
            image.setOffset(origin)
            return image
        bounds = QRect()
        for origin, image in tiles:
            bounds = bounds.united(QRect(origin, image.size()))
        result = QImage(bounds.size(), QImage.Format.Format_RGB32)
        result.fill(Qt.GlobalColor.black)
        painter = QPainter(result)
        try:
            for origin, image in tiles:
                painter.drawImage(origin - bounds.topLeft(), image)
        finally:
            painter.end()
        result.setOffset(bounds.topLeft())
        return result

    def close(self) -> None:
        self._sct.close()

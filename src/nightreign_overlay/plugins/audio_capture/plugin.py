"""Demand-driven Windows loopback capture and a settings preview."""

from __future__ import annotations

import os
import struct
import sys
import time
from pathlib import Path

import numpy as np
from PyQt6 import sip
from PyQt6.QtCore import QProcess, QSignalBlocker, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtMultimedia import QMediaDevices
from PyQt6.QtWidgets import QLabel, QWidget
from qfluentwidgets import ComboBox, FluentIcon, SettingCard, isDarkTheme, qconfig

from nightreign_overlay.core.notifications import DiagnosticNotice
from nightreign_overlay.plugin import Plugin, PluginKind, PluginManifest, SettingsScope
from nightreign_overlay.plugins.audio_capture.api import AUDIO_SAMPLE_RATE, AudioCaptureApi, AudioCaptured
from nightreign_overlay.plugins.audio_capture.config import DEFAULT_PROCESS, AudioCaptureConfig
from nightreign_overlay.ui.components import ConfigChoiceCard, ConfigSwitchCard, SettingSection, SettingsPanel
from nightreign_overlay.ui.components.process_picker import ProcessSettingCard

_PACKET = struct.Struct("<QII")
_BYTES_PER_FRAME = 8
_DISCONTINUITY = 1
_TIMESTAMP_ERROR = 4
_HELPER = "NightreignAudioCapture.exe"
_PREVIEW_PREFIX = "preview-"


def helper_path() -> Path:
    root = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[4]
    )
    return root / "bin" / _HELPER


class _CaptureService(AudioCaptureApi):
    def __init__(self, plugin: AudioCapturePlugin) -> None:
        self._plugin = plugin

    def acquire_stream(self, owner: str) -> None:
        self._plugin.acquire_stream(owner)

    def release_stream(self, owner: str) -> None:
        self._plugin.release_stream(owner)


class _Waveform(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(136, 44)
        self._peaks: tuple[float, ...] = ()
        qconfig.themeChangedFinished.connect(self.update)

    def set_peaks(self, peaks: tuple[float, ...]) -> None:
        self._peaks = peaks
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        color = QColor("#9ad7ff" if isDarkTheme() else "#005a9e")
        baseline = QColor(color)
        baseline.setAlpha(110)
        painter.setPen(baseline)
        middle = self.height() // 2
        painter.drawLine(0, middle, self.width() - 1, middle)
        painter.setPen(QPen(color, 2))
        for index, peak in enumerate(self._peaks):
            x = 1 + round(index * (self.width() - 3) / max(1, len(self._peaks) - 1))
            # Compress the display range so quiet audio remains visible.
            height = round(min(1.0, peak ** (1 / 3)) * (middle - 2))
            if height > 0:
                painter.drawLine(x, middle - height, x, middle + height)


class _PreviewCard(SettingCard):
    def __init__(self, plugin: AudioCapturePlugin) -> None:
        super().__init__(FluentIcon.MUSIC, plugin.ctx.tr("settings.preview"))
        self._plugin = plugin
        self._owner = f"{_PREVIEW_PREFIX}{id(self)}"
        self._status = QLabel()
        self._waveform = _Waveform(self)
        self.hBoxLayout.addWidget(self._status)
        self.hBoxLayout.addSpacing(12)
        self.hBoxLayout.addWidget(self._waveform)
        self.hBoxLayout.addSpacing(16)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._refresh)
        self.destroyed.connect(lambda _object=None, owner=self._owner: plugin.release_stream(owner))
        self._refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._plugin.acquire_stream(self._owner)
        self._timer.start()
        self._refresh()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        self._plugin.release_stream(self._owner)
        super().hideEvent(event)

    def _refresh(self) -> None:
        state, peaks = self._plugin.preview()
        self._status.setText(self._plugin.ctx.tr(f"status.{state}"))
        self._waveform.set_peaks(peaks)


class AudioCapturePlugin(Plugin):
    manifest = PluginManifest(
        id="audio_capture",
        kind=PluginKind.INFRASTRUCTURE,
        icon="MUSIC",
        settings_scope=SettingsScope.GENERAL,
    )

    def on_load(self) -> None:
        self.config = self.ctx.config(AudioCaptureConfig)
        self._active = False
        self._owners: set[str] = set()
        self._helper: QProcess | None = None
        self._buffer = bytearray()
        self._status = "inactive"
        self._stream_id = 0
        self._last_end: float | None = None
        self._peaks: tuple[float, ...] = ()
        self._next_log = 0.0
        self._notice_key: str | None = None
        self._collection_generation = 0
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._start)

    def on_activate(self) -> None:
        self._active = True
        self.ctx.provide(AudioCaptureApi, _CaptureService(self))
        self.config.collection_enabled.valueChanged.connect(self._on_collection_enabled)
        self.ctx.on_cleanup(
            lambda: self.config.collection_enabled.valueChanged.disconnect(self._on_collection_enabled)
        )
        for item in (self.config.mode, self.config.process, self.config.endpoint):
            item.valueChanged.connect(self._configuration_changed)
            self.ctx.on_cleanup(lambda item=item: item.valueChanged.disconnect(self._configuration_changed))
        self._start()

    def on_deactivate(self) -> None:
        self._active = False
        self._stop()
        self._status = "inactive"

    def acquire_stream(self, owner: str) -> None:
        self._owners.add(owner)
        if not self._retry.isActive():
            self._start()

    def release_stream(self, owner: str) -> None:
        self._owners.discard(owner)
        if not self._owners and self._active and not sip.isdeleted(self._retry):
            self._stop()
            self._status = "inactive"

    def preview(self) -> tuple[str, tuple[float, ...]]:
        if not self.config.collection_enabled.value:
            return "inactive", ()
        if sys.platform != "win32":
            return "unsupported", ()
        if self._last_end is None or time.monotonic() - self._last_end > 0.5:
            return self._status, ()
        return self._status, self._peaks

    def _configuration_changed(self, _value: object) -> None:
        if self._helper is not None and self._helper.arguments()[1:] == self._arguments():
            return
        self._stop()
        self._notice_key = None
        self._next_log = 0.0
        self._start()

    def _on_collection_enabled(self, enabled: bool) -> None:
        self._collection_generation += 1
        if enabled:
            self._start()
        else:
            self._stop()
            self._status = "inactive"
            self._notice_key = None
            self._next_log = 0.0

    def _arguments(self) -> list[str]:
        if self.config.mode.value == "process":
            return ["--process", self.config.process.value.strip() or DEFAULT_PROCESS]
        endpoint = self.config.endpoint.value
        return ["--endpoint", endpoint] if endpoint else ["--endpoint"]

    def _start(self) -> None:
        if (
            not self._active
            or not self.config.collection_enabled.value
            or not self._owners
            or self._helper is not None
        ):
            return
        if sys.platform != "win32":
            self._status = "unsupported"
            self._notify_failure("unsupported")
            return
        executable = helper_path()
        if not executable.is_file():
            self._failure(f"Missing audio capture helper: {executable}")
            return
        helper = QProcess(self)
        self._helper = helper
        self._status = "waiting"
        self._stream_id += 1
        helper.readyReadStandardOutput.connect(lambda: self._receive_pcm(helper))
        helper.readyReadStandardError.connect(lambda: self._read_status(helper))
        helper.finished.connect(lambda code, _status: self._finished(helper, code))
        helper.errorOccurred.connect(lambda error: self._error(helper, error))
        helper.start(str(executable), [str(os.getpid()), *self._arguments()])

    def _stop(self) -> None:
        self._retry.stop()
        helper, self._helper = self._helper, None
        self._reset_stream()
        if helper is not None:
            helper.finished.connect(helper.deleteLater)
            helper.kill()
            if helper.state() == QProcess.ProcessState.NotRunning:
                helper.deleteLater()

    def _reset_stream(self) -> None:
        self._buffer.clear()
        self._last_end = None
        self._peaks = ()

    def _read_status(self, helper: QProcess) -> None:
        if helper is not self._helper:
            return
        line = bytes(helper.readAllStandardError()).decode(errors="replace").strip()
        if line == "ready":
            self._status = "running"
        elif line and time.monotonic() >= self._next_log:
            self._next_log = time.monotonic() + 30
            self.ctx.log.warning("Audio capture: %s", line)

    def _error(self, helper: QProcess, error: QProcess.ProcessError) -> None:
        if helper is self._helper and error == QProcess.ProcessError.FailedToStart:
            details = helper.errorString()
            self._helper = None
            helper.deleteLater()
            self._failure(details)

    def _finished(self, helper: QProcess, code: int) -> None:
        if helper is not self._helper:
            return
        self._read_status(helper)
        self._helper = None
        helper.deleteLater()
        self._reset_stream()
        if code == 2:
            self._status = "waiting"
            self._retry.start(1000)
        else:
            self._failure(f"Audio capture helper exited with code {code}")

    def _failure(self, details: str) -> None:
        self._status = "error"
        if time.monotonic() >= self._next_log:
            self._next_log = time.monotonic() + 30
            self.ctx.log.warning("Audio capture failed (%s): %s", self.config.mode.value, details)
        self._notify_failure("failed")
        if self._active and self._owners:
            self._retry.start(3000)

    def _notify_failure(self, key: str) -> None:
        if not self.config.collection_enabled.value or key == self._notice_key:
            return
        self._notice_key = key
        if key == "unsupported":
            self.ctx.log.warning(
                "Audio capture mode %s is unsupported on this system", self.config.mode.value
            )
        generation = self._collection_generation
        self.ctx.publish(
            DiagnosticNotice(
                self.ctx.tr("plugin.name"),
                self.ctx.tr(f"diagnostics.{key}"),
                is_current=lambda: self._active and generation == self._collection_generation,
            )
        )

    def _receive_pcm(self, helper: QProcess) -> None:
        try:
            self._read_pcm(helper)
        except Exception:
            if helper is not self._helper:
                return
            if time.monotonic() >= self._next_log:
                self.ctx.log.exception("Could not process captured PCM")
            self._stop()
            self._failure("Could not process captured PCM")

    def _read_pcm(self, helper: QProcess) -> None:
        if helper is not self._helper:
            return
        self._buffer.extend(bytes(helper.readAllStandardOutput()))
        packets: list[bytes] = []
        offset = 0
        first_at = 0.0
        last_end = self._last_end

        def publish() -> None:
            if packets and helper is self._helper:
                self._publish_pcm(b"".join(packets), first_at)
            packets.clear()

        while len(self._buffer) - offset >= _PACKET.size:
            if helper is not self._helper:
                return
            ticks, frames, flags = _PACKET.unpack_from(self._buffer, offset)
            if not 0 < frames <= AUDIO_SAMPLE_RATE:
                self._stop()
                self._failure("Invalid audio capture packet size")
                return
            start = offset + _PACKET.size
            end = start + frames * _BYTES_PER_FRAME
            if end > len(self._buffer):
                break
            timestamp = (
                ticks / 10_000_000
                if ticks and not flags & _TIMESTAMP_ERROR
                else (last_end or time.monotonic() - frames / AUDIO_SAMPLE_RATE)
            )
            if last_end is not None and (flags & _DISCONTINUITY or abs(timestamp - last_end) > 0.025):
                publish()
                if helper is not self._helper:
                    return
                self._stream_id += 1
            if not packets:
                first_at = timestamp
            packets.append(bytes(self._buffer[start:end]))
            last_end = timestamp + frames / AUDIO_SAMPLE_RATE
            offset = end
        del self._buffer[:offset]
        self._last_end = last_end
        publish()

    def _publish_pcm(self, payload: bytes, timestamp: float) -> None:
        samples = np.frombuffer(payload, dtype="<f4").reshape(-1, 2)
        if not np.isfinite(samples).all():
            raise ValueError("Non-finite samples from audio capture helper")
        if any(owner.startswith(_PREVIEW_PREFIX) for owner in self._owners):
            stride = max(1, len(samples) // 48)
            signal = samples[-48 * stride :]
            self._peaks = tuple(np.max(np.abs(signal.reshape(-1, stride, 2)), axis=(1, 2)).tolist())
        self._status = "running"
        self._notice_key = None
        self.ctx.publish(AudioCaptured(samples, timestamp, self._stream_id))

    def create_settings_widget(self, parent: QWidget) -> QWidget:
        panel = SettingsPanel(parent)
        section = SettingSection(self.ctx.tr("settings.title"))
        section.addCard(
            ConfigSwitchCard(
                self.config.collection_enabled, FluentIcon.MUSIC, self.ctx.tr("settings.enabled")
            )
        )
        mode = ConfigChoiceCard(
            self.config.mode,
            [(key, self.ctx.tr(f"settings.modes.{key}")) for key in self.config.mode.option.choices],
            FluentIcon.MUSIC,
            self.ctx.tr("settings.mode"),
        )
        process = ProcessSettingCard(self.config.process, self.ctx.tr, resolve_hosted_apps=True)

        endpoint = SettingCard(FluentIcon.MUSIC, self.ctx.tr("settings.endpoint_title"))
        outputs = ComboBox(endpoint)
        outputs.setMinimumWidth(180)
        endpoint.hBoxLayout.addWidget(outputs)
        endpoint.hBoxLayout.addSpacing(16)

        def refresh_outputs(_value: object = None) -> None:
            selected = self.config.endpoint.value
            with QSignalBlocker(outputs):
                outputs.clear()
                outputs.addItem(self.ctx.tr("settings.default_endpoint"), userData="")
                for device in QMediaDevices.audioOutputs():
                    outputs.addItem(
                        device.description(), userData=bytes(device.id()).decode(errors="replace")
                    )
                if selected and outputs.findData(selected) < 0:
                    outputs.addItem(self.ctx.tr("settings.missing_endpoint"), userData=selected)
                outputs.setCurrentIndex(max(0, outputs.findData(selected)))

        outputs.currentIndexChanged.connect(lambda index: self.config.endpoint.set(outputs.itemData(index)))
        self.config.endpoint.valueChanged.connect(refresh_outputs)
        devices = QMediaDevices(endpoint)
        if sys.platform == "win32":
            devices.audioOutputsChanged.connect(refresh_outputs)
            refresh_outputs()

        def update_targets(key: str) -> None:
            process.setEnabled(sys.platform == "win32" and key == "process")
            endpoint.setEnabled(sys.platform == "win32" and key == "endpoint")

        self.config.mode.valueChanged.connect(update_targets)
        mode_item = self.config.mode
        endpoint_item = self.config.endpoint
        process.destroyed.connect(
            lambda: not sip.isdeleted(mode_item) and mode_item.valueChanged.disconnect(update_targets)
        )

        def disconnect_outputs() -> None:
            if not sip.isdeleted(endpoint_item):
                endpoint_item.valueChanged.disconnect(refresh_outputs)

        endpoint.destroyed.connect(disconnect_outputs)
        section.addCards(mode, process, endpoint, _PreviewCard(self))
        update_targets(self.config.mode.value)
        mode.setEnabled(sys.platform == "win32")
        panel.addSection(section)
        return panel

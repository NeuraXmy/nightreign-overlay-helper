"""DAY I/II/III recognition and the legacy circle countdown state machine."""

from __future__ import annotations

import time
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon

from nightreign_overlay.core.debug import DebugImageApi
from nightreign_overlay.core.i18n import tr as core_tr
from nightreign_overlay.core.notifications import DiagnosticNotice
from nightreign_overlay.plugin import Plugin, PluginKind, PluginManifest
from nightreign_overlay.plugins.audio.api import AudioNotifications
from nightreign_overlay.plugins.audio_capture.api import AudioCaptureApi, AudioCaptured
from nightreign_overlay.plugins.capture.api import CaptureApi, FrameCaptured, crop_rgb
from nightreign_overlay.plugins.day_timer.api import (
    DayPhaseChanged,
    DayStarted,
    DayTimerApi,
    Phase,
    format_period,
)
from nightreign_overlay.plugins.day_timer.audio_detector import DayAudioDetector
from nightreign_overlay.plugins.day_timer.config import DayTimerConfig
from nightreign_overlay.plugins.day_timer.detector import DayDetector
from nightreign_overlay.plugins.hud.api import HudApi
from nightreign_overlay.plugins.input.api import HotkeyApi, HotkeyBinding
from nightreign_overlay.plugins.map_detect.api import MapRecognitionApi
from nightreign_overlay.plugins.region.api import RegionApi, RegionStatus
from nightreign_overlay.ui.components import (
    ConfigChoiceCard,
    ConfigRangeCard,
    ConfigSwitchCard,
    HotkeySettingCard,
    MultiButtonSettingCard,
    SettingSection,
    SettingsPanel,
)
from nightreign_overlay.ui.components.audio_settings import audio_section

_REGION_KEY = "day_timer.detect_region"
_NEXT_DAY = "day_timer.next_day"
_FORWARD = "day_timer.forward"
_BACKWARD = "day_timer.backward"
_CALIBRATE_REGION = "day_timer.calibrate_region"
_DEFAULT_HOTKEYS = {
    _NEXT_DAY: HotkeyBinding(None),
    _FORWARD: HotkeyBinding(None),
    _BACKWARD: HotkeyBinding(None),
    _CALIBRATE_REGION: HotkeyBinding(None),
}
# Hits of the same DAY banner within this window refresh the start time instead of starting a new day.
_BANNER_REFRESH_SECONDS = 3.0
_DAY_PROGRESS_STYLE = """
    QProgressBar {{
        border: 2px solid #5a5a5a;
        border-radius: {radius}px;
        background-color: rgba(60, 60, 60, 178);
    }}
    QProgressBar::chunk {{ background-color: #9296cc; }}
"""
_DAY_TEXT_STYLE = "color: white; font-weight: bold; font-size: {font_size}px;"


class _DayTimerHud(QWidget):
    """Legacy-style four-stage circle progress bar with scale-aware child widgets."""

    BASE_WIDTH = 400
    BASE_SEGMENT_HEIGHT = 16
    BASE_FONT_SIZE = 14

    def __init__(self, periods: list[int], waiting_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._segments_layout = QHBoxLayout()
        self._segments: list[QProgressBar] = []
        for duration in periods:
            segment = QProgressBar(self)
            segment.setRange(0, 10_000)
            segment.setTextVisible(False)
            segment.setMinimumWidth(10)
            # Keep the bar's vertical extent stable when the HUD is refitted. Without
            # an explicit fixed vertical policy, Qt can shrink a later segment to the
            # style's minimum height after its value changes, leaving only a thin
            # coloured strip visible.
            segment.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._segments.append(segment)
            self._segments_layout.addWidget(segment, duration)
        self._layout.addLayout(self._segments_layout)
        self._status_text = waiting_text
        self._time_prefix = ""
        self.label = QLabel(waiting_text, self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        shadow = QGraphicsDropShadowEffect(self.label)
        shadow.setBlurRadius(10)
        shadow.setColor(QColor(0, 0, 0, 150))
        shadow.setOffset(0, 0)
        self.label.setGraphicsEffect(shadow)
        self._layout.addWidget(self.label)
        self.set_hud_scale(1.0)

    @property
    def segments(self) -> list[QProgressBar]:
        return self._segments

    def set_hud_scale(self, scale: float) -> None:
        self.setFixedWidth(round(self.BASE_WIDTH * scale))
        self._layout.setSpacing(round(6 * scale))
        self._segments_layout.setSpacing(max(1, round(scale)))
        height = round(self.BASE_SEGMENT_HEIGHT * scale)
        style = _DAY_PROGRESS_STYLE.format(radius=max(1, round(height / 5)))
        for segment in self._segments:
            segment.setFixedHeight(height)
            segment.setMinimumHeight(height)
            segment.setMaximumHeight(height)
            segment.setStyleSheet(style)
        self.label.setStyleSheet(_DAY_TEXT_STYLE.format(font_size=round(self.BASE_FONT_SIZE * scale)))

    def set_hud_text_hidden(self, hidden: bool) -> None:
        self.label.setHidden(hidden)

    def set_hud_time_prefix(self, prefix: str) -> None:
        self._time_prefix = prefix
        self.label.setText(prefix + self._status_text)

    def set_status_text(self, text: str) -> None:
        if text != self._status_text:
            self._status_text = text
            self.label.setText(self._time_prefix + text)


class _DayTimerService(DayTimerApi):
    def __init__(self, plugin: DayTimerPlugin) -> None:
        self._plugin = plugin

    def day(self) -> int | None:
        return self._plugin.day

    def phase(self) -> Phase | None:
        return self._plugin.phase


class DayTimerPlugin(Plugin):
    manifest = PluginManifest(
        id="day_timer",
        kind=PluginKind.FEATURE,
        icon="STOP_WATCH",
        requires=("capture", "hud", "input", "region", "audio"),
        optional=("audio_capture",),
        order=0,
    )

    def on_load(self) -> None:
        self.config = self.ctx.config(DayTimerConfig)
        self._audio = AudioNotifications(self.ctx, ("day1", "day2", "day3", "first_circle", "second_circle"))
        self.day: int | None = None
        self.phase: Phase | None = None
        self._phase_started: float | None = None
        self._detector: DayDetector | None = None
        self._audio_detector: DayAudioDetector | None = None
        self._audio_stream: AudioCaptureApi | None = None
        self._image_stream: CaptureApi | None = None
        self._last_image_at = -float("inf")
        self._last_detection_source: str | None = None
        self._hud: _DayTimerHud | None = None
        self._progress: list[QProgressBar] = []
        self._calibrating = False
        self._clock = QTimer(self)
        self._clock.setInterval(100)
        self._clock.timeout.connect(self._update_timer)

    def on_activate(self) -> None:
        self._detector = DayDetector(self.ctx.resource("templates"))
        self._check_templates(self.config.language.value)
        region = self.ctx.services.require(RegionApi).region(_REGION_KEY)
        self.ctx.log.info(
            "DayX detect enabled: %s, lang: %s, region: %s",
            self.config.auto_detect.value,
            self.config.language.value,
            list(region.getRect()) if region else None,
        )
        self._watch_config()
        self.ctx.provide(DayTimerApi, _DayTimerService(self))
        self.ctx.subscribe(FrameCaptured, self._on_frame)
        self.ctx.subscribe(AudioCaptured, self._on_audio)
        self.ctx.services.serviceChanged.connect(self._service_changed)
        self.ctx.on_cleanup(lambda: self.ctx.services.serviceChanged.disconnect(self._service_changed))
        self.ctx.on_cleanup(self._release_detection_streams)
        self._sync_detection_streams()
        self._register_hotkeys(self.ctx.services.require(HotkeyApi))
        self._create_hud(self.ctx.services.require(HudApi))
        self._clock.start()
        self.ctx.on_cleanup(self._clock.stop)

    def on_deactivate(self) -> None:
        self._release_detection_streams()
        self._audio.reset()
        self.day = self.phase = self._phase_started = None
        self._hud = None
        self._progress.clear()
        self._detector = None

    def _release_detection_streams(self) -> None:
        if self._image_stream is not None:
            self._image_stream.release_stream(self.id)
            self._image_stream = None
        if self._audio_stream is not None:
            self._audio_stream.release_stream(self.id)
            self._audio_stream = None
        self._audio_detector = None
        self._last_image_at = -float("inf")

    def _service_changed(self, api: type) -> None:
        if api is AudioCaptureApi:
            self._sync_detection_streams()

    def _sync_detection_streams(self, _value: object = None) -> None:
        method = self.config.detection_method.value
        auto = self.config.auto_detect.value
        image = self.ctx.services.get(CaptureApi) if auto and method != "audio" else None
        if image is not self._image_stream:
            if self._image_stream is not None:
                self._image_stream.release_stream(self.id)
            self._image_stream = image
            self._last_image_at = -float("inf")
            if image is not None:
                image.acquire_stream(self.id)

        audio = self.ctx.services.get(AudioCaptureApi) if auto and method != "image" else None
        if audio is not self._audio_stream:
            if self._audio_stream is not None:
                self._audio_stream.release_stream(self.id)
            self._audio_stream = audio
            self._audio_detector = None
            if audio is not None:
                self._reload_audio_template()

    def _reload_audio_template(self, _value: object = None) -> None:
        if self._audio_stream is None:
            return
        # Retain the stream when only the template length changes.
        was_loaded = self._audio_detector is not None
        try:
            self._audio_detector = DayAudioDetector(
                self.ctx.resource("audio_templates", "reference.npz"),
                self.config.audio_template_ms.value,
                verifier_model=self.ctx.resource("audio_templates", "bell_verifier.onnx"),
            )
        except Exception:
            self._audio_failed("DAY audio templates could not be loaded", "audio_template_failed")
            return
        if not was_loaded:
            self._audio_stream.acquire_stream(self.id)

    def _audio_failed(self, details: str, key: str) -> None:
        self.ctx.log.exception(details)
        self._audio_detector = None
        if self._audio_stream is not None:
            self._audio_stream.release_stream(self.id)
        self.ctx.publish(DiagnosticNotice(self.ctx.tr("plugin.name"), self.ctx.tr(f"diagnostics.{key}")))

    def _check_templates(self, language: str) -> None:
        if self._detector is not None and not self._detector.available(language):
            self.ctx.log.error("DAY templates are unavailable for language %s", language)
            self.ctx.publish(
                DiagnosticNotice(self.ctx.tr("plugin.name"), core_tr("diagnostics.resources_missing"))
            )

    def _watch_config(self) -> None:
        def on_language(value: Any) -> None:
            self.ctx.log.info("DayX detect lang changed to %s", value)
            self._check_templates(value)

        watchers = (
            (self.config.auto_detect, lambda value: self.ctx.log.info("DayX detect enabled: %s", value)),
            (self.config.auto_detect, self._sync_detection_streams),
            (self.config.detection_method, self._sync_detection_streams),
            (self.config.audio_template_ms, self._reload_audio_template),
            (self.config.language, on_language),
        )
        for item, slot in watchers:
            item.valueChanged.connect(slot)
            self.ctx.on_cleanup(lambda item=item, slot=slot: item.valueChanged.disconnect(slot))

    def _register_hotkeys(self, hotkeys: HotkeyApi) -> None:
        callbacks = {
            _NEXT_DAY: self._start_next_day,
            _FORWARD: self._forward,
            _BACKWARD: self._backward,
            _CALIBRATE_REGION: self._calibrate_region,
        }
        for action, callback in callbacks.items():
            hotkeys.register(action, _DEFAULT_HOTKEYS[action], callback)
            self.ctx.on_cleanup(lambda action=action: hotkeys.unregister(action))

    def _create_hud(self, hud: HudApi) -> None:
        widget = _DayTimerHud(
            self.config.day_period_seconds.value,
            self.ctx.tr("hud.waiting"),
        )
        self._hud = widget
        self._progress = widget.segments
        token = hud.add_widget(self.id, widget, order=0)
        self.ctx.on_cleanup(lambda: hud.remove_widget(token))

    def _on_frame(self, event: FrameCaptured) -> None:
        if (
            self._calibrating
            or not self.config.auto_detect.value
            or self.config.detection_method.value == "audio"
            or self._detector is None
        ):
            return
        region = self.ctx.services.require(RegionApi).region(_REGION_KEY)
        if region is None:
            return
        language = self.config.language.value
        result = self._detector.detect(
            event.image,
            region,
            language,
            self.config.score_threshold.value / 100,
            hdr=event.hdr,
        )
        if result is None:
            return
        debug_image = crop_rgb(event.image, region)
        debug = self.ctx.services.get(DebugImageApi)
        if debug_image is not None and debug is not None:
            debug.save(
                "day_timer_dayx",
                debug_image,
                {"day": result.day, "scores": result.scores, "seconds": result.seconds, "region": region},
                cooldown_seconds=600,
            )
        self.ctx.log.debug(
            "detect dayx time: %.3fs lang: %s score: %.2f, %.2f, %.2f",
            result.seconds,
            language,
            *result.scores,
        )
        if result.day is not None:
            self._last_image_at = event.captured_at
            self._detected_day(result.day, "image")

    def _on_audio(self, event: AudioCaptured) -> None:
        if (
            self._audio_detector is None
            or not self.config.auto_detect.value
            or self.config.detection_method.value == "image"
        ):
            return
        try:
            hits = self._audio_detector.feed(event, self.config.audio_threshold.value / 100)
        except Exception:
            self._audio_failed("DAY audio detection failed", "audio_detection_failed")
            return
        for hit in hits:
            day = hit.day
            if (
                day is None
                and hit.captured_at > self._last_image_at
                and self.day in (1, 2)
                and self.phase == Phase.NIGHT_BOSS
            ):
                day = self.day + 1
            self.ctx.log.debug("DAY bell score: %.3f, day: %s", hit.score, day)
            if day is not None:
                self._detected_day(day, "audio")

    def _detected_day(self, day: int, source: str = "image") -> None:
        """Legacy restarts the countdown on every hit, so it effectively starts when the DAY banner fades."""
        if (
            day == self.day
            and self.phase == _initial_phase(day)
            and self._phase_started is not None
            and time.monotonic() - self._phase_started < _BANNER_REFRESH_SECONDS
        ):
            self._phase_started = time.monotonic()
            self.ctx.publish(DayStarted(day))
            if source == "audio" or self._last_detection_source != source:
                self.ctx.log.info("Day %d refreshed by %s detection.", day, source)
            self._last_detection_source = source
            return
        self._start_day(day)
        self._last_detection_source = source
        self.ctx.log.info("Day %d started by %s detection.", day, source)

    def _calibrate_region(self) -> None:
        """Suspend template matching while the full-screen selector has the event loop."""
        if self._calibrating:
            return
        self._calibrating = True
        try:
            self.ctx.services.require(RegionApi).request_region(
                _REGION_KEY, self.ctx.tr("settings.calibrate.annotate")
            )
        finally:
            self._calibrating = False

    def _start_next_day(self, source: str = "shortcut") -> None:
        # Legacy cycles DAY I -> DAY II -> DAY I; DAY III (boss) also wraps to a new expedition.
        day = 2 if self.day == 1 else 1
        self._start_day(day)
        self.ctx.log.info("Day %d started by %s.", day, source)

    def _start_day(self, day: int) -> None:
        self._audio.reset()
        self._last_detection_source = None
        self.day = day
        self.phase = _initial_phase(day)
        self._phase_started = time.monotonic()
        self.ctx.publish(DayStarted(day))
        self.ctx.publish(DayPhaseChanged(self.day, self.phase))
        self._update_timer()

    def _forward(self, source: str = "shortcut") -> None:
        self._shift(-self.config.forward_seconds.value, "forwarded", source)

    def _backward(self, source: str = "shortcut") -> None:
        self._shift(self.config.backward_seconds.value, "rewound", source)

    def _shift(self, seconds: int, action: str, source: str) -> None:
        if self._phase_started is None:
            self.ctx.log.info("Day timer not started; ignored %s request by %s.", action, source)
            return
        self._phase_started += seconds
        self.ctx.log.info("Day timer %s %ds by %s.", action, abs(seconds), source)
        self._update_timer()

    def _advance_phases(self, now: float) -> None:
        """Legacy phase walk: move forward when a phase expires and back when its start is in the future."""
        assert self.day is not None and self.phase is not None and self._phase_started is not None
        if self.day == 3:
            # DAY III only counts the boss fight up; it has no circle phases to step back into.
            self._phase_started = min(self._phase_started, now)
            return
        periods = self.config.day_period_seconds.value
        while self.phase != Phase.NIGHT_BOSS and now - self._phase_started > periods[int(self.phase)]:
            self._phase_started += periods[int(self.phase)]
            self.phase = Phase(int(self.phase) + 1)
            self.ctx.log.info("Phase progress to %s.", self.phase.name)
            self.ctx.publish(DayPhaseChanged(self.day, self.phase))
        while now < self._phase_started:
            if self.phase == Phase.FIRST_CIRCLE_STABLE:
                self._phase_started = now
                break
            self.phase = Phase(int(self.phase) - 1)
            self._phase_started -= periods[int(self.phase)]
            self.ctx.log.info("Phase back to %s.", self.phase.name)
            self.ctx.publish(DayPhaseChanged(self.day, self.phase))

    def _update_timer(self) -> None:
        if self.day is None or self.phase is None or self._phase_started is None:
            return
        now = time.monotonic()
        self._advance_phases(now)
        elapsed = now - self._phase_started
        periods = self.config.day_period_seconds.value
        day_elapsed = elapsed + (sum(periods[: int(self.phase)]) if self.day != 3 else 0)
        cue = self._audio.cues[f"day{self.day}"]
        deadlines = {f"day{self.day}": cue.seconds.value}
        if self.day != 3:
            deadlines["first_circle"] = periods[0] - self._audio.cues["first_circle"].seconds.value
            deadlines["second_circle"] = sum(periods[:3]) - self._audio.cues["second_circle"].seconds.value
        self._audio.update(day_elapsed, deadlines)
        day = "I" * self.day
        if self.day == 3:
            text = self.ctx.tr("hud.day3", day=day, elapsed=format_period(int(elapsed)))
            progress = 400
        elif self.phase == Phase.NIGHT_BOSS:
            text = self.ctx.tr("hud.boss", day=day, elapsed=format_period(int(elapsed)))
            progress = 400
        else:
            index = int(self.phase)
            duration = self.config.day_period_seconds.value[index]
            text = self.ctx.tr(
                "hud.phase",
                day=day,
                remaining=format_period(int(duration - elapsed)),
                circle=self.ctx.tr("hud.circle.first" if index < 2 else "hud.circle.second"),
                action=self.ctx.tr("hud.action.start" if index % 2 == 0 else "hud.action.end"),
            )
            progress = int((index + elapsed / duration) * 100)
        maps = self.ctx.services.get(MapRecognitionApi)
        if maps is not None and maps.ready():
            text += self.ctx.tr("hud.map_ready")
        if self._hud is not None:
            self._hud.set_status_text(text)
        for index, segment in enumerate(self._progress):
            ratio = min(1.0, max(0.0, progress / 100 - index))
            value = round(ratio * segment.maximum())
            if value != segment.value():
                segment.setValue(value)
                # Qt can skip a full repaint for a subpixel change, while the label's
                # shadow repaints only the bottom edge and marks the value as painted.
                segment.update()

    def create_settings_widget(self, parent: QWidget) -> QWidget:
        panel = SettingsPanel(parent)
        hotkeys = self.ctx.services.require(HotkeyApi)

        def hotkey_card(action: str, key: str, **kwargs: Any) -> HotkeySettingCard:
            return HotkeySettingCard(
                hotkeys,
                action,
                _DEFAULT_HOTKEYS[action],
                FluentIcon.SYNC,
                self.ctx.tr(f"settings.{key}.title"),
                self.ctx.tr(f"settings.{key}.content"),
                **kwargs,
            )

        basic = SettingSection(self.ctx.tr("settings.basic.title"))
        basic.addCards(
            ConfigSwitchCard(
                self.config.auto_detect,
                FluentIcon.CAMERA,
                self.ctx.tr("settings.auto.title"),
                self.ctx.tr("settings.auto.content"),
            ),
            ConfigChoiceCard(
                self.config.detection_method,
                [
                    (key, self.ctx.tr(f"settings.detection_method.{key}"))
                    for key in self.config.detection_method.option.choices
                ],
                FluentIcon.CAMERA,
                self.ctx.tr("settings.detection_method.title"),
            ),
            ConfigChoiceCard(
                self.config.language,
                [(key, self.ctx.tr(f"settings.language.{key}")) for key in ("chs", "cht", "eng", "jp")],
                FluentIcon.LANGUAGE,
                self.ctx.tr("settings.language.title"),
            ),
            hotkey_card(
                _CALIBRATE_REGION,
                "calibrate",
                actions=[(self.ctx.tr("settings.calibrate.button"), self._calibrate_region)],
                accessories=[RegionStatus(self.ctx.services, _REGION_KEY)],
            ),
            MultiButtonSettingCard(
                [
                    (self.ctx.tr("settings.manual.next_day"), lambda: self._start_next_day("button")),
                    (self.ctx.tr("settings.manual.backward"), lambda: self._backward("button")),
                    (self.ctx.tr("settings.manual.forward"), lambda: self._forward("button")),
                ],
                FluentIcon.STOP_WATCH,
                self.ctx.tr("settings.manual.title"),
                self.ctx.tr("settings.manual.content"),
            ),
        )
        shortcuts = SettingSection(self.ctx.tr("settings.shortcuts.title"))
        shortcuts.addCards(
            hotkey_card(_NEXT_DAY, "shortcuts.next_day"),
            hotkey_card(_FORWARD, "shortcuts.forward"),
            hotkey_card(_BACKWARD, "shortcuts.backward"),
        )
        advanced = SettingSection(self.ctx.tr("settings.advanced.title"))
        advanced.addCards(
            ConfigRangeCard(
                self.config.forward_seconds, FluentIcon.SYNC, self.ctx.tr("settings.forward.title")
            ),
            ConfigRangeCard(
                self.config.backward_seconds, FluentIcon.SYNC, self.ctx.tr("settings.backward.title")
            ),
            ConfigRangeCard(
                self.config.score_threshold,
                FluentIcon.DEVELOPER_TOOLS,
                self.ctx.tr("settings.threshold.title"),
                self.ctx.tr("settings.threshold.content"),
                formatter=lambda value: f"{value}%",
            ),
            ConfigRangeCard(
                self.config.audio_threshold,
                FluentIcon.MUSIC,
                self.ctx.tr("settings.audio_threshold.title"),
                self.ctx.tr("settings.audio_threshold.content"),
                formatter=lambda value: f"{value}%",
            ),
            ConfigRangeCard(
                self.config.audio_template_ms,
                FluentIcon.MUSIC,
                self.ctx.tr("settings.audio_template.title"),
                self.ctx.tr("settings.audio_template.content"),
                formatter=lambda value: f"{value} ms",
            ),
        )
        panel.addSection(basic)
        panel.addSection(shortcuts)
        panel.addSection(advanced)
        panel.addSection(audio_section(self._audio, ("first_circle", "second_circle")))
        return panel

    def reset_settings(self) -> None:
        self._audio.reset()
        super().reset_settings()
        hotkeys = self.ctx.services.require(HotkeyApi)
        for action, default in _DEFAULT_HOTKEYS.items():
            hotkeys.set_binding(action, default)
        if (regions := self.ctx.services.get(RegionApi)) is not None:
            regions.clear_region(_REGION_KEY)
        self.ctx.log.info("Settings reset to defaults.")


def _initial_phase(day: int) -> Phase:
    return Phase.NIGHT_BOSS if day == 3 else Phase.FIRST_CIRCLE_STABLE
